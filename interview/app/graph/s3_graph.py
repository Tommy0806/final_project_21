"""S3 종합 평가 그래프(통합 TRD 6.2절, LG): load → checks → judge ⇄ verify → report → hr_decide ⏸ → save_final_decision.
- 지원 건 하나의 면접이 끝나면 S2 의 finish 노드가 이 그래프를 시작한다. 보고서가 저장되면 hr_decide 에서 멈추고(⏸), 담당자 결정이 재개 값으로 들어온다(LG-34).
- 상태 변경과 저장은 코드 노드(report·save_final_decision)에서만 한다. LLM 은 judge 한 노드에서만 글을 쓴다(R2).
- judge 호출은 모두 합쳐 3회(최초 1 + 형식 재요청 1 + verify 재요청 1). recursion_limit 은 명시한다(LG-07, S3 는 20).
- 체크포인트는 PostgresSaver 하나다(LG-03). thread_id 는 "s3:{application_id}:{보고서 판}"(S2 의 thread 와 겹치지 않게 분리했다).
- 공고 순위 그래프(rank_graph, thread "rank:{posting}")는 추천 요청을 하나씩 꺼내 처리하고 확정 패스를 돈다. 같은 공고는 한 번에 하나만 실행한다(LG-45)."""
from __future__ import annotations

from typing import Any, TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from app.s3 import decide as dec
from app.s3 import judge as jd
from app.s3 import load as loader
from app.s3 import rank
from app.s3.schemas import FinalJudge
from app.s3.verify import verify
from app.settings import settings
from app.llm import trace

MAX_CALLS = jd.MAX_JUDGE_CALLS


class S3State(TypedDict, total=False):
    application_id: int
    version: int
    existing_report_id: int | None
    calls: int
    notes: str
    retried: bool
    first: dict | None
    cand: dict | None
    judge_failed: bool
    format_error: bool
    needs_retry: bool
    final_judge: dict | None
    verify: dict
    jflags: list[str]
    report_id: int | None
    resume: dict | None
    decision_result: dict | None
    flags: list[str]
    done: bool


def build_s3_graph(url: str, checkpointer):
    def connect() -> psycopg.Connection:
        return psycopg.connect(url, autocommit=True)

    # ------------------------------------------------------------------ 입력 읽기와 확인 필요(코드)
    def load(state: S3State) -> dict:
        with connect() as c:
            try:
                ctx = loader.load(c, state["application_id"])
            except loader.EvidenceOtherVersion as e:                         # 판 불일치: 멈추고 운영자에게 알린다(S3-10)
                c.execute("INSERT INTO admin_notifications(kind,application_id,body) VALUES('job_failed',%s,%s)", (state["application_id"], f"EVIDENCE_OTHER_VERSION: {e}"))
                raise
        return {"calls": 0, "notes": "", "retried": False, "first": None, "cand": None, "judge_failed": False, "format_error": False,
                "needs_retry": False, "final_judge": None, "verify": {}, "jflags": [], "report_id": None, "flags": list(ctx["flags"])}

    def checks(state: S3State) -> dict:
        return {}                                                              # 확인 필요 칸은 report 노드가 저장 시점의 기록으로 만든다(같은 코드 jd.checks)

    # ------------------------------------------------------------------ judge(LLM, 외부)
    def judge(state: S3State) -> dict:
        calls = state.get("calls", 0) + 1
        flags = list(state.get("jflags", []))
        with connect() as c:
            ctx = loader.load(c, state["application_id"])
            try:
                raw = jd._ask(c, ctx, jd.build_prompt(ctx, state.get("notes", "")), calls, {})
            except jd.JudgeFormatError as e:                                  # 11-25: 잘린 응답은 형식 오류로 보고 1회 다시 묻는다
                return {"calls": calls, "judge_failed": False, "format_error": True, "cand": None, "jflags": flags + [f"judge_format_error:{e}"],
                        "notes": "응답이 잘렸거나 JSON 이 아니었습니다. 각 항목을 더 짧게 쓰고 JSON 만 출력하세요."}
            except jd.JudgeFailed as e:
                return {"calls": calls, "judge_failed": True, "format_error": False, "jflags": flags + [f"judge_failed:{e}"]}
        try:
            cand = FinalJudge.model_validate(raw).model_dump()
        except ValidationError:
            return {"calls": calls, "judge_failed": False, "format_error": True, "cand": None, "jflags": flags + ["judge_format_error"],
                    "notes": "JSON 형식을 정확히 지키세요."}
        return {"calls": calls, "judge_failed": False, "format_error": False, "cand": cand, "jflags": flags}

    def after_judge(state: S3State) -> str:
        if state.get("judge_failed"):
            return "verify" if state.get("first") else "report"                # 첫 호출 실패 → 지연 보고서, verify 재요청 실패 → 첫 결과로
        if state.get("format_error"):
            if state.get("first"):
                return "verify"
            return "report" if state.get("calls", 0) >= 2 else "judge"          # 형식 재요청은 1회
        return "verify"

    # ------------------------------------------------------------------ verify(코드, V1~V10)
    def verify_node(state: S3State) -> dict:
        retried = state.get("retried", False)
        flags = list(state.get("jflags", []))
        with connect() as c:
            ctx = loader.load(c, state["application_id"])
        if retried and (state.get("judge_failed") or state.get("format_error")):
            flags.append("verify_retry_failed")
            j = FinalJudge.model_validate(state["first"])
        else:
            j = FinalJudge.model_validate(state["cand"])
            if jd._scrub_pii(j, ctx["terms"]):
                flags.append("PII_MASKED")
        if not retried:
            first = j.model_dump()
            j, v = verify(j, ctx, retried=False)
            if v["retry"] and state.get("calls", 0) < MAX_CALLS:
                notes = "다음 검사에 걸렸습니다: " + ", ".join(v["retry"]) + ". 숫자·점수·합불 낱말·정답 판단·금지어·감정 낱말을 쓰지 말고 근거를 지키세요."
                return {"retried": True, "first": first, "notes": notes, "needs_retry": True, "jflags": flags}
            if v["retry"]:                                                      # 호출 상한: 남은 위반은 항목을 버리거나 결론을 보류한다
                j, v = verify(FinalJudge.model_validate(first), ctx, retried=True)
        else:
            j, v = verify(j, ctx, retried=True)
        return {"final_judge": j.model_dump(), "verify": v, "needs_retry": False, "jflags": flags}

    def after_verify(state: S3State) -> str:
        return "judge" if state.get("needs_retry") else "report"

    # ------------------------------------------------------------------ report(코드): 저장·상태·순위 요청
    def report(state: S3State) -> dict:
        with connect() as c:
            ctx = loader.load(c, state["application_id"])
            check_list = jd.checks(c, ctx)
            fj = state.get("final_judge")
            judge_obj = FinalJudge.model_validate(fj) if fj else None
            info = {"calls": state.get("calls", 0), "flags": list(state.get("jflags", [])), "verify": state.get("verify", {})}
            rid = jd.save_report(c, ctx, judge_obj, info, check_list)
        return {"report_id": rid}

    # ------------------------------------------------------------------ hr_decide ⏸ / save_final_decision
    def hr_decide(state: S3State) -> dict:
        v = interrupt({"type": "decide", "application_id": state["application_id"], "report_id": state.get("report_id")})
        return {"resume": v}

    def save_decision(state: S3State) -> dict:
        v = state.get("resume") or {}
        flags = list(state.get("flags", []))
        with connect() as c:
            if v.get("kind") == "expire":                                       # 발표일 신호: 마지막 결정으로 확정(system:final_expired)
                n = dec.finalize_one(c, state["application_id"])
                return {"done": True, "decision_result": {"finalized": bool(n)}}
            if v.get("phase") != "S3" or v.get("graph_version") != dec.GRAPH_VERSION:   # phase·판이 다르면 무시하고 flags 에 기록(S3-75)
                flags.append(f"decision_ignored:{v.get('phase')}:{v.get('graph_version')}")
                return {"flags": flags, "decision_result": {"error": "PHASE_OR_VERSION_MISMATCH"}}
            try:
                did = dec.decide(c, state["application_id"], v["decision"], v["decided_by"], v.get("reason"), v["report_id"])
                return {"decision_result": {"decision_id": did}}
            except dec.DecisionError as e:
                return {"decision_result": {"error": e.code, "message": str(e)}}
            except ValueError:
                return {"decision_result": {"error": "decision"}}

    def after_save(state: S3State) -> str:
        return END if state.get("done") else "hr_decide"

    def start_route(state: S3State) -> str:
        return "hr_decide_existing" if state.get("existing_report_id") else "load"

    def hr_existing(state: S3State) -> dict:
        return {"report_id": state["existing_report_id"], "flags": [], "done": False}

    g = StateGraph(S3State)
    for name, fn in [("load", load), ("checks", checks), ("judge", judge), ("verify", verify_node), ("report", report),
                     ("hr_decide", hr_decide), ("save_final_decision", save_decision), ("hr_decide_existing", hr_existing)]:
        g.add_node(name, fn)
    g.add_conditional_edges(START, start_route, ["load", "hr_decide_existing"])
    g.add_edge("load", "checks")
    g.add_edge("checks", "judge")
    g.add_conditional_edges("judge", after_judge, ["verify", "report", "judge"])
    g.add_conditional_edges("verify", after_verify, ["judge", "report"])
    g.add_edge("report", "hr_decide")
    g.add_edge("hr_decide_existing", "hr_decide")
    g.add_edge("hr_decide", "save_final_decision")
    g.add_conditional_edges("save_final_decision", after_save, ["hr_decide", END])
    return g.compile(checkpointer=checkpointer)


class RankState(TypedDict, total=False):
    posting: str
    mode: str
    inserted: int
    final: dict | None


def build_rank_graph(url: str, checkpointer):
    """공고 순위 그래프(thread = rank:{posting}). 대기 요청을 하나씩 처리하고, 확정 신호가 오면 확정 패스를 돈다."""
    def connect() -> psycopg.Connection:
        return psycopg.connect(url, autocommit=True)

    def start_route(state: RankState) -> str:
        return "finalize" if state.get("mode") == "final" else "process"

    def process(state: RankState) -> dict:
        with connect() as c:
            out = rank.process_next(c, state["posting"])
        return {"inserted": state.get("inserted", 0) + (1 if out else 0), "final": {"more": out is not None}}

    def after_process(state: RankState) -> str:
        return "process" if (state.get("final") or {}).get("more") else END

    def finalize(state: RankState) -> dict:
        with connect() as c:
            rank.run_pending(c, state["posting"])
            return {"final": {"more": False, **rank.finalize(c, state["posting"])}}

    g = StateGraph(RankState)
    g.add_node("process", process)
    g.add_node("finalize", finalize)
    g.add_conditional_edges(START, start_route, ["process", "finalize"])
    g.add_conditional_edges("process", after_process, ["process", END])
    g.add_edge("finalize", END)
    return g.compile(checkpointer=checkpointer)


class S3Graphs:
    """S3 그래프와 순위 그래프를 시작·재개하는 한 곳. S2Runner 와 같은 체크포인트 저장소를 쓴다."""

    def __init__(self, url: str, checkpointer):
        self.url = url
        self.saver = checkpointer
        self.s3 = build_s3_graph(url, checkpointer)
        self.rank_graph = build_rank_graph(url, checkpointer)

    @classmethod
    def with_postgres(cls, url: str):
        """일일 작업(Celery)용: 자기 연결 풀과 PostgresSaver 를 가진 S3Graphs. 두 번째 값(풀)은 쓴 뒤 닫는다."""
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        pool = ConnectionPool(url, min_size=1, max_size=4, open=True, kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0})
        saver = PostgresSaver(pool)
        saver.setup()
        return cls(url, saver), pool

    def _db(self) -> psycopg.Connection:
        return psycopg.connect(self.url, autocommit=True)

    @staticmethod
    def _cfg(thread: str, limit: int | None = None) -> dict:
        return trace.graph_config({"configurable": {"thread_id": thread}, "recursion_limit": limit or settings()["s3"]["recursion_limit"]}, "S3", thread=thread)

    def _latest_version(self, aid: int) -> int:
        with self._db() as c:
            return c.execute("SELECT coalesce(max(version),0) FROM final_report WHERE application_id=%s", (aid,)).fetchone()[0]

    def start(self, aid: int) -> dict:
        """보고서를 새로 만든다(새 판). 보고서가 저장되고 hr_decide 에서 멈춘다. 판 불일치·키 오류는 예외로 올라온다."""
        with self._db() as c:
            sid = c.execute("SELECT session_id FROM interview_session WHERE application_id=%s AND status='finished' ORDER BY session_id DESC LIMIT 1", (aid,)).fetchone()
            ver = c.execute("SELECT coalesce(max(version),0)+1 FROM final_report WHERE application_id=%s AND interview_session_id=%s", (aid, sid[0] if sid else 0)).fetchone()[0]
        thread = f"s3:{aid}:{ver}"
        cfg = self._cfg(thread)
        self.s3.invoke({"application_id": aid, "version": ver}, cfg)
        return dict(self.s3.get_state(cfg).values or {})

    def _thread_for_latest(self, aid: int) -> tuple[str, dict]:
        """결정을 받을 thread. 최신 보고서 판의 thread 가 없으면(보고서만 있는 경우) 결정 대기 상태로 만든다."""
        ver = self._latest_version(aid)
        with self._db() as c:
            rid = c.execute("SELECT report_id FROM final_report WHERE application_id=%s ORDER BY created_at DESC, report_id DESC LIMIT 1", (aid,)).fetchone()
        if rid is None:
            raise LookupError("보고서가 없다")
        cfg = self._cfg(f"s3:{aid}:{ver}")
        snap = self.s3.get_state(cfg)
        if not snap.values or not snap.next:
            self.s3.invoke({"application_id": aid, "version": ver, "existing_report_id": rid[0]}, cfg)
        return f"s3:{aid}:{ver}", cfg

    def decide(self, aid: int, value: dict) -> dict:
        """담당자 결정 재개(LG-34). 결과({decision_id} 또는 {error})를 돌려준다."""
        _, cfg = self._thread_for_latest(aid)
        self.s3.invoke(Command(resume={**value, "phase": value.get("phase", "S3")}), cfg)
        return (self.s3.get_state(cfg).values or {}).get("decision_result") or {}

    def expire(self, aid: int) -> bool:
        _, cfg = self._thread_for_latest(aid)
        self.s3.invoke(Command(resume={"kind": "expire"}), cfg)
        return bool(((self.s3.get_state(cfg).values or {}).get("decision_result") or {}).get("finalized"))

    def rank(self, posting: str, mode: str = "insert") -> dict:
        cfg = self._cfg(f"rank:{posting}", settings()["s3"]["rank_recursion_limit"])
        self.rank_graph.invoke({"posting": posting, "mode": mode, "inserted": 0}, cfg)
        return dict(self.rank_graph.get_state(cfg).values or {})

"""S0 1차 서류 그래프(통합 TRD 3.6절): ingest → split_store → sparse_check → qualify → retrieve → score → hr_screen ⏸ → save_screen_decision → (T+14) 1차 확정 → handoff.
- T+7 신호에 지원 건마다 시작한다. 접수·수정 기간에는 시작하지 않는다(S0-01). 상태 변경은 코드 노드만 한다(R2).
- hr_screen 에서 사람 결정(합격·불합격·보류)을 기다린다. 결정은 T+14 까지 몇 번이든 바뀌고 쌓이기만 한다(S0-46).
- T+14 신호(expire)가 마지막 결정으로 확정한다: 합격 → 코딩 대기(안내는 날짜 작업이), 그 밖(불합격·보류·미결정) → 불합격(S0-48). 확정된 합격자만 handoff 를 만든다.
- thread_id = "s0:{application_id}". 체크포인트는 PostgresSaver 하나(LG-03)."""
from __future__ import annotations

from dataclasses import asdict
from typing import TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.rag import search as rag
from app.s0 import common, handoff, pipeline, qualify, retrieve, score, units as U
from app.settings import settings
from app.llm import trace

GRAPH_VERSION = "s0-1"
ERRORS = {"DECISION_WINDOW_CLOSED": "결정 기간이 끝났습니다", "SCREEN_NOT_OPEN": "아직 1차 평가가 시작되지 않았습니다", "SCREEN_ALREADY_FINAL": "이미 확정된 지원 건입니다"}


class S0State(TypedDict, total=False):
    application_id: int
    expire_only: bool
    skip: bool
    existing_eval: int | None
    eval_level: str
    ret: dict | None
    evaluation_id: int | None
    resume: dict | None
    decision_result: dict | None
    flags: list[str]
    done: bool


def _ret_to_json(ret: dict) -> dict:
    return {"hits": {k: [{"unit": x["unit"], "hit": asdict(x["hit"])} for x in v] for k, v in ret["hits"].items()}, "allowed": ret["allowed"],
            "req_to_resume": ret["req_to_resume"], "notes": ret["notes"], "units": ret["units"], "pairs": ret["pairs"]}


def _ret_from_json(d: dict) -> dict:
    out = dict(d)
    out["hits"] = {k: [{"unit": x["unit"], "hit": rag.Hit(**x["hit"])} for x in v] for k, v in d["hits"].items()}
    return out


def build_s0_graph(url: str, checkpointer):
    def connect() -> psycopg.Connection:
        return psycopg.connect(url, autocommit=True)

    def start_route(state: S0State) -> str:
        if state.get("expire_only"):
            return "expire_no_eval"
        return "hr_screen_existing" if state.get("existing_eval") else "ingest"

    def expire_no_eval(state: S0State) -> dict:
        """T+14 신호인데 평가 기록이 없는 건(평가 전에 기한이 지남): 평가를 돌리지 않고 미결정 → 불합격으로 확정한다(S0-48, R2)."""
        with connect() as c:
            return finalize(c, state["application_id"], [])

    def ingest(state: S0State) -> dict:
        with connect() as c:
            r = pipeline.ingest(c, state["application_id"])
        return {"skip": r["skip"], "flags": [], "done": False}

    def after_ingest(state: S0State) -> str:
        return END if state.get("skip") else "split_store"

    def split_store(state: S0State) -> dict:
        with connect() as c:
            U.build(c, state["application_id"])                              # 확정본으로 한 번만(S0-02)
        return {}

    def sparse(state: S0State) -> dict:
        with connect() as c:
            pipeline.sparse_check(c, state["application_id"])                # 알림만. 평가 입력을 바꾸지 않는다
        return {}

    def qualify_node(state: S0State) -> dict:
        with connect() as c:
            ex, _ = common.load_resume(c, state["application_id"])
            q = qualify.run(c, state["application_id"], ex, common.posting_info(c, state["application_id"]))
        return {"eval_level": q["eval_level"]}

    def retrieve_node(state: S0State) -> dict:
        with connect() as c:
            posting = common.posting_info(c, state["application_id"])
            level = state["eval_level"]
            reqs = common.requirements(c, posting["hrq_doc"], level, len(posting["levels"]) == 1 and level == "시니어")
            ret = retrieve.run(c, state["application_id"], posting, level, reqs)
        return {"ret": _ret_to_json(ret)}

    def score_node(state: S0State) -> dict:
        aid = state["application_id"]
        with connect() as c:
            ex, blind = common.load_resume(c, aid)
            posting = common.posting_info(c, aid)
            level = state["eval_level"]
            reqs = common.requirements(c, posting["hrq_doc"], level, len(posting["levels"]) == 1 and level == "시니어")
            ret = _ret_from_json(state["ret"])
            resume_text, _ = common.resume_block(ex, blind)
            vals, allowed = score.build_blocks(c, posting, level, reqs, ret, resume_text, {})
            result = score.evaluate(c, aid, vals, allowed, resume_text, blind)
            fallbacks = list(ret["notes"]) + [f"summary:{u['field']}:original_fallback" for u in ret["units"] if u["status"] == "original_fallback"]
            eid = score.save(c, aid, posting, {r["id"]: r for r in reqs}, result, fallbacks)
        return {"evaluation_id": eid, "ret": None}

    def hr_screen(state: S0State) -> dict:
        v = interrupt({"type": "screen", "application_id": state["application_id"], "evaluation_id": state.get("evaluation_id")})
        return {"resume": v}

    def hr_existing(state: S0State) -> dict:
        return {"evaluation_id": state["existing_eval"], "flags": [], "done": False}

    def save_decision(state: S0State) -> dict:
        aid, v = state["application_id"], state.get("resume") or {}
        flags = list(state.get("flags", []))
        with connect() as c:
            if v.get("kind") == "expire":
                return finalize(c, aid, flags)
            if v.get("phase") != "S0" or v.get("graph_version") != GRAPH_VERSION:
                flags.append(f"decision_ignored:{v.get('phase')}:{v.get('graph_version')}")
                return {"flags": flags, "decision_result": {"error": "PHASE_OR_VERSION_MISMATCH"}}
            try:
                did = c.execute("INSERT INTO screening_decisions(application_id,decision,decided_by,evaluation_id,reason) VALUES(%s,%s,%s,%s,%s) RETURNING decision_id",
                                (aid, v["decision"], v["decided_by"], state.get("evaluation_id"), v.get("reason"))).fetchone()[0]
                return {"decision_result": {"decision_id": did}}
            except psycopg.errors.RaiseException as e:
                code = str(e).split("\n")[0].strip()
                return {"decision_result": {"error": next((k for k in ERRORS if k in code), code)}}
            except psycopg.errors.CheckViolation:
                return {"decision_result": {"error": "decision"}}

    def finalize(c: psycopg.Connection, aid: int, flags: list[str]) -> dict:
        """T+14 신호: 마지막 결정으로 확정. 합격 → 코딩 대기, 그 밖(불합격·보류·미결정) → 불합격. 안내는 날짜 작업이 보낸다."""
        row = c.execute("SELECT last_decision FROM v_screen_due WHERE application_id=%s", (aid,)).fetchone()
        if not row:
            return {"decision_result": {"finalized": False}}
        last = row[0]
        with c.transaction():
            c.execute("INSERT INTO screening_decisions(application_id,decision,actor,reason) VALUES(%s,%s,'system:screen_expired',%s)",
                      (aid, "pass" if last == "pass" else "fail", "1차 확정" + ("" if last else " (미결정 → 불합격)") + (" (보류 → 불합격)" if last == "hold" else "")))
            if last == "pass":
                c.execute("UPDATE applications SET status='screen_passed' WHERE application_id=%s AND status='submitted'", (aid,))
                c.execute("UPDATE applications SET status='coding_waiting' WHERE application_id=%s AND status='screen_passed'", (aid,))
            else:
                c.execute("UPDATE applications SET status='screen_rejected', end_status='screen_fail' WHERE application_id=%s AND status='submitted'", (aid,))
        return {"decision_result": {"finalized": True, "passed": last == "pass"}, "done": True}

    def after_save(state: S0State) -> str:
        if state.get("done"):
            return "handoff" if (state.get("decision_result") or {}).get("passed") else END
        return "hr_screen"

    def handoff_node(state: S0State) -> dict:
        with connect() as c:
            try:
                r = handoff.run(c, state["application_id"])
            except Exception as e:  # noqa: BLE001  handoff 가 실패해도 응시는 막히지 않는다(S0-52)
                from app.llm import router
                if isinstance(e, router.AuthError):
                    raise
                r = {"failed": type(e).__name__}
        return {"flags": list(state.get("flags", [])) + [f"handoff:{r}"]}

    g = StateGraph(S0State)
    for name, fn in [("ingest", ingest), ("split_store", split_store), ("sparse_check", sparse), ("qualify", qualify_node), ("retrieve", retrieve_node),
                     ("score", score_node), ("hr_screen", hr_screen), ("hr_screen_existing", hr_existing), ("save_screen_decision", save_decision), ("handoff", handoff_node),
                     ("expire_no_eval", expire_no_eval)]:
        g.add_node(name, fn)
    g.add_conditional_edges(START, start_route, ["ingest", "hr_screen_existing", "expire_no_eval"])
    g.add_edge("expire_no_eval", END)
    g.add_conditional_edges("ingest", after_ingest, ["split_store", END])
    g.add_edge("split_store", "sparse_check")
    g.add_edge("sparse_check", "qualify")
    g.add_edge("qualify", "retrieve")
    g.add_edge("retrieve", "score")
    g.add_edge("score", "hr_screen")
    g.add_edge("hr_screen_existing", "hr_screen")
    g.add_edge("hr_screen", "save_screen_decision")
    g.add_conditional_edges("save_screen_decision", after_save, ["hr_screen", "handoff", END])
    g.add_edge("handoff", END)
    return g.compile(checkpointer=checkpointer)


class S0Graphs:
    """S0 그래프를 시작·재개하는 한 곳. S2Runner 와 같은 체크포인트 저장소를 쓴다."""

    def __init__(self, url: str, checkpointer):
        self.url = url
        self.graph = build_s0_graph(url, checkpointer)

    @staticmethod
    def _cfg(aid: int) -> dict:
        return trace.graph_config({"configurable": {"thread_id": f"s0:{aid}"}, "recursion_limit": settings()["s0"]["recursion_limit"]}, "S0", application_id=aid)

    def _db(self) -> psycopg.Connection:
        return psycopg.connect(self.url, autocommit=True)

    def start(self, aid: int) -> dict:
        """T+7 신호. 이미 평가가 있으면 다시 하지 않는다(여러 번 돌아도 같다)."""
        cfg = self._cfg(aid)
        snap = self.graph.get_state(cfg)
        if snap.values:
            if snap.next and not any(t.interrupts for t in snap.tasks):
                # 앞 실행이 노드 도중에 멈췄다(예: 호출 한도, NF-35): 사람 대기가 아니므로 멈춘 노드부터 이어서 돈다
                self.graph.invoke(None, cfg)
            return dict(self.graph.get_state(cfg).values)
        self.graph.invoke({"application_id": aid}, cfg)
        return dict(self.graph.get_state(cfg).values or {})

    def _ensure(self, aid: int) -> dict:
        cfg = self._cfg(aid)
        snap = self.graph.get_state(cfg)
        if not snap.values or not snap.next:
            with self._db() as c:
                ev = c.execute("SELECT evaluation_id FROM screening_evaluations WHERE application_id=%s ORDER BY evaluation_id DESC LIMIT 1", (aid,)).fetchone()
            if ev is None:
                raise LookupError("1차 평가가 없다")
            self.graph.invoke({"application_id": aid, "existing_eval": ev[0]}, cfg)
        return cfg

    def decide(self, aid: int, value: dict) -> dict:
        cfg = self._ensure(aid)
        self.graph.invoke(Command(resume={**value, "phase": value.get("phase", "S0")}), cfg)
        return (self.graph.get_state(cfg).values or {}).get("decision_result") or {}

    def expire(self, aid: int) -> dict:
        """T+14 신호. 평가 기록이 없는 건은 expire_no_eval 노드로 확정한다(예약 작업은 상태를 바꾸지 않는다, R2)."""
        try:
            cfg = self._ensure(aid)
        except LookupError:
            cfg = self._cfg(aid)
            self.graph.invoke({"application_id": aid, "expire_only": True}, cfg)
            return (self.graph.get_state(cfg).values or {}).get("decision_result") or {}
        self.graph.invoke(Command(resume={"kind": "expire"}), cfg)
        return (self.graph.get_state(cfg).values or {}).get("decision_result") or {}

"""S1 코딩 그래프(통합 TRD, 4.4절): wait_ct2 ⏸ → grade → assign_slot3 → wait_ct_end ⏸ → finalize.
- 3번 준비는 assign_slot3 노드 안에서 한다(app/s1/prepare.py): 에이전트판이면 3번 출제 에이전트(app/s1/agent.py), 규칙판이면 리뷰 → HyDE → 검색 → (critic) → 출제 → 검증.
  준비가 실패하거나 시간(coding.slot3_wait_seconds)을 넘으면 같은 등급의 미리 검증한 대체 문제로 배정하고 flags 에 남긴다.
- 신호는 두 개다: 2번 종료(ct2_done), 3번 종료(ct3_done). 중복 신호는 무시한다(CT-S05). 시간이 끝나면 timeout 신호가 같은 자리를 재개한다.
- 상태 변경(코딩 대기 → 화상 대기)은 finalize 코드 노드 한 곳이다(R2). thread_id = "s1:{application_id}"."""
from __future__ import annotations

import time
from typing import TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from psycopg.types.json import Jsonb

from app.s1 import finalize as FIN
from app.s1 import grade as G
from app.s1 import prepare as PREP
from app.s1 import review as RV
from app.s1 import session as S
from app.settings import settings
from app.llm import trace

GRAPH_VERSION = "s1-1"


class S1State(TypedDict, total=False):
    application_id: int
    session_id: int
    signal: str
    q1: float
    q2: float
    decision: dict
    slot3: bool
    flags: list[str]
    trace: dict
    prep_llm: int
    result: dict


def _last_partials(conn: psycopg.Connection, session_id: int) -> dict[int, dict]:
    """문항마다 마지막 제출의 부분 점수와 케이스별 판정. 제출이 없으면 0점."""
    out: dict[int, dict] = {}
    for aid_, slot, pid, ver in conn.execute("SELECT attempt_id, slot, problem_id, version FROM coding_attempt WHERE session_id=%s ORDER BY slot", (session_id,)).fetchall():
        r = conn.execute("SELECT partial_score, case_verdicts FROM coding_submission WHERE attempt_id=%s ORDER BY submission_id DESC LIMIT 1", (aid_,)).fetchone()
        kills = {n: [int(k) for k in ks if str(k).isdigit()] for n, ks in conn.execute("SELECT case_no, kills FROM coding_case WHERE problem_id=%s AND version=%s", (pid, ver)).fetchall()}
        meta = conn.execute("SELECT meta FROM coding_problem WHERE problem_id=%s AND version=%s", (pid, ver)).fetchone()[0]
        kinds = {i: w.get("kind") for i, w in enumerate((meta.get("verify") or {}).get("wrongs") or [])}
        out[slot] = {"slot": slot, "partial": float(r[0]) if r and r[0] is not None else 0.0, "verdicts": [{"case_no": v["case_no"], "group": v["group"], "verdict": v["verdict"]} for v in (r[1] if r else [])],
                     "kills": kills, "wrong_kind": kinds, "attempt_id": aid_}
    return out


def build_s1_graph(url: str, checkpointer):
    def connect() -> psycopg.Connection:
        return psycopg.connect(url, autocommit=True)

    def wait_ct2(state: S1State) -> dict:
        v = interrupt({"type": "wait_ct2", "application_id": state["application_id"]})
        return {"signal": (v or {}).get("kind", "ct2_done"), "flags": []}

    def grade_node(state: S1State) -> dict:
        with connect() as c:
            S.wait_grading(c, state["session_id"])
            parts = _last_partials(c, state["session_id"])
            q1, q2 = parts.get(1, {}).get("partial", 0.0), parts.get(2, {}).get("partial", 0.0)
            d = G.decide(q1, q2, [parts[k] for k in (1, 2) if k in parts])
        return {"q1": q1, "q2": q2, "decision": d}

    def assign_slot3(state: S1State) -> dict:
        """3번 준비(app/s1/prepare.py): 에이전트판이면 3번 출제 에이전트, 규칙판이면 리뷰 → HyDE → 검색 → (critic) → 유형 → 출제 → 검증 → (에디터) → 배정, 실패하면 같은 등급의 대체 문제. 대기 시간은 시험 시계에 넣지 않는다(마감을 그만큼 미룬다)."""
        flags = list(state.get("flags", []))
        t0 = time.time()
        with connect() as c:
            s = c.execute("SELECT status, deadline_at FROM coding_session WHERE session_id=%s", (state["session_id"],)).fetchone()
            if state.get("signal") == "timeout" or s[0] != "active":
                return {"slot3": False, "flags": flags + ["no_slot3_time_up"]}
            ended = c.execute("SELECT ended_at FROM coding_attempt WHERE session_id=%s AND slot=2", (state["session_id"],)).fetchone()[0]
            S.wait_grading(c, state["session_id"])
            res = PREP.Prep(c, state["application_id"], state["session_id"], state["decision"], started=t0).run()
            pid = res["problem_id"]
            if not pid:
                return {"slot3": False, "flags": flags + res["flags"] + ["no_slot3_problem"], "trace": res["trace"], "prep_llm": res["llm_calls"]}
            ver = c.execute("SELECT version FROM coding_problem WHERE problem_id=%s ORDER BY version DESC LIMIT 1", (pid,)).fetchone()[0]
            reason = ("fallback_same_grade:" + state["decision"]["grade"]) if res["fallback"] else "generated:" + res["trace"].get("path", "rule")
            with c.transaction():
                c.execute("INSERT INTO coding_attempt(session_id,slot,problem_id,version,assigned_reason) VALUES(%s,3,%s,%s,%s)", (state["session_id"], pid, ver, reason))
                c.execute("UPDATE coding_session SET deadline_at = deadline_at + (now() - %s::timestamptz) WHERE session_id=%s", (ended, state["session_id"]))
        return {"slot3": True, "flags": flags + res["flags"], "trace": res["trace"], "prep_llm": res["llm_calls"]}

    def after_assign(state: S1State) -> str:
        return "wait_ct_end" if state.get("slot3") else "finalize"

    def wait_ct_end(state: S1State) -> dict:
        v = interrupt({"type": "wait_ct_end", "application_id": state["application_id"]})
        return {"signal": (v or {}).get("kind", "ct3_done")}

    def finalize(state: S1State) -> dict:
        aid, sid = state["application_id"], state["session_id"]
        with connect() as c:
            S.wait_grading(c, sid)
            parts = _last_partials(c, sid)
            d = state["decision"]
            q3p = parts[3]["partial"] if 3 in parts else None
            q3s = G.scaled(d["grade"], q3p) if q3p is not None else None
            flags = list(state.get("flags", []))
            budget = RV.LlmBudget(settings()["coding"]["finalize_llm_cap"])          # 3번 리뷰(또는 빠진 1·2번 리뷰) + 난이도 조정
            FIN.review_missing(c, aid, sid, budget, flags)
            summary = FIN.merged_summary(c, sid)
            band = FIN.band_result(c, aid, sid, d["grade"], q3s, budget, flags)
            with c.transaction():
                FIN.write_result(c, sid, state, q3p, q3s, flags, band, summary, {"llm_calls": budget.used, "by_node": budget.by_node}, int(state.get("prep_llm", 0)) + budget.used)
                c.execute("UPDATE coding_session SET status='finished', ended_at=COALESCE(ended_at, now()) WHERE session_id=%s", (sid,))
                c.execute("UPDATE coding_attempt SET ended_at=COALESCE(ended_at, now()) WHERE session_id=%s", (sid,))
                c.execute("UPDATE applications SET status='coding' WHERE application_id=%s AND status='coding_waiting'", (aid,))          # 화상 대기(R2: 이 노드만 바꾼다)
        return {"result": {"q3_scaled": q3s, "grade": d["grade"], "q1": state["q1"], "q2": state["q2"], "band": band["band"]}}

    g = StateGraph(S1State)
    for name, fn in [("wait_ct2", wait_ct2), ("grade", grade_node), ("assign_slot3", assign_slot3), ("wait_ct_end", wait_ct_end), ("finalize", finalize)]:
        g.add_node(name, fn)
    g.add_edge(START, "wait_ct2")
    g.add_edge("wait_ct2", "grade")
    g.add_edge("grade", "assign_slot3")
    g.add_conditional_edges("assign_slot3", after_assign, ["wait_ct_end", "finalize"])
    g.add_edge("wait_ct_end", "finalize")
    g.add_edge("finalize", END)
    return g.compile(checkpointer=checkpointer)


class S1Graphs:
    def __init__(self, url: str, checkpointer):
        self.url = url
        self.graph = build_s1_graph(url, checkpointer)

    @staticmethod
    def _cfg(aid: int) -> dict:
        return trace.graph_config({"configurable": {"thread_id": f"s1:{aid}"}, "recursion_limit": settings()["coding"]["recursion_limit_graph"]}, "S1", application_id=aid)

    def start(self, aid: int, session_id: int) -> None:
        cfg = self._cfg(aid)
        if self.graph.get_state(cfg).values:
            return
        self.graph.invoke({"application_id": aid, "session_id": session_id}, cfg)

    def _waiting(self, aid: int) -> str | None:
        snap = self.graph.get_state(self._cfg(aid))
        return snap.next[0] if snap.next else None

    def signal(self, aid: int, kind: str) -> bool:
        """ct2_done · ct3_done · timeout. 대기 중인 자리가 아니면 무시한다(중복 신호, CT-S05). 돌려주는 값: 재개했는가."""
        waiting = self._waiting(aid)
        ok = (kind == "ct2_done" and waiting == "wait_ct2") or (kind == "ct3_done" and waiting == "wait_ct_end") or (kind == "timeout" and waiting in ("wait_ct2", "wait_ct_end"))
        if not ok:
            return False
        self.graph.invoke(Command(resume={"kind": kind}), self._cfg(aid))
        return True

    def result(self, aid: int) -> dict:
        return (self.graph.get_state(self._cfg(aid)).values or {}).get("result") or {}

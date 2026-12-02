"""D 문서 편입 그래프(DOC-01): 문서 한 건마다 thread 하나(`doc:{run_id}`). 지원 건 그래프와는 공고 한 행에서만 만난다.
agent → 문서 확인 ⏸ → 인력 요청 검토 ⏸ → 공고 초안 → 게시 ⏸(공고마다). 비기술 문서는 agent → 승인 ⏸.
- 사람이 하는 세 단계(문서 확인·인력 요청 확정·게시)는 interrupt 로 멈추고, 자동으로 넘기지 않는다(R1). 재개 값 하나로 이어진다(LG-34).
- 서버를 강제 종료해도 같은 thread 로 이어진다(체크포인트는 PostgresSaver 하나). 상태 변경은 코드 노드에서만 한다(R2)."""
from __future__ import annotations

import json
from typing import TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.d import agent, posting as PO, runs, staffing as ST
from app.settings import settings
from app.llm import trace


class DState(TypedDict, total=False):
    run_id: int
    status: str
    resume: dict | None
    result: dict | None
    postings: list[str]
    published: list[str]
    done: bool


def build_d_graph(url: str, checkpointer):
    def connect() -> psycopg.Connection:
        return psycopg.connect(url, autocommit=True)

    def agent_node(state: DState) -> dict:
        agent.run_agent(url, state["run_id"])
        with connect() as c:
            s = runs.after_agent(c, state["run_id"])
        return {"status": s["status"], "published": [], "postings": [], "done": False}

    def after_agent(state: DState) -> str:
        return {"awaiting_confirm": "wait_confirm", "non_tech_pending": "wait_approval"}.get(state["status"], END)

    # ---- 문서 확인 ⏸
    def wait_confirm(state: DState) -> dict:
        return {"resume": interrupt({"type": "doc_confirm", "run_id": state["run_id"]})}

    def do_confirm(state: DState) -> dict:
        v = state.get("resume") or {}
        with connect() as c:
            try:
                out = runs.confirm_docs(c, state["run_id"], v["admin"])
                return {"result": {"ok": True, **out}, "status": "awaiting_staffing" if out["staffing"] else "applied"}
            except runs.RunError as e:
                return {"result": {"error": e.code, "message": str(e)}}

    def after_confirm(state: DState) -> str:
        if (state.get("result") or {}).get("error"):
            return "wait_confirm"
        return "wait_staffing" if state.get("status") == "awaiting_staffing" else END

    # ---- 인력 요청 검토 ⏸
    def wait_staffing(state: DState) -> dict:
        return {"resume": interrupt({"type": "staffing_review", "run_id": state["run_id"]})}

    def do_staffing(state: DState) -> dict:
        v = state.get("resume") or {}
        with connect() as c:
            if v.get("kind") == "reject":
                try:
                    runs.reject_staffing(c, state["run_id"], v["admin"], v.get("reason", ""))
                    return {"result": {"ok": True, "rejected": True}, "done": True}
                except runs.RunError as e:
                    return {"result": {"error": e.code, "message": str(e)}}
            try:
                out = ST.confirm(url, state["run_id"], v["final"], v["admin"], fail_at=v.get("fail_at"))
            except ST.StaffingInvalid as e:
                return {"result": {"error": "STAFFING_INVALID", "message": str(e), "errors": e.errors}}
            except Exception as e:  # noqa: BLE001  DB 실패: 코퍼스도 되돌려졌다(DOC-90). 인력 요청은 그대로 대기다
                return {"result": {"error": "CONFIRM_FAILED", "message": f"{type(e).__name__}: {str(e)[:120]}"}}
            return {"result": {"ok": True, **out}, "postings": [p["posting_code"] for p in out["postings"]]}

    def after_staffing(state: DState) -> str:
        r = state.get("result") or {}
        if r.get("error"):
            return "wait_staffing"
        return END if r.get("rejected") else "draft_postings"

    # ---- 공고 초안 → 게시 ⏸
    def draft_postings(state: DState) -> dict:
        with connect() as c:
            for code in state.get("postings", []):
                try:
                    PO.draft(c, code)
                except Exception as e:  # noqa: BLE001  초안이 실패해도 지원을 막지 않는다. 담당자가 다시 생성한다(DOC-100)
                    c.execute("INSERT INTO admin_notifications(kind,body) VALUES('posting_blocked',%s)", (f"공고 초안을 만들지 못했습니다({code}): {type(e).__name__}",))
        return {}

    def wait_publish(state: DState) -> dict:
        return {"resume": interrupt({"type": "publish", "run_id": state["run_id"], "postings": [p for p in state.get("postings", []) if p not in state.get("published", [])]})}

    def do_publish(state: DState) -> dict:
        v = state.get("resume") or {}
        with connect() as c:
            try:
                out = PO.publish(c, v["posting_code"], v["admin"])
            except PO.PublishBlocked as e:
                return {"result": {"error": e.code, "message": str(e)}}
        pub = state.get("published", []) + [v["posting_code"]]
        return {"result": {"ok": True, **out}, "published": pub, "done": len(pub) >= len(state.get("postings", []))}

    def after_publish(state: DState) -> str:
        return END if state.get("done") else "wait_publish"

    # ---- 비기술: 승인 ⏸
    def wait_approval(state: DState) -> dict:
        return {"resume": interrupt({"type": "approval", "run_id": state["run_id"]})}

    def do_approval(state: DState) -> dict:
        v = state.get("resume") or {}
        with connect() as c:
            try:
                out = runs.approve_candidates(c, url, state["run_id"], v["admin"], approve=bool(v.get("approve", True)))
                return {"result": {"ok": True, **out}}
            except runs.RunError as e:
                return {"result": {"error": e.code, "message": str(e)}}

    g = StateGraph(DState)
    for n, f in [("agent", agent_node), ("wait_confirm", wait_confirm), ("do_confirm", do_confirm), ("wait_staffing", wait_staffing), ("do_staffing", do_staffing),
                 ("draft_postings", draft_postings), ("wait_publish", wait_publish), ("do_publish", do_publish), ("wait_approval", wait_approval), ("do_approval", do_approval)]:
        g.add_node(n, f)
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", after_agent, ["wait_confirm", "wait_approval", END])
    g.add_edge("wait_confirm", "do_confirm")
    g.add_conditional_edges("do_confirm", after_confirm, ["wait_confirm", "wait_staffing", END])
    g.add_edge("wait_staffing", "do_staffing")
    g.add_conditional_edges("do_staffing", after_staffing, ["wait_staffing", "draft_postings", END])
    g.add_edge("draft_postings", "wait_publish")
    g.add_edge("wait_publish", "do_publish")
    g.add_conditional_edges("do_publish", after_publish, ["wait_publish", END])
    g.add_edge("wait_approval", "do_approval")
    g.add_edge("do_approval", END)
    return g.compile(checkpointer=checkpointer)


class DGraphs:
    def __init__(self, url: str, checkpointer):
        self.url = url
        self.graph = build_d_graph(url, checkpointer)

    @staticmethod
    def _cfg(run_id: int) -> dict:
        return trace.graph_config({"configurable": {"thread_id": f"doc:{run_id}"}, "recursion_limit": settings()["doc_agent"]["max_steps"] * 2 + 20}, "D", run_id=run_id)

    def start(self, run_id: int) -> dict:
        cfg = self._cfg(run_id)
        self.graph.invoke({"run_id": run_id}, cfg)
        return dict(self.graph.get_state(cfg).values or {})

    def state(self, run_id: int) -> dict:
        snap = self.graph.get_state(self._cfg(run_id))
        return {"values": dict(snap.values or {}), "next": list(snap.next or [])}

    def resume(self, run_id: int, value: dict) -> dict:
        cfg = self._cfg(run_id)
        if not self.graph.get_state(cfg).next:
            raise LookupError("이어갈 단계가 없습니다")
        self.graph.invoke(Command(resume=value), cfg)
        return (self.graph.get_state(cfg).values or {}).get("result") or {}

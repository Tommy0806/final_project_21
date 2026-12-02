"""지원 철회 그래프(R2, APP-45, S3-54, DB-33): 지원자의 철회 요청을 받아 지원 건 상태를 바꾸는 코드 노드 하나.
- 철회 API 는 본인 확인·진행 중 여부만 보고 이 그래프를 시작한다. 상태(withdrawn)는 이 노드가 바꾼다. LLM 호출은 없다.
- 1차 평가 전(submitted)이면 'pre_screen', 코딩·화상 단계면 'exam' 으로 남긴다. 단계는 노드가 DB 의 지금 상태로 정한다.
- thread_id = "withdraw:{application_id}". 조건부 UPDATE 라 두 번 와도 결과가 같다(이미 끝난 건은 바뀌지 않는다)."""
from __future__ import annotations

from typing import TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph

from app.applications.service import ACTIVE_NOT as ENDED   # 철회할 수 없는 상태(끝난 지원). 목록은 한 곳에만 둔다
from app.llm import trace
from app.settings import settings

GRAPH_VERSION = "withdraw-1"


class WithdrawState(TypedDict, total=False):
    application_id: int
    result: dict


def build_withdraw_graph(url: str, checkpointer):
    def mark_withdrawn(state: WithdrawState) -> dict:
        aid = state["application_id"]
        with psycopg.connect(url, autocommit=True) as c:
            with c.transaction():
                row = c.execute("""UPDATE applications SET status='withdrawn', withdrawn_at=now(),
                                     withdrawn_stage=CASE WHEN status='submitted' THEN 'pre_screen' ELSE 'exam' END, end_status='withdrawn'
                                   WHERE application_id=%s AND status <> ALL(%s) AND purged_at IS NULL
                                   RETURNING withdrawn_stage""", (aid, list(ENDED))).fetchone()
        return {"result": {"withdrawn": row is not None, "stage": row[0] if row else None}}

    g = StateGraph(WithdrawState)
    g.add_node("mark_withdrawn", mark_withdrawn)
    g.add_edge(START, "mark_withdrawn")
    g.add_edge("mark_withdrawn", END)
    return g.compile(checkpointer=checkpointer)


class WithdrawGraphs:
    def __init__(self, url: str, checkpointer):
        self.url = url
        self.graph = build_withdraw_graph(url, checkpointer)

    @staticmethod
    def _cfg(aid: int) -> dict:
        return trace.graph_config({"configurable": {"thread_id": f"withdraw:{aid}"}, "recursion_limit": settings()["jobs"]["withdraw_recursion_limit"]},
                                  "WITHDRAW", application_id=aid)

    def withdraw(self, aid: int) -> dict:
        """철회 요청 한 건. 돌려주는 값: {withdrawn: 이번에 바뀌었는가, stage}."""
        self.graph.invoke({"application_id": aid}, self._cfg(aid))
        return dict((self.graph.get_state(self._cfg(aid)).values or {}).get("result") or {})

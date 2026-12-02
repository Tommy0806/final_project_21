"""안내 발송 그래프(R2, S0-48, DB-TRD 5·6절): 지원 건 하나의 시각이 지난 안내를 만들고 보내는 코드 노드 하나.
- 예약 작업은 "안내 시각이 됐다"는 신호(이 그래프 시작)만 보낸다. 안내 행 만들기(v_notice_due)와 보내기는 이 노드가 한다. LLM 호출은 없다.
- thread_id = "notice:{application_id}". 같은 건에 두 번 신호가 와도 안내 UNIQUE(notice_once) 와 상태 조건 때문에 결과가 같다(OP-03).
- 상태(체크포인트)에는 개수만 둔다. 받는 주소·본문은 넣지 않는다."""
from __future__ import annotations

from typing import TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph

from app.llm import trace
from app.service import notices
from app.settings import settings

GRAPH_VERSION = "notice-1"


class NoticeState(TypedDict, total=False):
    application_id: int
    result: dict


def build_notice_graph(url: str, checkpointer):
    def send_notices(state: NoticeState) -> dict:
        with psycopg.connect(url, autocommit=True) as c:
            return {"result": notices.send_for(c, state["application_id"])}

    g = StateGraph(NoticeState)
    g.add_node("send_notices", send_notices)
    g.add_edge(START, "send_notices")
    g.add_edge("send_notices", END)
    return g.compile(checkpointer=checkpointer)


class NoticeGraphs:
    def __init__(self, url: str, checkpointer):
        self.url = url
        self.graph = build_notice_graph(url, checkpointer)

    @staticmethod
    def _cfg(aid: int) -> dict:
        return trace.graph_config({"configurable": {"thread_id": f"notice:{aid}"}, "recursion_limit": settings()["jobs"]["notice_recursion_limit"]},
                                  "NOTICE", application_id=aid)

    def send(self, aid: int) -> dict:
        """안내 신호 한 건. 돌려주는 값: {created, sent, failed, skipped}."""
        self.graph.invoke({"application_id": aid}, self._cfg(aid))
        return dict((self.graph.get_state(self._cfg(aid)).values or {}).get("result") or {})

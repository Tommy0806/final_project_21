"""전형 마감(T+35) 그래프(LG-40·42, OP-07, S3-71): 기다리는 그래프가 없는 지원 건을 불참으로 돌리는 코드 노드 하나.
- 예약 작업은 "전형 마감이 됐다"는 신호(이 그래프 시작)만 보낸다. 상태는 이 노드가 바꾼다(R2). LLM 호출은 없다.
- 화상에서 담당자 대기(S2.wait_staff) 중인 건은 이 그래프가 아니라 S2 그래프를 T35 신호로 재개한다(그 노드가 바꾼다).
- 불참 안내는 보내지 않는다(S3-71a, OP-14). 보관 기한은 보관 작업이 채운다(DB-34).
- thread_id = "close:{application_id}". 같은 건에 두 번 신호가 와도 조건부 UPDATE 라 결과가 같다(OP-03)."""
from __future__ import annotations

from typing import TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph

from app.llm import trace
from app.settings import settings

GRAPH_VERSION = "close-1"
NO_SHOW_FROM = ("coding_waiting", "coding", "interview")      # 0001 상태 전이 표에서 no_show 로 갈 수 있는 상태


class CloseState(TypedDict, total=False):
    application_id: int
    result: dict


def build_close_graph(url: str, checkpointer):
    def mark_no_show(state: CloseState) -> dict:
        aid = state["application_id"]
        with psycopg.connect(url, autocommit=True) as c:
            with c.transaction():
                n = c.execute("""UPDATE applications a SET status='no_show', end_status='no_show' FROM job_postings p
                                 WHERE a.application_id=%s AND p.posting_code=a.posting_code AND a.status = ANY(%s)
                                   AND a.purged_at IS NULL AND now() >= p.close_at""", (aid, list(NO_SHOW_FROM))).rowcount
        return {"result": {"no_show": n == 1}}

    g = StateGraph(CloseState)
    g.add_node("mark_no_show", mark_no_show)
    g.add_edge(START, "mark_no_show")
    g.add_edge("mark_no_show", END)
    return g.compile(checkpointer=checkpointer)


class CloseGraphs:
    def __init__(self, url: str, checkpointer):
        self.url = url
        self.graph = build_close_graph(url, checkpointer)

    @staticmethod
    def _cfg(aid: int) -> dict:
        return trace.graph_config({"configurable": {"thread_id": f"close:{aid}"}, "recursion_limit": settings()["jobs"]["close_recursion_limit"]},
                                  "CLOSE", application_id=aid)

    def no_show(self, aid: int) -> bool:
        """T+35 신호 한 건. 돌려주는 값: 이번에 불참으로 바뀌었는가."""
        self.graph.invoke({"application_id": aid}, self._cfg(aid))
        return bool(((self.graph.get_state(self._cfg(aid)).values or {}).get("result") or {}).get("no_show"))

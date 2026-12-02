"""S2 그래프 실행기: 시작·재개 한 곳(LG-34). thread_id = application_id. 체크포인트는 PostgresSaver 하나(IV-N02, LG-03).
- 재개 값은 pydantic 으로 검증한다. 형식 오류는 ResumeInvalid(→ API 4xx)(LG-33).
- 재개 값의 phase 가 다르면 무시하고 flags 에 기록한다(LG-32).
- 판(에이전트판 ↔ 규칙판)이 다르면 재개를 거절한다(IV-A10, 웹은 409)."""
from __future__ import annotations

from typing import Any

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import ValidationError

from app.graph.s2_graph import Deps, build_graph, version_for
from app.graph.close_graph import CloseGraphs
from app.graph.d_graph import DGraphs
from app.graph.notice_graph import NoticeGraphs
from app.graph.withdraw_graph import WithdrawGraphs
from app.graph.s0_graph import S0Graphs
from app.graph.s1_graph import S1Graphs
from app.graph.s3_graph import S3Graphs
from app.graph.schemas import SCHEMAS
from app.settings import database_url, settings
from app.llm import trace


class VersionConflict(RuntimeError):
    """저장된 그래프 판과 지금 판이 다르다(409)."""


class ResumeInvalid(ValueError):
    """재개 값 형식 오류(4xx)."""


class NothingToResume(RuntimeError):
    pass


class S2Runner:
    def __init__(self, url: str | None = None, ce_fn=None):
        self.url = url or database_url()
        # 웹 요청이 동시에 들어와도 안전하도록 풀을 쓴다(체크포인트 저장소는 PostgreSQL 하나, IV-N02)
        self._pool = ConnectionPool(self.url, min_size=1, max_size=8, open=True,
                                    kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0})
        self.checkpointer = PostgresSaver(self._pool)
        self.checkpointer.setup()
        self.d = DGraphs(self.url, self.checkpointer)            # D 문서 편입 그래프(문서 한 건 = thread 하나)
        self.s0 = S0Graphs(self.url, self.checkpointer)          # S0 1차 서류 그래프
        self.s1 = S1Graphs(self.url, self.checkpointer)          # S1 코딩 그래프(2번 종료·3번 종료 신호)
        self.s3 = S3Graphs(self.url, self.checkpointer)          # S3 종합 평가·공고 순위 그래프(같은 체크포인트 저장소)
        self.close_g = CloseGraphs(self.url, self.checkpointer)  # 전형 마감(T+35) 불참 처리 그래프
        self.notice_g = NoticeGraphs(self.url, self.checkpointer)    # 안내 발송 그래프(thread notice:{지원 건}, R2)
        self.withdraw_g = WithdrawGraphs(self.url, self.checkpointer)  # 지원 철회 그래프(thread withdraw:{지원 건}, R2)
        self.graph = build_graph(Deps(self.url, ce_fn=ce_fn, s3=self.s3), self.checkpointer)

    def close(self) -> None:
        self._pool.close()

    # ---------------------------------------------------------------- 공통
    def _config(self, application_id: int) -> dict:
        agent = settings()["agent"]
        limit = agent["recursion_limit"]         # 서브그래프마다 명시(LG-07). 규칙판은 더 작게
        return trace.graph_config({"configurable": {"thread_id": str(application_id)}, "recursion_limit": limit}, "S2", application_id=application_id)

    def _config_for(self, application_id: int, version: str) -> dict:
        cfg = self._config(application_id)
        a = settings()["agent"]
        cfg["recursion_limit"] = a["recursion_limit"] if version.endswith("agent-1") else a["rule_recursion_limit"]
        return cfg

    def _out(self, result: dict, application_id: int) -> dict:
        snap = self.graph.get_state(self._config(application_id))
        values = dict(snap.values or {})
        intr = None
        for task in snap.tasks or []:
            if task.interrupts:
                intr = task.interrupts[0].value
                break
        status = "interrupted" if intr is not None else ("rejected" if values.get("rejected") else "done")
        return {"status": status, "interrupt": intr, "rejected": values.get("rejected"), "state": values}

    # ---------------------------------------------------------------- 시작
    def start(self, application_id: int, *, agent: bool | None = None) -> dict:
        use_agent = settings()["agent"]["lead_s2"] if agent is None else agent
        ver = version_for(bool(use_agent))
        cfg = self._config_for(application_id, ver)
        existing = self.graph.get_state(cfg)
        if existing.values:                       # 이미 시작한 건: 판이 같을 때만 이어서(IV-A10)
            if existing.values.get("graph_version") != ver:
                raise VersionConflict(f"저장된 판 {existing.values.get('graph_version')} ≠ 지금 판 {ver}")
            return self._out({}, application_id)
        res = self.graph.invoke({"graph_version": ver, "application_id": application_id, "flags": []}, cfg)
        return self._out(res, application_id)

    # ---------------------------------------------------------------- 재개
    def pending_interrupt(self, application_id: int) -> dict | None:
        snap = self.graph.get_state(self._config(application_id))
        for task in snap.tasks or []:
            if task.interrupts:
                return task.interrupts[0].value
        return None

    def resume(self, application_id: int, value: dict, *, agent: bool | None = None) -> dict:
        cfg0 = self._config(application_id)
        snap = self.graph.get_state(cfg0)
        if not snap.values:
            raise NothingToResume("시작하지 않은 지원 건")
        stored = snap.values.get("graph_version", "")
        want = version_for(bool(settings()["agent"]["lead_s2"] if agent is None else agent))
        if stored != want:
            raise VersionConflict(f"저장된 판 {stored} ≠ 지금 판 {want}")        # 불일치 재개 0건(IV-A10)
        intr = self.pending_interrupt(application_id)
        if intr is None:
            raise NothingToResume("기다리는 멈춤이 없다")
        if value.get("phase") != "S2":                                              # LG-32: 단계가 다르면 무시하고 기록
            # update_state 를 그냥 부르면 대기 중인 멈춤이 사라진다. 대기 중인 노드로 들어오는 노드의 이름으로 기록하면
            # 그 노드의 다음 칸(= 같은 멈춤)이 다시 대기 상태가 된다.
            pending = snap.next[0] if snap.next else None
            src = self._predecessor(pending) if pending else None
            if src:
                self.graph.update_state(cfg0, {"flags": list(snap.values.get("flags", [])) + [f"ignored_resume_phase:{value.get('phase')}"]},
                                        as_node=src)
                self.graph.invoke(None, self._config_for(application_id, stored))   # 같은 멈춤에 다시 도달한다(앞 코드에 부작용 없음, LG-31)
            return self._out({}, application_id)
        schema = SCHEMAS[intr["type"]]
        try:
            parsed = schema(**value).model_dump()
        except ValidationError as e:
            raise ResumeInvalid(str(e)) from e
        if intr["type"] == "ask" and parsed["item"] != intr["item"]:                # 지난 문항의 답이 늦게 온 경우
            raise ResumeInvalid(f"문항 번호가 맞지 않는다: 기다리는 {intr['item']} ≠ {parsed['item']}")
        res = self.graph.invoke(Command(resume=parsed), self._config_for(application_id, stored))
        return self._out(res, application_id)

    def _predecessor(self, node: str) -> str | None:
        g = self.graph.get_graph()
        cands = [e.source for e in g.edges if e.target == node and e.source not in ("__start__", node)]
        return cands[0] if cands else None

    def snapshot(self, application_id: int) -> dict:
        return dict(self.graph.get_state(self._config(application_id)).values or {})

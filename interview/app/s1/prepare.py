"""3번 준비 진입점: 에이전트판(기본)과 규칙판(AGENT_LEAD_S1=0 이거나 에이전트가 실패했을 때의 대체 경로).
규칙판은 도구(S1Tools)를 정해진 순서로 부르는 얇은 경로다. 에이전트가 중간에 실패하면 지금까지의 상태에서 이어서 규칙판이 남은 준비를 한다(상한을 다시 쓰지 않는다).
상한(R7)과 시간(600초)은 도구가 지킨다. 실패(호출·형식·검증·시간·상한)는 같은 등급의 대체 문제로 넘어가고 fallback_flags 에 이유를 남긴다. 401·403(AuthError)은 멈춘다.
어느 경로였는지 기록한다(trace.path): agent | rule | agent→rule."""
from __future__ import annotations

import os

import psycopg

from app.llm import router
from app.s1 import agent as AG
from app.s1.tools import Rejected, S1Tools


def agent_lead() -> bool:
    """AGENT_LEAD_S1: 기본 켬. 0 이면 규칙판(전환은 응시 중인 건이 없을 때만 받는다 — 운영 절차)."""
    return os.environ.get("AGENT_LEAD_S1", "1") != "0"


def _try(t: S1Tools, label: str, fn, *a):
    """도구 한 번. 실패하면 flags 에 남기고 None. AuthError 는 올린다. 돌려주는 값: 도구 결과 또는 None."""
    try:
        return fn(*a)
    except router.AuthError:
        raise
    except Rejected as r:
        t.flags.append(f"{label}_rejected:{r.code}")
    except Exception as e:  # noqa: BLE001
        t.flags.append(f"{label}_failed:{type(e).__name__}")
    return None


def run_rule(t: S1Tools) -> None:
    """남은 준비를 정해진 순서로 한다. 이미 끝난 단계는 건너뛴다."""
    for slot in sorted(t.attempt_of):
        if slot in t.summaries:
            continue
        if _try(t, f"review{slot}", t.review_code, slot) is None:                     # 실패하면 채점 결과만으로 요약을 만든다
            f = t.facts[slot]
            t.summaries[slot] = {"slot": slot, "type": f["type"], "algorithms": [], "weak_tags": [], "failed_groups": f.get("failed_groups", []), "partial": f.get("partial", 0.0),
                                 "timeout": f.get("timeout", False), "quality": None}

    def late() -> bool:
        if t.left() <= 0:
            t.flags.append("timeout_600")
            t.use_fallback("timeout")
            return True
        return False

    if t.done or late():
        return
    if t.hyde is None and _try(t, "hyde", t.make_hyde) is None:
        t.use_fallback("hyde_failed")
        return
    if t.sr is None:
        if late():
            return
        if _try(t, "search", t.search_units) is None:
            t.use_fallback("search_failed")
            return
    need, _ = t.critic_state()
    if need and not t.critic_ran and not late():
        if _try(t, "critic", t.run_critic) is None:
            t.critic_waived = True                                                    # 필수 critic 이 실패했다: 건너뛰고 기록(flags)한다
    if t.draft is None:
        if late():
            return
        if _try(t, "write", t.write_problem) is None or t.draft is None:
            t.use_fallback("generate_failed")
            return
    for attempt in range(2):                                                          # 검증 → (에디터 → 재검증)
        if late():
            return
        r = _try(t, "verify", t.verify_problem)
        if t.done:
            return
        if r is None:
            t.use_fallback("verify_error")
            return
        if attempt == 0:
            if late():
                return
            if _try(t, "fix", t.fix_problem) is None:
                t.use_fallback("editor_failed")
                return
    t.use_fallback("verify_failed_after_fix")


class Prep:
    def __init__(self, conn: psycopg.Connection, aid: int, session_id: int, decision: dict, started: float | None = None):
        self.conn = conn
        self.t = S1Tools(conn, aid, session_id, decision, started)

    def run(self) -> dict:
        t, path = self.t, "rule"
        if agent_lead():
            path = "agent"
            try:
                t.trace["agent"] = AG.run_agent(t, self.conn)
            except router.AuthError:
                raise
            except Exception as e:  # noqa: BLE001  호출·형식 오류: 규칙판이 남은 준비를 이어서 한다
                t.flags.append(f"agent_failed:{type(e).__name__}")
            if not t.done:
                path = "agent→rule"
        if not t.done:
            run_rule(t)
        if not t.done:
            t.use_fallback("no_result")
        return t.result(path)

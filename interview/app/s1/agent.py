"""S1 에이전트판(CT-A01~A05). 에이전트가 도구를 고르고 순서·상한은 도구(S1Tools)와 카운터가 지킨다(R7). 에이전트의 글은 등급·점수를 바꿀 수 없다(CT-A02).
에이전트가 보는 것: 알고리즘 이름·약점 태그·품질 수준·문서 ID·검증 오류 코드. 못 보는 것: 지원자 코드, 문서 본문, 출제 원문.
실패(호출·형식·재촉 초과)는 호출한 쪽(prepare)이 규칙판으로 남은 준비를 이어서 한다. 401·403 은 멈춘다."""
from __future__ import annotations

import json
import time

import psycopg

from app.llm import router
from app.s1.tools import Rejected, S1Tools
from app.settings import settings

SYSTEM = """당신은 정돌테크 코딩 테스트 3번 문제 준비를 이끄는 에이전트입니다. 도구를 한 번에 하나씩 부르세요.
권장 흐름: review_code(1), review_code(2), make_hyde, search_units, (결과의 critic_required 가 true 이면 run_critic), write_problem, verify_problem, (실패하면 fix_problem 후 verify_problem), 끝내지 못하면 use_fallback.
- 검증을 통과한 문제만 쓰입니다. 순서가 틀리거나 상한을 넘는 호출은 도구가 거절하고 이유를 알려 줍니다. 거절 이유를 읽고 다음 도구를 고르세요.
- 등급과 점수는 코드가 정합니다. 당신은 검색에 덧붙일 말, 출제 유형(고를 수 있는 목록 안에서), 수정·대체 시점만 고릅니다.
- 시간은 600초입니다. 시간이 없으면 use_fallback 을 부르세요."""

TOOLS = {
    "review_code": ("1·2번 코드를 리뷰한다(LLM 1회). 약점 태그·사용 알고리즘·품질 수준을 돌려준다.", {"slot": {"type": "integer", "enum": [1, 2]}}, ["slot"]),
    "make_hyde": ("리뷰 요약으로 가상 설명서를 만든다(검색 전에 반드시, LLM 1회).", {}, []),
    "search_units": ("단위 코드 설명서와 JD 항목을 검색한다(최대 2번). 검색 결과의 문서 ID·유형·critic 필요 여부를 돌려준다.", {"extra": {"type": "string", "description": "검색 질의에 덧붙일 말(선택)"}}, []),
    "run_critic": ("critic 을 1회 실행한다. 검색 결과의 critic_required 가 true 일 때만 가능하다.", {}, []),
    "write_problem": ("3번 문제를 출제한다(LLM 1회). type_key 를 생략하면 코드가 고른다. 고를 수 있는 유형 밖이면 거절된다.", {"type_key": {"type": "string"}}, []),
    "verify_problem": ("출제한 문제를 케이스 100개로 검증한다. 통과하면 문제가 확정된다.", {}, []),
    "fix_problem": ("검증에 실패한 초안을 에디터가 1회 고친다(LLM 1회).", {}, []),
    "use_fallback": ("같은 등급의 미리 검증한 대체 문제를 쓰고 끝낸다.", {"reason": {"type": "string"}}, []),
}


def tool_defs() -> list[dict]:
    return [{"name": n, "description": d, "input_schema": {"type": "object", "properties": props, "required": req}} for n, (d, props, req) in TOOLS.items()]


def exec_tool(tools: S1Tools, name: str, args: dict) -> dict:
    """도구 한 번 실행. 거절은 결과로 돌려준다(에이전트가 읽는다). 알 수 없는 도구도 거절한다."""
    if name not in TOOLS:
        return {"rejected": "UNKNOWN_TOOL"}
    try:
        return getattr(tools, name)(**{k: v for k, v in (args or {}).items() if k in TOOLS[name][1]})
    except Rejected as r:
        return {"rejected": r.code, "message": r.msg}
    except TypeError:
        return {"rejected": "BAD_ARGS"}


def run_agent(tools: S1Tools, conn: psycopg.Connection) -> dict:
    """에이전트 루프. 돌려주는 값: {turns, rejects, ended}. ended = 'done' | 'cap' | 'no_tool' | 'timeout'."""
    cap = settings()["coding"]["agent_calls_max"]
    messages = [{"role": "user", "content": f"등급 {tools.decision['grade']}. 3번 문제 준비를 시작하세요."}]
    rejects = 0
    for turn in range(cap):
        if tools.done:
            return {"turns": turn, "rejects": rejects, "ended": "done"}
        if tools.left() <= 0:
            return {"turns": turn, "rejects": rejects, "ended": "timeout"}
        resp = router.call_agent(conn, 0, None, SYSTEM, messages, tool_defs(), coding_app=tools.aid)
        calls = [b for b in resp["content"] if b.get("type") == "tool_use"]
        if not calls:
            return {"turns": turn + 1, "rejects": rejects, "ended": "no_tool"}
        call = calls[0]                                                               # 병렬 호출은 끈다: 첫 도구만 받는다
        messages.append({"role": "assistant", "content": [b for b in resp["content"] if b is call or b.get("type") == "text"]})
        out = exec_tool(tools, call["name"], call.get("input") or {})
        if "rejected" in out:
            rejects += 1
            tools.trace["steps"].append({"step": "rejected", "tool": call["name"], "code": out["rejected"], "at": round(time.time() - tools.t0, 1)})
        messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": call["id"], "content": json.dumps(out, ensure_ascii=False, default=str)[:3000]}]})
    return {"turns": cap, "rejects": rejects, "ended": "done" if tools.done else "cap"}

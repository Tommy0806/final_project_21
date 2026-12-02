"""LLM 라우터(LG-04, LG-05): 모든 LLM 호출이 여기를 지난다.
- 입력에 든 문서의 최소 tier(min_tier)가 1·2면 사내 모델(Ollama)로만 보낸다. 외부로 보내려 하면 실행 전에 멈춘다(R4, assert).
- 외부로 나가기 직전에 금지 낱말·개인정보를 다시 검사한다(NF-02, IV-A05). 걸리면 LeakError.
- 호출마다 interview_llm_call 에 목적·제공사·모델·최소 tier·경로·토큰·시간을 남긴다(DB-81).
- LLM_FAKE=1 을 명시했을 때만 가짜 LLM(fake.py)이 답한다(LG-63, 시험용). 키가 없으면 가짜로 넘어가지 않고 인증 오류로 멈춘다."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

import psycopg

from app.llm import fake, trace
from app.llm.mask import find_forbidden
from app.settings import settings


class LeakError(RuntimeError):
    """기밀·금지어·개인정보가 외부로 나가려 했다."""


class AuthError(RuntimeError):
    """401·403: 재시도 없이 멈춘다(LG-51, IV-A08)."""


class RateLimited(RuntimeError):
    """429 호출 한도. 1차 일괄 평가는 이 건을 재시도 큐(지수 백오프)로 보낸다(NF-35). 다른 단계는 일반 실패와 같게 다룬다."""


class ContextOverflow(RuntimeError):
    """사내 모델 입력이 num_ctx 를 넘었다(앞부분이 잘린 채 답했을 수 있어 쓰지 않는다). fail_reason 에 이름이 남는다."""


def _use_fake() -> bool:
    """가짜 LLM 은 LLM_FAKE=1 을 명시했을 때만 쓴다. 키가 없다고 조용히 가짜로 넘어가지 않는다."""
    return os.environ.get("LLM_FAKE") == "1"


def parse_json(text: str) -> dict:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    m = re.search(r"\{.*\}", t, flags=re.S)
    # strict=False: 글 값 안에 줄바꿈·탭을 그대로 넣은 응답도 읽는다(11-20 표·코드가 많은 논문 번역이 'Invalid control character' 로 3회 실패해 문서 편입이 보류됨)
    return json.loads(m.group(0) if m else t, strict=False)


def _external(prompt: str, max_tokens: int) -> tuple[str, int, int, str]:
    import anthropic

    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise AuthError("ANTHROPIC_API_KEY 가 없다 (interview/.env 또는 환경변수)")
    model = settings()["llm"]["external"]["model"]
    client = anthropic.Anthropic()
    msgs = [{"role": "user", "content": prompt}]
    def send(tokens: int, **extra):
        if tokens > 8000:
            # 한도가 큰 응답은 스트리밍으로 받는다(SDK 가 비스트리밍 대용량 요청을 거절한다)
            with client.messages.stream(model=model, max_tokens=tokens, messages=msgs, **extra) as st:
                return st.get_final_message()
        return client.messages.create(model=model, max_tokens=tokens, messages=msgs, **extra)

    try:
        try:
            # 질문·평가 JSON 생성에는 긴 사고가 필요 없다. 끄면 토큰이 답에 쓰인다.
            r = send(max_tokens, thinking={"type": "disabled"})
        except anthropic.BadRequestError:
            # 이 모델이 thinking 설정을 받지 않으면, 사고에 쓰일 몫을 더해 다시 요청한다.
            r = send(max_tokens * 4)
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
        raise AuthError(str(e)) from e
    except anthropic.RateLimitError as e:
        raise RateLimited(str(e)[:200]) from e
    # 응답에 thinking 블록이 앞에 올 수 있다. 텍스트 블록만 이어 붙인다.
    text = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
    if not text.strip():
        raise ValueError(f"텍스트 블록이 없는 응답(stop_reason={r.stop_reason}, max_tokens={max_tokens})")
    return text, r.usage.input_tokens, r.usage.output_tokens, model


def _internal(prompt: str, max_tokens: int) -> tuple[str, int, int, str]:
    import ollama

    cfg = settings()["llm"]["internal"]
    model = cfg["model"]
    num_ctx = int(cfg["num_ctx"])
    r = ollama.chat(model=model, messages=[{"role": "user", "content": prompt}], format="json", think=False,
                    options={"num_predict": max_tokens, "temperature": 0.3, "num_ctx": num_ctx})
    in_tok = r.get("prompt_eval_count") or 0
    if in_tok + max_tokens > num_ctx:                                                    # 입력이 앞에서 잘렸을 수 있다: 조용히 쓰지 않고 실패로 기록한다
        raise ContextOverflow(f"입력 {in_tok} + 출력 {max_tokens} 토큰 > num_ctx {num_ctx}")
    return r["message"]["content"], in_tok, r.get("eval_count") or 0, model


def call(conn: psycopg.Connection, session_id: int, item: int | None, purpose: str, prompt: str, min_tier: int, *,
         forbid: list[str] | None = None, pii: list[str] | None = None, max_tokens: int = 900,
         meta: dict | None = None, final_app: int | None = None, screen_app: int | None = None, doc_run: int | None = None, coding_app: int | None = None, no_log: bool = False, node: str = "", attempt: int = 1) -> dict:
    """JSON 을 돌려준다. 실패하면 예외(호출한 도구가 대체 경로를 정한다).
    final_app 을 주면 S3 호출이다: 기록은 interview_llm_call 이 아니라 final_report_llm_call(지원 건 번호 기준)에 남는다.
    screen_app 을 주면 1차(S0)·handoff 호출이다: 기록은 screening_llm_call 에 남는다.
    coding_app 을 주면 코딩 3번 준비(S1) 호출이다: 기록은 coding_llm_call 에 남는다."""
    internal = min_tier in (1, 2)
    route = "internal" if internal else "external"
    if route == "external":
        assert min_tier not in (1, 2), "tier 1·2 가 든 호출은 외부로 보낼 수 없다 (R4)"
        bad = find_forbidden(prompt, forbid or [])
        if bad:   # NF-25·LG-62: 걸린 낱말 원문은 오류 문구에 넣지 않는다(문구가 doc_runs.hold_reason·로그로 간다). 개수와 목적만
            raise LeakError(f"금지 낱말이 든 외부 호출: {len(bad)}건 (목적 {purpose})")
        leaked = [t for t in (pii or []) if t and t in prompt]
        if leaked:
            raise LeakError(f"개인정보가 든 외부 호출: {len(leaked)}건 (목적 {purpose})")
    t0 = time.time()
    fail = None
    in_tok = out_tok = 0
    provider, model = "fake", "fake"
    ids = {"session_id": session_id, "q_index": item, "doc_run": doc_run, "application_id": screen_app or coding_app or final_app, "node": node or None}
    try:
        with trace.llm_run(purpose, {"prompt": prompt}, min_tier=min_tier, tags=[f"purpose:{purpose}", f"route:{route}"],
                           metadata={**ids, "purpose": purpose, "route": route, "attempt": attempt}) as tr:
            if _use_fake():
                out = fake.respond(purpose, prompt, meta or {})
            else:
                fn = _internal if internal else _external
                out, in_tok, out_tok, model = fn(prompt, max_tokens)
                provider = "ollama" if internal else "anthropic"
            tr.end(out, provider=provider, model=model, input_tokens=in_tok, output_tokens=out_tok)   # 추적(LG-61): 꺼진 판의 tier 1·2 는 본문을 남기지 않는다
        return parse_json(out)
    except Exception as e:  # noqa: BLE001 — 기록하고 다시 던진다
        fail = type(e).__name__
        raise
    finally:
        h = hashlib.sha256(prompt.encode()).hexdigest()[:16]
        if no_log:
            pass                                                                        # AI 문제 작성기(지원 건 없음): 호출한 쪽이 파일에 기록한다
        elif doc_run is not None:
            conn.execute("INSERT INTO doc_tool_calls(run_id,step,tool,args,result,ok,error,llm_calls) VALUES(%s,0,%s,%s,%s,%s,%s,1)",
                         (doc_run, f"llm:{purpose}", json.dumps({"hash": h, "min_tier": min_tier}), json.dumps({"provider": provider, "model": model, "in": in_tok, "out": out_tok, "ms": int((time.time() - t0) * 1000)}),
                          fail is None, fail))
        elif screen_app is not None:
            conn.execute(
                """INSERT INTO screening_llm_call(application_id,node,attempt,provider,model,min_tier,input_hash,input_tokens,output_tokens,latency_ms,fail_reason)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (screen_app, node or purpose, attempt, provider, model, min_tier, h, in_tok, out_tok, int((time.time() - t0) * 1000), fail))
        elif coding_app is not None:
            conn.execute(
                """INSERT INTO coding_llm_call(application_id,node,attempt,provider,model,min_tier,input_hash,input_tokens,output_tokens,latency_ms,fail_reason)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (coding_app, node or purpose, attempt, provider, model, min_tier, h, in_tok, out_tok, int((time.time() - t0) * 1000), fail))
        elif final_app is not None:
            conn.execute(
                """INSERT INTO final_report_llm_call(application_id,node,attempt,provider,model,min_tier,input_hash,input_tokens,output_tokens,latency_ms,fail_reason)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (final_app, node or purpose, attempt, provider, model, min_tier, h, in_tok, out_tok, int((time.time() - t0) * 1000), fail))
        else:
            conn.execute(
                """INSERT INTO interview_llm_call(session_id,item,provider,model,min_tier,route,purpose,input_hash,
                     input_tokens,output_tokens,latency_ms,fail_reason) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (session_id, item, provider, model, min_tier, route, purpose, h, in_tok, out_tok, int((time.time() - t0) * 1000), fail))


def call_agent(conn: psycopg.Connection, session_id: int, item: int | None, system: str, messages: list[dict],
               tools: list[dict], *, max_tokens: int = 1200, doc_run: int | None = None, coding_app: int | None = None) -> dict:
    """면접관 에이전트 호출(외부 Anthropic, tool use). 에이전트는 tier 1·2 원문을 받지 않으므로 외부 경로다(IV-A04).
    호출자가 보내기 직전에 금지 낱말 재검사를 한다(IV-A05). 병렬 호출은 끈다(IV-A07).
    돌려주는 값: {"content": [블록 dict...], "stop_reason": ...}"""
    t0 = time.time()
    fail = None
    in_tok = out_tok = 0
    provider, model = ("fake", "fake") if _use_fake() else ("anthropic", settings()["llm"]["external"]["model"])   # 실패해도 기록에 제공사가 남게
    ids = {"session_id": session_id, "q_index": item, "doc_run": doc_run, "application_id": coding_app}
    tool_names = [t.get("name") for t in tools]
    try:
        # 에이전트는 tier 1·2 원문을 받지 않는다(IV-A04): min_tier 3 으로 추적한다
        with trace.llm_run("agent", {"system": system, "messages": messages, "tools": tool_names}, min_tier=3,
                           tags=["purpose:agent", "route:external"], metadata={**ids, "purpose": "agent", "route": "external"}) as tr:
            res = _agent_once(system, messages, tools, max_tokens, doc_run, coding_app)
            provider, model, in_tok, out_tok = res.pop("_usage")
            tr.end(res, provider=provider, model=model, input_tokens=in_tok, output_tokens=out_tok)
        return res
    except (Exception,) as e:  # noqa: BLE001
        fail = type(e).__name__
        if e.__class__.__name__ in ("AuthenticationError", "PermissionDeniedError"):
            raise AuthError(str(e)) from e
        raise
    finally:
        _log_agent(conn, session_id, item, messages, doc_run, coding_app, provider, model, in_tok, out_tok, t0, fail)


def _agent_once(system: str, messages: list[dict], tools: list[dict], max_tokens: int, doc_run, coding_app) -> dict:
    """에이전트 호출 한 번. 돌려주는 dict 의 _usage 는 (제공사, 모델, 입력 토큰, 출력 토큰)."""
    if _use_fake():
        if doc_run is not None:
            return {"content": fake.d_agent(messages), "stop_reason": "tool_use", "_usage": ("fake", "fake", 0, 0)}
        if coding_app is not None:
            return {"content": fake.s1_agent(messages), "stop_reason": "tool_use", "_usage": ("fake", "fake", 0, 0)}
        return {"content": fake.agent(messages), "stop_reason": "tool_use", "_usage": ("fake", "fake", 0, 0)}
    import anthropic

    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise AuthError("ANTHROPIC_API_KEY 가 없다 (interview/.env 또는 환경변수)")
    model = settings()["llm"]["external"]["model"]
    client = anthropic.Anthropic()
    kw = dict(model=model, max_tokens=max_tokens, system=system, messages=messages, tools=tools,
              tool_choice={"type": "auto", "disable_parallel_tool_use": True})
    try:
        r = client.messages.create(**kw, thinking={"type": "disabled"})
    except anthropic.BadRequestError:
        kw["max_tokens"] = max_tokens * 4
        r = client.messages.create(**kw)
    blocks = []
    for b in r.content:
        if b.type == "text":
            blocks.append({"type": "text", "text": b.text})
        elif b.type == "tool_use":
            blocks.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
    return {"content": blocks, "stop_reason": r.stop_reason, "_usage": ("anthropic", model, r.usage.input_tokens, r.usage.output_tokens)}


def _log_agent(conn, session_id, item, messages, doc_run, coding_app, provider, model, in_tok, out_tok, t0, fail) -> None:
    """에이전트 호출 기록(DB-81). 실패해도 남긴다."""
    if doc_run is not None:
        conn.execute("INSERT INTO doc_tool_calls(run_id,step,tool,args,result,ok,error,llm_calls) VALUES(%s,0,'llm:supervisor',%s,%s,%s,%s,1)",
                     (doc_run, json.dumps({"min_tier": 3}), json.dumps({"provider": provider, "model": model, "in": in_tok, "out": out_tok, "ms": int((time.time() - t0) * 1000)}), fail is None, fail))
    elif coding_app is not None:
        conn.execute("""INSERT INTO coding_llm_call(application_id,node,attempt,provider,model,min_tier,input_hash,input_tokens,output_tokens,latency_ms,fail_reason)
                        VALUES(%s,'agent',1,%s,%s,3,%s,%s,%s,%s,%s)""",
                     (coding_app, provider, model, hashlib.sha256(json.dumps(messages, ensure_ascii=False, default=str).encode()).hexdigest()[:16], in_tok, out_tok, int((time.time() - t0) * 1000), fail))
    else:
        conn.execute(
            """INSERT INTO interview_llm_call(session_id,item,provider,model,min_tier,route,purpose,input_hash,
                 input_tokens,output_tokens,latency_ms,fail_reason) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (session_id, item, provider, model, 3, "external", "agent",
             hashlib.sha256(json.dumps(messages, ensure_ascii=False, default=str).encode()).hexdigest()[:16],
             in_tok, out_tok, int((time.time() - t0) * 1000), fail))

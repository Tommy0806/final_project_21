"""실제 LLM 시험: REAL_LLM=1 일 때만 돈다. 외부 = Anthropic, 꼬리(tier 1·2) = 사내 Ollama, CE = bge-reranker-v2-m3.
점수는 모델이 정하므로 값이 아니라 구조·규칙 준수를 확인한다."""
import os

import pytest

from app.s2 import context, rule_runner
from app.s2.toolbox import Toolbox

pytestmark = pytest.mark.skipif(os.environ.get("REAL_LLM") != "1", reason="REAL_LLM=1 일 때만")

SIM = """당신은 실무 경험이 풍부한 백엔드 개발 지원자입니다. 아래 면접 질문에 면접 자리에서 말로 답하듯 한국어 5~7문장으로 구체적으로 답하세요.
원인 가설, 확인 방법(지표·로그), 선택지와 트레이드오프, 결정 이유를 포함하세요. 모르는 것은 모른다고 하되 추론 과정을 말하세요.
<data name="question">
{{q}}
</data>
JSON만 출력하세요. {"answer": "<답변>"}"""


def make_answer_fn(conn, run):
    """지원자 역할 모델이 질문에 맞는 답을 쓴다. 공개 문서 기반 질문(1·2번·본·재질문)은 Anthropic, 꼬리(tier 1·2 에서 나온 질문)는
    로컬 Ollama(min_tier=2 → 사내 경로)가 쓴다. 기밀에서 나온 질문이 외부로 나가지 않는다."""
    from app.llm import router

    def fn(view):
        q = (view["situation"] + " " if view.get("situation") else "") + view["question"]
        try:
            tier = 2 if view["kind"] in ("tail1", "tail2") else 3
            out = router.call(conn, run.session_id, view["item"], "sim_answer", SIM.replace("{{q}}", q), tier, max_tokens=700)
            return {"status": "ok", "text": str(out.get("answer", "")), "source": "text"}
        except Exception:  # noqa: BLE001
            return {"status": "no_stt", "text": ""}
    return fn


def test_real_llm_full_rule_interview(seeded):
    ctx = context.build_ctx(seeded, seeded.aid)
    run = context.start_session(seeded, seeded.aid, ctx, agent=False)
    tb = Toolbox(seeded, run, ctx, make_answer_fn(seeded, run))   # CE 는 실제 모델
    tb.run_nontech(1)
    tb.run_nontech(2)
    rule_runner.run_rule(tb)
    res = rule_runner.finish(seeded, run, ctx, context.GRAPH_VERSION_RULE)
    calls = seeded.execute("SELECT provider, route, count(*), sum(CASE WHEN fail_reason IS NULL THEN 0 ELSE 1 END) FROM interview_llm_call "
                           "WHERE session_id=%s GROUP BY 1,2", (run.session_id,)).fetchall()
    print("\nLLM calls:", calls)
    for t in run.turns:
        print(t.item, t.kind, t.topic, t.band, t.depth, t.score, None if t.ce is None else round(t.ce, 3), "fb" if t.fallback else "",
              "dup" + str(t.checks.get("dedup", {}).get("resolved")) if t.checks.get("dedup", {}).get("attempts") else "", "|",
              (t.situation or "")[:40], "|", t.question)
    print("tech_score", res["tech_score"], "provisional", res["provisional"])
    assert len(run.counted()) == 10
    assert not any(p == "fake" for p, *_ in calls)                                    # 가짜가 섞이지 않았다
    assert seeded.execute("SELECT count(*) FROM v_interview_confidential_external").fetchone()[0] == 0
    assert all(len(t.question) <= 110 for t in run.turns)
    assert not any(t.fallback for t in run.turns if t.track == "tech"), "대체 질문이 섞였다"
    assert all(t.ce is not None for t in run.turns if t.track == "tech" and not t.meta.get("no_answer"))   # CE 모델이 실제로 돌았다


def test_real_agent_graph_full_interview(seeded):
    """실제 에이전트(Anthropic tool use) + LangGraph + PostgresSaver 로 10문항. CE·NLI·꼬리 생성은 서버 안 모델."""
    from app.graph.runner import S2Runner
    runner = S2Runner(os.environ["DATABASE_URL"])   # CE 는 실제 모델
    try:
        def answer(view):
            sid = seeded.execute("SELECT session_id FROM interview_session WHERE application_id=%s", (seeded.aid,)).fetchone()[0]
            run = type("R", (), {"session_id": sid})()
            return make_answer_fn(seeded, run)(view)

        out = runner.start(seeded.aid)
        n = 0
        while out["status"] == "interrupted":
            i = out["interrupt"]
            if i["type"] == "device_check":
                v = {"phase": "S2", "ok": True}
            elif i["type"] == "ask":
                r = answer(i)
                v = {"phase": "S2", "item": i["item"], "status": r["status"], "text": r["text"], "source": "text"}
                n += 1
            else:
                raise AssertionError(i)
            out = runner.resume(seeded.aid, v)
        st = out["state"]
        rows = seeded.execute("""SELECT item,kind,topic,band,depth,(meta->>'score')::float,(meta->>'ce')::float,fallback,
                                        coalesce(meta->'situation' #>> '{}',''), question FROM interview_turn ORDER BY item""").fetchall()
        calls = seeded.execute("SELECT provider, route, purpose, count(*), round(avg(latency_ms)) FROM interview_llm_call GROUP BY 1,2,3 ORDER BY 1,3").fetchall()
        print("\nGRAPH:", st["graph_version"], "flags:", st.get("flags"), "result:", st.get("result"), "rejected:", st["s2"]["rejected"])
        for r in rows:
            print(r[0], r[1], r[2], r[3], r[4], r[5], None if r[6] is None else round(r[6], 3), "fb" if r[7] else "", "|", r[9])
        print("CALLS:", calls)
        assert out["status"] == "done" and st["phase"] == "S3"
        assert len([r for r in rows if r[1] != "supp"]) == 10
        assert not any(c[0] == "fake" for c in calls)
        assert any(c[0] == "anthropic" and c[2] == "agent" for c in calls)              # 실제 에이전트가 돌았다
        assert seeded.execute("SELECT count(*) FROM v_interview_confidential_external").fetchone()[0] == 0
    finally:
        runner.close()

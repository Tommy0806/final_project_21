"""규칙판 S2 통합 시험(가짜 LLM). 요구사항 ID 를 시험 이름에 적는다."""
import re

import pytest

from app.s2 import context, rule_runner
from app.s2.toolbox import Toolbox


def scripted(score_by_item=None, default=85, status=None):
    """답변 안의 [[S:nn]] 으로 가짜 평가 점수를 조종한다. status: {item: 'silent'...}"""
    score_by_item = score_by_item or {}
    status = status or {}

    def fn(view):
        n = view["item"]
        st = status.get(n, "ok")
        if st in ("silent", "no_stt"):
            return {"status": st, "text": ""}
        s = score_by_item.get(n, default)
        return {"status": st, "text": f"답변 {n}번: 대기열과 재시도 정책을 기준으로 원인을 좁히고 지표로 확인합니다. 홍길동 hong@example.com [[S:{s}]]"}
    return fn


def make(conn, answer_fn, ce=lambda q, a: 0.9):
    ctx = context.build_ctx(conn, conn.aid)
    run = context.start_session(conn, conn.aid, ctx, agent=False)
    tb = Toolbox(conn, run, ctx, answer_fn, ce_fn=ce)
    return tb, ctx, run


def full(conn, answer_fn, **kw):
    tb, ctx, run = make(conn, answer_fn, **kw)
    tb.run_nontech(1)
    tb.run_nontech(2)
    rule_runner.run_rule(tb)
    return tb, ctx, run, rule_runner.finish(conn, run, ctx, context.GRAPH_VERSION_RULE)


def test_FR70_ten_items_exactly_and_rows_saved(seeded):
    tb, ctx, run, res = full(seeded, scripted())
    assert len(run.counted()) == 10
    n = seeded.execute("SELECT count(*) FROM interview_turn WHERE session_id=%s AND supp_of IS NULL", (run.session_id,)).fetchone()[0]
    assert n == 10                                   # FR-30: 문항마다 DB 기록, 누락 0
    assert max(t.depth for t in run.turns) <= 2      # FR-74: 깊이 3 이상 0건


def test_FR71_nontech_questions_come_from_llm_not_fallback(seeded):
    tb, ctx, run, _ = full(seeded, scripted())
    assert [t.fallback for t in run.turns if t.track == "nontech"] == [False, False]
    assert run.turns[0].meta["q1_source"] == "handoff"        # FR-71: 사용한 항목을 문항 기록에 남긴다


def test_FR75_nontech_score_null_and_opinion_only(seeded):
    tb, ctx, run, _ = full(seeded, scripted())
    rows = seeded.execute("SELECT kind,track,meta->>'opinion' FROM interview_turn WHERE session_id=%s AND track='nontech' ORDER BY item",
                          (run.session_id,)).fetchall()
    assert [r[0] for r in rows] == ["q1", "q2"]
    assert seeded.execute("SELECT count(*) FROM interview_eval WHERE session_id=%s AND item<=2", (run.session_id,)).fetchone()[0] == 0


def test_IV20_high_scores_go_deeper_with_tier_ordering(seeded):
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    kinds = [t.kind for t in run.turns if t.track == "tech"]
    assert "tail1" in kinds and "tail2" in kinds
    for t in run.turns:
        if t.kind == "tail1":
            assert t.min_tier == 2
        if t.kind == "tail2":
            assert t.min_tier == 1
    i1, i2 = kinds.index("tail1"), kinds.index("tail2")
    assert kinds[i1 - 1] in ("main", "retry") and i2 == i1 + 1  # 본 → 꼬리1 → 꼬리2


def test_IV20_low_scores_retry_once_per_topic_then_move_on(seeded):
    tb, ctx, run, _ = full(seeded, scripted(default=30))
    per_topic = {}
    for t in run.turns:
        if t.kind == "retry":
            per_topic[t.topic] = per_topic.get(t.topic, 0) + 1
    assert all(v == 1 for v in per_topic.values()) and per_topic   # 주제당 재질문 2회 이상 0건
    assert len(run.counted()) == 10
    assert not any(t.kind.startswith("tail") for t in run.turns)   # 70 미만이면 꼬리 0건


def test_IV_A03_tail_never_when_ce_low(seeded):
    tb, ctx, run, _ = full(seeded, scripted(default=85), ce=lambda q, a: 0.1)
    assert not any(t.kind.startswith("tail") for t in run.turns)   # 기준 미달 꼬리 0건
    assert any(t.kind == "retry" for t in run.turns)


def test_R4_no_confidential_external_calls_and_tail_internal_route(seeded):
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    assert seeded.execute("SELECT count(*) FROM v_interview_confidential_external").fetchone()[0] == 0   # IV-91
    tail_routes = seeded.execute(
        "SELECT DISTINCT route FROM interview_llm_call WHERE session_id=%s AND purpose IN('q_tail','q_rewrite')", (run.session_id,)).fetchall()
    assert tail_routes == [("internal",)]


def test_R5_no_pii_in_llm_prompts(seeded, monkeypatch):
    from app.llm import router
    seen = []
    orig = router.fake.respond
    monkeypatch.setattr(router.fake, "respond", lambda p, prompt, m: (seen.append(prompt), orig(p, prompt, m))[1])
    full(seeded, scripted())
    assert seen and not any("hong@example.com" in s or "홍길동" in s or "010-1234-5678" in s for s in seen)


def test_FR76_silent_nontech_goes_on_zero_score_for_tech(seeded):
    tb, ctx, run, res = full(seeded, scripted(status={1: "silent", 5: "no_stt"}))
    assert len(run.counted()) == 10
    t5 = next(t for t in run.turns if t.item == 5)
    assert t5.score == 0.0 and not any(t.kind.startswith("tail") and t.item == 6 for t in run.turns)  # 무응답 뒤 깊이 불가


def test_IV56_eval_failure_leads_to_supplement_not_counted_then_unevaluated(seeded):
    ctx = context.build_ctx(seeded, seeded.aid)
    run = context.start_session(seeded, seeded.aid, ctx, agent=False)
    tb = Toolbox(seeded, run, ctx, scripted(), ce_fn=lambda q, a: 0.9)
    tb.run_nontech(1); tb.run_nontech(2)
    tb.prepare_topics()
    sc = tb.search_evidence("", "main", run.topic_order[0])
    q = tb.write_question("main", topic=run.topic_order[0], doc_ids=[sc["candidates"][0]["doc_id"]])
    run.by_qid(q["question_id"]).meta["force_eval_fail"] = True      # 가짜 LLM 이 두 번 다 JSON 이 아닌 글을 낸다
    tb.ask_candidate(q["question_id"])
    r1 = tb.score_answer(q["question_id"])
    assert r1["need_supp"] is True
    before = len(run.counted())
    sq = tb.write_question("supp")
    assert sq["ok"] and len(run.counted()) == before             # 보충 질문은 10문항에 세지 않는다
    tb.ask_candidate(sq["question_id"])
    r2 = tb.score_answer(sq["question_id"])                      # 또 실패 → 미평가
    assert r2.get("unevaluated") is True
    res = rule_runner.finish(seeded, run, ctx, "x") if False else None
    orig = run.by_qid(q["question_id"])
    assert orig.score == 0.0 and orig.meta["unevaluated"]


def test_IV_A02_tool_rejections(seeded):
    ctx = context.build_ctx(seeded, seeded.aid)
    run = context.start_session(seeded, seeded.aid, ctx, agent=False)
    tb = Toolbox(seeded, run, ctx, scripted(default=50), ce_fn=lambda q, a: 0.9)
    tb.run_nontech(1); tb.run_nontech(2)
    tb.prepare_topics()
    assert tb.write_question("bogus")["rejected"] == "bad_kind"
    assert tb.write_question("main", topic="ZZZ")["rejected"] == "topic_not_candidate"
    assert tb.write_question("main", topic=run.topic_order[0], difficulty="최상")["rejected"] == "bad_difficulty"
    assert tb.write_question("tail1")["rejected"] == "no_topic_to_continue"
    assert tb.end_interview("early")["rejected"] == "items_remaining"
    tp = run.topic_order[0]
    sc = tb.search_evidence("", "main", tp)
    q = tb.write_question("main", topic=tp, doc_ids=[sc["candidates"][0]["doc_id"]])
    assert tb.write_question("main", topic=run.topic_order[1])["rejected"] == "unanswered_question"   # 답 안 받은 질문 있음
    assert tb.score_answer(q["question_id"])["rejected"] == "not_scorable"                            # 아직 묻지 않음
    tb.ask_candidate(q["question_id"])
    assert tb.ask_candidate(q["question_id"])["rejected"] == "not_askable"                            # 이미 물음
    tb.score_answer(q["question_id"])                                                                 # 50점 → 다른 주제
    assert tb.write_question("tail1")["rejected"] in ("tail_criteria_not_met", "tail_kind_mismatch")  # 기준 미달 꼬리 거절
    assert tb.write_question("main", topic=tp)["rejected"] in ("topic_used", "topic_closed")          # 이미 쓴 주제
    assert run.rejected >= 8                                                                          # 거절은 센다


def test_IV_A04_agent_visible_results_have_no_tier12_text(seeded):
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    secret = [r[0][:40] for r in seeded.execute("""SELECT c.chunk_text FROM doc_chunks c JOIN company_docs d USING(doc_id)
                WHERE d.tier IN (1,2) LIMIT 200""").fetchall()]
    for t in run.turns:
        view = tb._qview(t)
        blob = str(view)
        assert not any(s in blob for s in secret)


def test_IV50_result_row_and_no_bonus(seeded):
    tb, ctx, run, res = full(seeded, scripted(default=70))
    row = seeded.execute("SELECT tech_score, provisional, graph_version FROM interview_result WHERE session_id=%s", (run.session_id,)).fetchone()
    assert float(row[0]) == pytest.approx(res["tech_score"], abs=0.01) and row[1] is False and row[2] == "s2-rule-1"


def test_IV12_all_questions_within_limits(seeded):
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    for t in run.turns:
        assert len(t.question) <= 110
        if t.situation:
            assert len(t.situation) <= 200
        assert not re.search(r"\b[A-Z]{2,5}-[A-Z0-9]{1,6}-\d", t.question)    # 문서 ID 없음


def _pairwise_max_overlap(run):
    qs = [t.question for t in run.turns if t.track == "tech" and t.kind != "supp"]
    g = lambda x: {x[i:i + 3] for i in range(max(len(x) - 2, 0))}  # noqa: E731
    best = 0.0
    for i in range(len(qs)):
        for j in range(i + 1, len(qs)):
            A, B = g(re.sub(r"\s+", "", qs[i])), g(re.sub(r"\s+", "", qs[j]))
            best = max(best, len(A & B) / min(len(A), len(B)))
    return best


def test_topic_rounds_fill_ten_items_when_scores_stay_mid_and_no_duplicate_questions(seeded):
    """계정주 11-16: 주제가 바닥나도 질문이 겹치지만 않으면 같은 주제를 다시 쓴다. 40~69점만 나와도 10문항이 채워진다."""
    tb, ctx, run, res = full(seeded, scripted(default=55))
    assert len(run.counted()) == 10 and run.tech_count() == 8
    assert run.round_no >= 1                                   # 주제 한 바퀴를 넘겼다
    assert _pairwise_max_overlap(run) < 0.5                    # 같은 질문이 나가지 않았다
    docs = [d for t in run.turns for d in t.doc_ids if t.kind == "main"]
    assert len(docs) == len(set(docs))                         # 같은 사건(문서)은 다시 쓰지 않았다


def test_dedupe_regenerates_then_rewrites(seeded):
    ctx = context.build_ctx(seeded, seeded.aid)
    run = context.start_session(seeded, seeded.aid, ctx, agent=False)
    tb = Toolbox(seeded, run, ctx, scripted())
    tb.prepare_topics()
    from app.s2.toolbox import Turn
    run.turns.append(Turn(item=3, kind="main", track="tech", qid="x", question="처리 지연이 커질 때 가장 먼저 확인할 지표와 그 이유를 말씀해 주세요."))
    run.next_item = 4
    same = "처리 지연이 커질 때 가장 먼저 확인할 지표와 그 이유를 말씀해 주세요."
    q, info = tb._dedupe(same, 3, 4, lambda: "중복 처리를 막으려면 어떤 장치를 두고 어떤 한계가 남는지 설명해 주세요.")
    assert info["resolved"] == "regen" and q != same
    q2, info2 = tb._dedupe(same, 3, 4, lambda: same)           # 다시 만들어도 겹치면 고쳐 쓴다
    assert info2["resolved"] == "rewrite" and q2 != same and info2["attempts"] == 2
    q3, info3 = tb._dedupe("전혀 다른 주제로 데이터 파티션을 어떻게 나누실지 말씀해 주세요.", 3, 4, None)
    assert info3["attempts"] == 0                              # 겹치지 않으면 손대지 않는다


def _dedupe_box(seeded):
    ctx = context.build_ctx(seeded, seeded.aid)
    run = context.start_session(seeded, seeded.aid, ctx, agent=False)
    tb = Toolbox(seeded, run, ctx, scripted())
    from app.s2.toolbox import Turn
    same = "처리 지연이 커질 때 가장 먼저 확인할 지표와 그 이유를 말씀해 주세요."
    run.turns.append(Turn(item=3, kind="tail1", track="tech", qid="x", question=same))
    run.next_item = 4
    return tb, same


def test_IV42_FR53_R4_dedupe_rewrite_masks_forbidden_words(seeded, monkeypatch):
    """겹침 때문에 고쳐 쓴 글도 금지어 가림을 지난다(원래 질문과 같은 점검). 기밀 낱말은 '해당 시스템'으로 나간다."""
    tb, same = _dedupe_box(seeded)
    monkeypatch.setattr(tb, "_rewrite", lambda q, bad, tier, item: "오로라큐 대기열의 재시도 간격을 정할 때 어떤 기준으로 판단하시는지 설명해 주세요.")
    q, info = tb._dedupe(same, 2, 4, None, forbid=["오로라큐"], tail={"ans": "대기열 재시도", "hid": set()})
    assert "오로라큐" not in q and "해당 시스템" in q and info["resolved"] == "rewrite"
    assert info["checks"]["rewrite"]["forbid_masked"] is True
    # 본 질문 경로(꼬리 점검 없음)도 금지어를 가린다
    q2, info2 = tb._dedupe(same, 3, 4, lambda: "오로라큐 장애를 줄이려면 무엇을 먼저 측정하시겠습니까?", forbid=["오로라큐"])
    assert "오로라큐" not in q2 and info2["resolved"] == "regen"


def test_IV42_FR53_R4_dedupe_rewrite_failing_code_checks_falls_back_to_checked_question(seeded, monkeypatch):
    """고쳐 쓴 꼬리 질문이 코드 점검(출처 표현·사내 수치·예/아니오)에 걸리면 버리고, 이미 점검을 통과한 질문을 그대로 낸다."""
    tb, same = _dedupe_box(seeded)
    for bad_q, flag in (("사내 문서에서 본 대기열 지연은 어떻게 좁히시겠습니까?", "source_phrase"),
                        ("지연이 340ms 로 늘었을 때 무엇을 먼저 보시겠습니까?", "internal_number"),
                        ("재시도 간격을 늘려 보신 적이 있나요?", "yes_no")):
        monkeypatch.setattr(tb, "_rewrite", lambda q, bad, tier, item, x=bad_q: x)
        q, info = tb._dedupe(same, 2, 4, None, forbid=[], tail={"ans": "대기열 재시도", "hid": {"340ms"}})
        assert q == same and info["resolved"] is False, (flag, q)
        assert flag in info["checks"]["rewrite"]["code_flags"]


def test_NF21_R5_s2_masks_school_and_company_in_llm_prompts(seeded, monkeypatch):
    """S2 가 LLM 에 넘기는 글(경력·답변·1번 질문 재료·총평 재료)에 이력서의 학교·회사 이름이 나가지 않는다(S0 와 같은 가림 도구)."""
    import json as _json
    from app.llm import router
    from app.s2 import summary
    ex = {"educations": [{"school": "한빛가람대학교"}],
          "careers": [{"company": "누리별소프트", "duty_detail": "누리별소프트에서 주문 처리 백엔드 API를 개발하고 대기열 지연 문제를 개선했다"}],
          "projects": [{"title": "배송 경로 추천 API", "role": "경로 계산", "process_result": "한빛가람대학교 캡스톤에서 Redis 대기열로 응답 지연을 줄였다"}]}
    seeded.execute("UPDATE resumes SET extracted=%s WHERE application_id=%s", (_json.dumps(ex, ensure_ascii=False), seeded.aid))
    seeded.execute("UPDATE handoff SET check_in_list='[]'::jsonb WHERE application_id=%s", (seeded.aid,))      # 1번 질문이 이력서 원문을 쓰게
    seen = []
    orig = router.fake.respond
    monkeypatch.setattr(router.fake, "respond", lambda p, prompt, m: (seen.append(prompt), orig(p, prompt, m))[1])
    base = scripted()

    def answer(view):
        r = base(view)
        if r.get("text"):
            r["text"] = "누리별소프트에서 일할 때와 한빛가람대학교 과제에서 " + r["text"]
        return r
    tb, ctx, run, _ = full(seeded, answer)
    summary.build(seeded, run.session_id, seeded.aid)
    assert seen and any("[회사1]" in s for s in seen) and any("[학교]" in s for s in seen)                     # 가린 자리표가 실제로 나갔다
    assert not [s for s in seen if "누리별소프트" in s or "한빛가람대학교" in s]                                   # 학교·회사 이름 0건

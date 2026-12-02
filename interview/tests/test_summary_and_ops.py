"""총평(IV-59), 결정 표현 차단(R1), 지연 기록(IV-N01), 관리자 참고 칸(UI-274), leak_check."""
import json
import sys

import pytest

from app.llm import fake, router
from app.s2 import context, rule_runner, summary
from app.s2.toolbox import Toolbox
from conftest import DB
from test_s2_rule import scripted


def run_full(conn, answer_fn=None):
    ctx = context.build_ctx(conn, conn.aid)
    run = context.start_session(conn, conn.aid, ctx, agent=False)
    tb = Toolbox(conn, run, ctx, answer_fn or scripted(default=85), ce_fn=lambda q, a: 0.9)
    tb.run_nontech(1); tb.run_nontech(2)
    rule_runner.run_rule(tb)
    rule_runner.finish(conn, run, ctx, "s2-rule-1")
    return tb, run, ctx


def test_IV59_summary_gets_scores_only_for_tier12_items_and_no_pii(seeded, monkeypatch):
    tb, run, ctx = run_full(seeded)
    tail_q = [t.question for t in run.turns if t.min_tier in (1, 2)]
    assert tail_q, "꼬리 문항이 있어야 시험이 의미가 있다"
    seen = []
    orig = fake.respond
    monkeypatch.setattr(router.fake, "respond", lambda p, prompt, m: (seen.append((p, prompt)), orig(p, prompt, m))[1])
    rep = summary.build(seeded, run.session_id, seeded.aid)
    prompt = next(pr for p, pr in seen if p == "summary")
    assert rep and rep["overall"]
    assert not any(q in prompt for q in tail_q)                                  # tier 1·2 질문 글 0건
    assert "점수" in prompt and "꼬리 1" in prompt                               # 점수와 종류는 간다
    assert "홍길동" not in prompt and "hong@example.com" not in prompt            # 개인정보 0건
    assert seeded.execute("SELECT count(*) FROM v_interview_confidential_external").fetchone()[0] == 0


def test_R1_summary_with_decision_words_is_rejected(seeded, monkeypatch):
    tb, run, ctx = run_full(seeded)
    orig = fake.respond
    monkeypatch.setattr(router.fake, "respond", lambda p, prompt, m: orig(p, prompt, {**m, "decision_words": True}) if p == "summary" else orig(p, prompt, m))
    assert summary.build(seeded, run.session_id, seeded.aid) is None            # 합격·추천 표현이 끝까지 나오면 쓰지 않는다
    assert seeded.execute("SELECT report FROM interview_result WHERE session_id=%s", (run.session_id,)).fetchone()[0] is None


def test_IV_N01_question_timing_is_recorded_per_item(seeded):
    tb, run, ctx = run_full(seeded)
    rows = seeded.execute("SELECT item, kind, meta->'timing' FROM interview_turn WHERE track='tech' AND kind<>'supp' ORDER BY item").fetchall()
    assert rows and all(r[2] is not None for r in rows)                            # 누락 0건
    assert all({"search_ms", "write_ms", "llm_ms"} <= set(r[2]) for r in rows)


def test_UI274_admin_reference_panel_has_proctor_and_identity_not_in_scores(seeded):
    from app.service import admin_view
    tb, run, ctx = run_full(seeded)
    seeded.execute("INSERT INTO proctor_events(application_id,phase,session_id,kind) VALUES(%s,'interview',%s,'multi_face')", (seeded.aid, run.session_id))
    before = admin_view.interview_result(seeded, seeded.aid)
    assert before["reference"]["proctor"]["multi_face"] == 1 and before["reference"]["consents"]["affect"] is False
    seeded.execute("DELETE FROM proctor_events")
    after = admin_view.interview_result(seeded, seeded.aid)
    assert before["cards"]["tech_score"] == after["cards"]["tech_score"]            # 감독 기록은 점수에 영향이 없다(R6)


def test_leak_check_tool_reports_zero_after_a_full_interview(seeded):
    sys.path.insert(0, "tools")
    import leak_check
    tb, run, ctx = run_full(seeded)
    seeded.execute("INSERT INTO interview_llm_call(session_id,item,provider,model,min_tier,route,purpose,input_tokens) "
                   "SELECT %s, item, 'elevenlabs','m',0,'external','tts',10 FROM interview_turn WHERE session_id=%s AND item<=3", (run.session_id, run.session_id))
    r = leak_check.run(DB)
    assert r["confidential_external_view"] == 0 and r["tier12_external_calls"] == 0
    assert r["tts_forbidden"] == [] and r["tts_pii"] == [] and r["tts_situation_or_answer"] == [] and r["tts_calls"] == 3

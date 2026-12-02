"""감정 참고 수치(FR-04b, IV-70~72, R6): 동의 없으면 계산 0건, 계산식, DB 거부, 설명 글 검증, 평가와의 분리."""
import pathlib
import re

import psycopg
import pytest

from app.llm import fake, router
from app.s2 import affect

ROOT = pathlib.Path(__file__).resolve().parent.parent


def new_session(conn, aid, items=(3, 4, 5, 6), consent=True):
    sid = conn.execute("""INSERT INTO interview_session(application_id,graph_version,corpus_version,start_band,band_source,consent_api,status)
                          VALUES(%s,'x','1110c','중','x',true,'running') RETURNING session_id""", (aid,)).fetchone()[0]
    for i in items:
        conn.execute("INSERT INTO interview_turn(session_id,item,kind,track,question) VALUES(%s,%s,'main','tech','q')", (sid, i))
    if consent:
        conn.execute("INSERT INTO applicant_consents(application_id,kind,agreed) VALUES(%s,'affect',true) ON CONFLICT(application_id,kind) DO UPDATE SET agreed=true", (aid,))
    return sid


def sample(**kw):
    base = {e: 0.0 for e in affect.EMOTIONS}
    base.update(kw)
    return base


def test_IV70_no_consent_means_zero_calculation_and_db_refuses(seeded):
    sid = new_session(seeded, seeded.aid, consent=False)
    assert affect.ensure_run(seeded, sid, seeded.aid) == "no_consent"
    assert affect.record_item(seeded, sid, 3, [sample(happy=90)] * 5, 5) is False
    assert affect.run_batch(seeded, sid) == "no_consent"
    for t in ("interview_affect", "interview_affect_value", "interview_affect_pad", "interview_affect_trait", "affect_note"):
        assert seeded.execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 0                              # 계산 0건
    with pytest.raises(psycopg.errors.RaiseException, match="AFFECT_NOT_ALLOWED"):                          # DB 가 한 번 더 막는다
        seeded.execute("INSERT INTO interview_affect(session_id,item,face_frames,face_found,low_sample) VALUES(%s,3,5,5,false)", (sid,))
    d = affect.display(seeded, sid)
    assert d["label"] == "동의 없음" and "traits" not in d


def test_FR04b_pad_and_traits_are_computed_by_code_from_the_map(seeded):
    sid = new_session(seeded, seeded.aid)
    assert affect.ensure_run(seeded, sid, seeded.aid) == "pending"
    for i in (3, 4, 5, 6):
        assert affect.record_item(seeded, sid, i, [sample(happy=100)] * 5, 6) is True
    affect.compute(seeded, sid)
    p, a, d = seeded.execute("SELECT p,a,d FROM interview_affect_pad WHERE session_id=%s AND item=3", (sid,)).fetchone()
    assert (round(p, 2), round(a, 2), round(d, 2)) == (0.81, 0.51, 0.46)                                   # 기쁨 100% = 좌표표의 기쁨
    tr = dict(seeded.execute("SELECT trait,value FROM interview_affect_trait WHERE session_id=%s AND item=3", (sid,)).fetchall())
    assert set(tr) == set(affect.TRAITS)                                                                    # 지표 5개
    assert tr["confidence"] == pytest.approx(50 + 50 * (0.4 * 0.81 + 0.6 * 0.46), abs=0.1)                  # 식은 설정에서 읽는다(R8)
    assert all(0 <= v <= 100 for v in tr.values())
    assert seeded.execute("SELECT frames FROM (SELECT face_frames AS frames FROM interview_affect WHERE session_id=%s AND item=3) x", (sid,)).fetchone()[0] == 6


def test_UI274_unusual_items_use_z_threshold_and_low_sample_items_are_excluded(seeded):
    sid = new_session(seeded, seeded.aid, items=(3, 4, 5, 6, 7))
    affect.ensure_run(seeded, sid, seeded.aid)
    for i in (3, 4, 5, 6):
        affect.record_item(seeded, sid, i, [sample(neutral=100)] * 5, 5)
    affect.record_item(seeded, sid, 7, [sample(fear=100)] * 5, 5)                                           # 한 문항만 다른 표정
    affect.record_item(seeded, sid, 3, [sample(neutral=100)], 20)                                           # 표본이 모자란 문항(얼굴 1번)
    affect.compute(seeded, sid)
    d = affect.display(seeded, sid)
    assert [u["item"] for u in d["unusual"]] == [7] and d["counts"]["low_sample"] == 1
    assert d["caption"] == "표정 기반 참고 수치, 평가 미반영" and len(d["traits"]) == 5


def test_DB_affect_rules_voice_axis_and_interpretation_words_are_rejected(seeded):
    sid = new_session(seeded, seeded.aid)
    affect.ensure_run(seeded, sid, seeded.aid)
    affect.record_item(seeded, sid, 3, [sample(happy=80)] * 5, 5)
    with pytest.raises(psycopg.errors.RaiseException, match="AFFECT_VOICE_UNUSED"):                         # 목소리 감정은 받지 않는다(IV-71)
        seeded.execute("INSERT INTO interview_affect_value(session_id,item,modality,axis,value) VALUES(%s,3,'voice','happy',1)", (sid,))
    with pytest.raises(psycopg.errors.RaiseException, match="AFFECT_AXIS"):                                 # 감정 값 자리에 지표 축은 안 된다
        seeded.execute("INSERT INTO interview_affect_value(session_id,item,modality,axis,value) VALUES(%s,3,'face','confidence',1)", (sid,))
    with pytest.raises(psycopg.errors.RaiseException, match="AFFECT_AXIS"):
        seeded.execute("INSERT INTO interview_affect_trait(session_id,item,trait,value) VALUES(%s,3,'happy',50)", (sid,))
    with pytest.raises(psycopg.errors.CheckViolation):
        seeded.execute("INSERT INTO interview_affect_trait(session_id,item,trait,value) VALUES(%s,3,'tension',101)", (sid,))
    with pytest.raises(psycopg.errors.CheckViolation, match="AFFECT_WORDS"):                                # 해석 낱말은 CHECK 로 거부
        seeded.execute("INSERT INTO affect_note(session_id,item,body) VALUES(%s,NULL,'지원자는 진실을 숨기고 있다')", (sid,))


def _batch(seeded, monkeypatch, bad=None):
    sid = new_session(seeded, seeded.aid)
    affect.ensure_run(seeded, sid, seeded.aid)
    for i in (3, 4, 5, 6):
        affect.record_item(seeded, sid, i, [sample(happy=60, neutral=40)] * 5, 5)
    if bad:
        orig = fake.respond
        monkeypatch.setattr(router.fake, "respond", lambda p, prompt, m: orig(p, prompt, {**m, "affect_bad": bad}))
    return sid, affect.run_batch(seeded, sid)


def test_FR04b_agent_writes_a_note_with_tool_values_only_via_internal_model(seeded, monkeypatch):
    sid, status = _batch(seeded, monkeypatch)
    assert status == "done"
    run = seeded.execute("SELECT agent_status, agent_tool_calls, agent_llm_calls FROM interview_affect_run WHERE session_id=%s", (sid,)).fetchone()
    assert run[0] == "done" and run[1] <= 2 and run[2] <= 3                                                 # 도구 ≤ 2, LLM ≤ 3
    note = seeded.execute("SELECT body FROM affect_note WHERE session_id=%s", (sid,)).fetchone()[0]
    assert "표정으로 본 관찰 수치" in note and not affect.BANNED.search(note)
    routes = seeded.execute("SELECT DISTINCT route FROM interview_llm_call WHERE session_id=%s AND purpose='affect_note'", (sid,)).fetchall()
    assert routes == [("internal",)]                                                                        # 사내 모델만
    assert seeded.execute("SELECT count(*) FROM v_interview_confidential_external").fetchone()[0] == 0


@pytest.mark.parametrize("bad", ["words", "numbers"])
def test_FR04b_agent_failure_keeps_numbers_only_and_never_exceeds_three_llm_calls(seeded, monkeypatch, bad):
    sid, status = _batch(seeded, monkeypatch, bad=bad)
    assert status == "done"                                                                                  # 설명이 실패해도 수치는 남는다
    run = seeded.execute("SELECT agent_status, agent_llm_calls FROM interview_affect_run WHERE session_id=%s", (sid,)).fetchone()
    assert run[0] == "failed" and run[1] == 3
    assert seeded.execute("SELECT count(*) FROM affect_note WHERE session_id=%s", (sid,)).fetchone()[0] == 0   # 해석 낱말·지어낸 숫자는 저장되지 않는다
    assert len(affect.display(seeded, sid)["traits"]) == 5


def test_R6_only_the_three_affect_views_read_affect_tables_and_scores_ignore_them(seeded):
    deps = seeded.execute(
        """SELECT DISTINCT view_name FROM information_schema.view_table_usage
           WHERE table_name IN ('interview_affect','interview_affect_value','interview_affect_pad','interview_affect_trait','affect_note','interview_affect_run')""").fetchall()
    assert sorted(r[0] for r in deps) == ["v_interview_affect_detail", "v_interview_affect_trait", "v_interview_affect_trait_z"]
    for mod in ("scoring.py", "toolbox.py", "summary.py", "rule_runner.py", "checks.py"):                    # 채점·총평·점검 코드는 감정을 읽지 않는다
        assert "affect" not in (ROOT / "app" / "s2" / mod).read_text(encoding="utf-8").lower(), mod


def test_R6_tech_score_is_identical_with_and_without_affect_data(seeded):
    from test_summary_and_ops import run_full
    tb, run, ctx = run_full(seeded)
    before = float(seeded.execute("SELECT tech_score FROM interview_result WHERE session_id=%s", (run.session_id,)).fetchone()[0])
    seeded.execute("INSERT INTO applicant_consents(application_id,kind,agreed) VALUES(%s,'affect',true) ON CONFLICT(application_id,kind) DO UPDATE SET agreed=true", (seeded.aid,))
    affect.ensure_run(seeded, run.session_id, seeded.aid)
    for t in run.turns:
        if t.track == "tech":
            affect.record_item(seeded, run.session_id, t.item, [sample(fear=100)] * 5, 5)
    affect.run_batch(seeded, run.session_id)
    from app.s2 import rule_runner
    rule_runner.finish(seeded, run, ctx, "s2-rule-1")
    after = float(seeded.execute("SELECT tech_score FROM interview_result WHERE session_id=%s", (run.session_id,)).fetchone()[0])
    assert before == after


def test_IV72_hub_flush_stores_means_only_and_empties_memory(seeded):
    from app.media import face
    from app.media.peer import MediaHub
    sid = new_session(seeded, seeded.aid)
    affect.ensure_run(seeded, sid, seeded.aid)

    class R:
        @staticmethod
        def snapshot(aid):
            return {"session_id": sid}

    class O:
        rd = None
        runner = R()
        media = None

        @staticmethod
        def _db():
            return psycopg.connect("postgresql://postgres:1234@localhost:5434/interview_test", autocommit=True)
    hub = MediaHub(O())
    pr = face.Proctor(on_event=lambda *a: None, affect=True)
    pr.emotions[3] = [sample(happy=70, neutral=30)] * 4
    pr.frames[3] = 9
    hub.sessions[seeded.aid] = type("S", (), {"proctor": pr})()
    hub.flush_affect(seeded.aid, 3)
    row = seeded.execute("SELECT face_frames, face_found, low_sample FROM interview_affect WHERE session_id=%s AND item=3", (sid,)).fetchone()
    assert row == (9, 4, False)
    assert float(seeded.execute("SELECT value FROM interview_affect_value WHERE session_id=%s AND item=3 AND axis='happy'", (sid,)).fetchone()[0]) == pytest.approx(70)
    assert 3 not in pr.emotions and 3 not in pr.frames                                                       # 메모리에서 비웠다(프레임은 처음부터 저장하지 않는다)

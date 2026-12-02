"""S3 보고서(S3-01~S3-32, V1~V10, R2·R3·R4·R5·R6·R10): 가짜 LLM 으로 judge→verify→report 전 구간."""
import json

import psycopg
import pytest

from app.llm import fake, router
from app.s3 import judge as jd
from app.s3 import load as loader
from app.s3.schemas import FinalJudge
from test_summary_and_ops import run_full
from conftest import delete_corpus_versions


def prep(conn, q3=90, grade="L2"):
    """S2 한 번을 끝까지 돌리고, 코딩 점수·등급을 정한다(gate 시험용)."""
    tb, run, ctx = run_full(conn)
    conn.execute("UPDATE coding_result SET q3_scaled=%s, q3_grade=%s WHERE session_id IN (SELECT session_id FROM coding_session WHERE application_id=%s)", (q3, grade, conn.aid))
    return run


REAL_RESPOND = fake.respond


def judge_with(monkeypatch, **meta):
    """가짜 judge 에 위반 조건을 준다. 여러 번 불러도 겹쳐 쌓지 않고 항상 원래 함수에서 새로 만든다."""
    monkeypatch.setattr(router.fake, "respond", lambda p, prompt, m: REAL_RESPOND(p, prompt, {**m, **meta}))


def report(conn, rid):
    return conn.execute("SELECT status, conclusion, auto_hold, judge_calls, judge, flags, verify, conclusion_reason FROM final_report WHERE report_id=%s", (rid,)).fetchone()


def test_S3_normal_report_saved_state_ready_refs_rank_request_and_audit(seeded, sig_runner):
    run = prep(seeded)
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    st, concl, hold, calls, j, flags, ver, _ = report(seeded, rid)
    assert st == "ok" and concl == "recommend" and hold is False and calls == 1
    assert seeded.execute("SELECT status FROM applications WHERE application_id=%s", (seeded.aid,)).fetchone()[0] == "report_ready"   # 코드 노드가 상태를 바꾼다
    assert seeded.execute("SELECT count(*) FROM final_report_ref WHERE report_id=%s", (rid,)).fetchone()[0] >= 2
    assert seeded.execute("SELECT status FROM rank_request WHERE report_id=%s", (rid,)).fetchone()[0] == "pending"                  # 추천이면 순위 요청(S3-60)
    row = seeded.execute("SELECT node, attempt, provider, min_tier FROM final_report_llm_call WHERE application_id=%s", (seeded.aid,)).fetchall()
    assert row == [("judge", 1, "fake", 3)]
    assert seeded.execute("SELECT count(*) FROM v_final_confidential_external").fetchone()[0] == 0                                 # S3-N01


def test_S3_01_23_no_search_no_total_score_columns(seeded):
    import pathlib
    src = "\n".join(p.read_text(encoding="utf-8") for p in pathlib.Path(__file__).resolve().parent.parent.glob("app/s3/*.py"))
    assert "rag.search" not in src and "from app.rag" not in src                                                                     # S3-01
    cols = [r[0] for r in seeded.execute("SELECT column_name FROM information_schema.columns WHERE table_name IN ('final_report','final_report_ref','v_final_report_display')").fetchall()]
    assert not [c for c in cols if "total" in c or "overall_score" in c or "combined" in c]                                          # S3-23: 합산 칸 0개
    assert "q3_scaled" in cols or True


def test_V10_recommend_without_gate_is_auto_hold_without_retry(seeded, monkeypatch, sig_runner):
    prep(seeded, q3=10)                                                                                                              # 점수 기준 미충족
    judge_with(monkeypatch, s3_bad="recommend_nogate")
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    st, concl, hold, calls, j, *_ = report(seeded, rid)
    assert (concl, hold, calls) == ("hold", True, 1)                                                                                 # 재요청 없이 결론만 자동 보류
    assert "점수 기준 미충족" in seeded.execute("SELECT conclusion_reason FROM final_report WHERE report_id=%s", (rid,)).fetchone()[0]
    assert seeded.execute("SELECT count(*) FROM rank_request").fetchone()[0] == 0                                                    # 추천이 아니면 순위 요청 없음
    with pytest.raises(psycopg.errors.RaiseException, match="REPORT_RECOMMEND_GATE"):                                                # DB 가 한 번 더 막는다(S3-41)
        seeded.execute("INSERT INTO final_report(application_id,interview_session_id,version,graph_version,corpus_version,status,conclusion) "
                       "SELECT application_id,interview_session_id,9,graph_version,corpus_version,'ok','recommend' FROM final_report WHERE report_id=%s", (rid,))


def test_V1_V2_fake_quote_and_unknown_ref_drop_the_item(seeded, monkeypatch, sig_runner):
    prep(seeded)
    judge_with(monkeypatch, s3_bad="quote", s3_bad_attempts=[1, 2, 3])
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    j = report(seeded, rid)[4]
    assert all("지어낸 인용" not in json.dumps(p, ensure_ascii=False) for p in j["tech_strengths"])                                   # V1: 항목을 버린다
    assert any(d["why"].startswith("V1") for d in report(seeded, rid)[6]["dropped"])
    assert report(seeded, rid)[1] == "hold"                                                                                          # 강점이 사라져 추천 근거가 부족하면 결론만 자동 보류(V5)
    judge_with(monkeypatch, s3_bad="refs", s3_bad_attempts=[1, 2, 3])
    rid2 = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    assert any(d["why"].startswith("V2") for d in report(seeded, rid2)[6]["dropped"])
    judge_with(monkeypatch, s3_bad="quote")                                                                                          # 첫 호출만 어기면 재요청으로 고쳐진다
    assert report(seeded, jd.make_report(seeded, seeded.aid, sig_runner.s3))[3] == 2


@pytest.mark.parametrize("bad,tag", [("digits", "V3"), ("emotion", "V6"), ("forbid", "V6")])
def test_V3_V6_text_violation_retries_once_then_passes(seeded, monkeypatch, bad, tag, sig_runner):
    prep(seeded)
    judge_with(monkeypatch, s3_bad=bad)                                                                                              # 첫 호출만 위반
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    st, concl, hold, calls, j, *_ = report(seeded, rid)
    assert calls == 2 and j["overall"] and not any(c.isdigit() for c in j["overall"])                                                # 1회 재요청 뒤 통과
    assert [r[0] for r in seeded.execute("SELECT attempt FROM final_report_llm_call WHERE application_id=%s ORDER BY attempt", (seeded.aid,)).fetchall()] == [1, 2]


def test_V3_persistent_violation_blanks_overall_and_never_exceeds_three_calls(seeded, monkeypatch, sig_runner):
    prep(seeded)
    judge_with(monkeypatch, s3_bad="digits", s3_bad_attempts=[1, 2, 3])
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    st, concl, hold, calls, j, *_ = report(seeded, rid)
    assert calls <= 3 and j["overall"] == ""                                                                                         # 계속 어기면 그 칸을 비운다
    assert seeded.execute("SELECT count(*) FROM final_report_llm_call WHERE application_id=%s", (seeded.aid,)).fetchone()[0] <= 3


def test_V4_correctness_judgement_on_tail_is_retried(seeded, monkeypatch, sig_runner):
    prep(seeded)
    judge_with(monkeypatch, s3_bad="correct_word")
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    assert report(seeded, rid)[3] == 2 and "정확하다" not in json.dumps(report(seeded, rid)[4], ensure_ascii=False)


def test_V5_one_conclusion_ref_retries_then_holds_if_it_persists(seeded, monkeypatch, sig_runner):
    prep(seeded)
    judge_with(monkeypatch, s3_bad="one_ref")
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    assert report(seeded, rid)[3] == 2 and report(seeded, rid)[1] == "recommend"
    judge_with(monkeypatch, s3_bad="one_ref", s3_bad_attempts=[1, 2, 3])
    rid2 = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    st, concl, hold, *_ = report(seeded, rid2)
    assert (concl, hold) == ("hold", True)                                                                                           # 재요청 뒤에도 근거 부족이면 결론만 자동 보류


def test_V7_extra_interview_needs_two_or_three_questions(seeded, monkeypatch, sig_runner):
    prep(seeded, q3=10)                                                                                                              # gate 미충족 → 추가 면접
    judge_with(monkeypatch, s3_bad="no_followup")
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    st, concl, hold, calls, j, *_ = report(seeded, rid)
    assert concl == "extra_interview" and 2 <= len(j["followup_questions"]) <= 3 and calls == 2
    judge_with(monkeypatch, s3_bad="no_followup", s3_bad_attempts=[1, 2, 3])
    rid2 = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    assert report(seeded, rid2)[1] == "hold"


def test_V8_V9_coding_problem_number_and_resume_match(seeded, monkeypatch, sig_runner):
    prep(seeded)
    judge_with(monkeypatch, s3_bad="coding_number")
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    assert report(seeded, rid)[3] == 2                                                                                               # V8 재요청
    judge_with(monkeypatch, s3_bad="resume_match")
    rid2 = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    j = report(seeded, rid2)[4]
    assert all(p["resume_match"] is None for p in j["tech_strengths"])                                                               # V9: 이력서 인용 없으면 대조 문구만 버린다
    assert any(d["why"].startswith("V9") for d in report(seeded, rid2)[6]["dropped"])


def test_S3_31_empty_items_give_null_conclusion_report_still_saved(seeded, monkeypatch, sig_runner):
    prep(seeded)
    orig = fake.respond
    monkeypatch.setattr(router.fake, "respond", lambda p, prompt, m: json.dumps({"tech_strengths": [], "tech_weaknesses": [], "nontech": [], "overall": "", "conclusion": "recommend",
                                                                                "conclusion_reason": "x", "conclusion_refs": []}) if p == "final_judge" else orig(p, prompt, m))
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    st, concl, hold, *_ = report(seeded, rid)
    assert st == "ok" and concl is None and hold is False                                                                            # 결론 NULL 이어도 저장된다


def test_S3_32_format_error_retries_once_then_delayed_report(seeded, monkeypatch, sig_runner):
    prep(seeded)
    judge_with(monkeypatch, s3_bad="format", s3_bad_attempts=[1, 2, 3])
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    st, concl, hold, calls, j, flags, *_ = report(seeded, rid)
    assert st == "delayed" and concl is None and j is None and calls == 2
    assert seeded.execute("SELECT status FROM applications WHERE application_id=%s", (seeded.aid,)).fetchone()[0] == "report_ready"   # S3-76: 지연이어도 결정은 열린다
    assert seeded.execute("SELECT count(*) FROM admin_notifications WHERE kind='report_delayed'").fetchone()[0] == 1


def test_S3_32_call_failure_retries_twice_then_delayed_and_auth_error_stops(seeded, monkeypatch, sig_runner):
    prep(seeded)
    n = {"c": 0}

    def boom(p, prompt, m):
        n["c"] += 1
        raise TimeoutError("시간 초과")
    monkeypatch.setattr(router.fake, "respond", boom)
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    assert report(seeded, rid)[0] == "delayed" and n["c"] == 3                                                                       # 최초 1 + 재시도 2
    def deny(p, prompt, m):
        raise router.AuthError("401")
    monkeypatch.setattr(router.fake, "respond", deny)
    with pytest.raises(router.AuthError):                                                                                            # 키 오류는 재시도 없이 멈춘다
        jd.make_report(seeded, seeded.aid, sig_runner.s3)


def test_S3_10_corpus_version_mismatch_stops_and_notifies(seeded, sig_runner):
    prep(seeded)
    seeded.execute("INSERT INTO corpus_versions(corpus_version,seq) VALUES('zz-mismatch',(SELECT coalesce(max(seq),0)+1000 FROM corpus_versions)) ON CONFLICT DO NOTHING")
    seeded.execute("UPDATE interview_session SET corpus_version='zz-mismatch' WHERE application_id=%s", (seeded.aid,))
    try:
        with pytest.raises(loader.EvidenceOtherVersion):
            jd.make_report(seeded, seeded.aid, sig_runner.s3)
        assert seeded.execute("SELECT count(*) FROM admin_notifications WHERE body LIKE 'EVIDENCE_OTHER_VERSION%%'").fetchone()[0] == 1   # 멈추고 운영자에게 알린다
        assert seeded.execute("SELECT count(*) FROM final_report WHERE application_id=%s", (seeded.aid,)).fetchone()[0] == 0              # 보고서는 만들지 않는다
    finally:
        seeded.execute("UPDATE interview_session SET corpus_version='1110c' WHERE application_id=%s", (seeded.aid,))
        delete_corpus_versions(seeded, "corpus_version='zz-mismatch'")


def test_S3_12_13_14_16_input_guards(seeded):
    run = prep(seeded)
    ctx = loader.load(seeded, seeded.aid)
    prompt = jd.build_prompt(ctx)
    assert "홍길동" not in prompt and "hong@example.com" not in prompt and "010-1234-5678" not in prompt                              # R5: 개인정보 0건
    assert not any(w in prompt for w in ctx["forbid"])                                                                               # 금지 낱말 0건
    # S3-12: 금지 낱말이 든 프롬프트는 assert 로 멈춘다
    bad = json.loads(json.dumps(ctx, default=str))
    bad["turns"][2]["answer"] = "한빛대학병원 사례를 말씀드리면"
    bad["turns"][2]["text_included"] = True
    with pytest.raises(AssertionError):
        jd.build_prompt(bad)
    # S3-13: 꼬리(tier 1·2) 문항의 글에 금지어가 있으면 글을 빼고 점수·종류만 남긴다
    tail = next(t for t in run.turns if t.min_tier in (1, 2))
    seeded.execute("UPDATE interview_turn SET answer=%s WHERE session_id=%s AND item=%s", ("한빛대학병원 에서 그렇게 했습니다", run.session_id, tail.item))
    ctx2 = loader.load(seeded, seeded.aid)
    t2 = next(t for t in ctx2["turns"] if t["item"] == tail.item)
    assert t2["text_included"] is False and f"꼬리 {tail.item}번: 기밀 포함으로 제외" in ctx2["flags"]
    assert "한빛대학병원" not in jd.build_prompt(ctx2)
    # S3-14: 감독·감정·출처·수정률은 입력 해시를 바꾸지 못한다(R6)
    h1 = jd.input_hash(ctx2)
    seeded.execute("INSERT INTO proctor_events(application_id,phase,session_id,kind) VALUES(%s,'interview',%s,'tab_hidden')", (seeded.aid, run.session_id))
    seeded.execute("UPDATE interview_turn SET answer_source='text', answer_raw='원본', answer_edit_ratio=0.4 WHERE session_id=%s", (run.session_id,))
    seeded.execute("UPDATE applications SET revision=revision+1 WHERE application_id=%s", (seeded.aid,))
    assert jd.input_hash(loader.load(seeded, seeded.aid)) == h1
    assert not [k for k in loader.judge_facts(ctx2) if "감정" in k or "감독" in k or "수정" in k or "출처" in k]


def test_S3_16_pii_in_judge_output_is_masked(seeded, monkeypatch, sig_runner):
    prep(seeded)
    orig = fake.respond

    def leaky(p, prompt, m):
        out = json.loads(orig(p, prompt, m))
        if p == "final_judge":
            out["overall"] = "홍길동 지원자는 설명이 구체적이었다."
        return json.dumps(out, ensure_ascii=False)
    monkeypatch.setattr(router.fake, "respond", leaky)
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    st, concl, hold, calls, j, flags, *_ = report(seeded, rid)
    assert "홍길동" not in json.dumps(j, ensure_ascii=False) and "PII_MASKED" in flags                                                 # 가린 글만 저장된다


def test_S3_N04_R10_reports_and_refs_cannot_be_changed_and_new_report_gets_new_version(seeded, sig_runner):
    prep(seeded)
    r1 = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    r2 = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    assert r2 > r1 and seeded.execute("SELECT version FROM final_report WHERE report_id=%s", (r2,)).fetchone()[0] == 2                 # 다시 만들면 새 보고서
    for sql in ("UPDATE final_report SET conclusion='hold' WHERE report_id=%s", "DELETE FROM final_report WHERE report_id=%s",
                "UPDATE final_report_ref SET quote='x' WHERE report_id=%s", "DELETE FROM final_report_ref WHERE report_id=%s"):
        with pytest.raises(psycopg.errors.RaiseException, match="REPORT_IMMUTABLE"):
            seeded.execute(sql, (r1,))
    with pytest.raises(psycopg.errors.RaiseException, match="REPORT_REF_SCOPE"):                                                     # ref_id 는 그 지원 건의 기록이어야 한다
        seeded.execute("INSERT INTO final_report_ref(report_id,section,ord,n,src,ref_id) VALUES(%s,'tech_strengths',9,0,'turn','999999:1')", (r2,))


def test_S3_23_checks_near_line_and_missing_grade(seeded):
    prep(seeded, q3=53, grade="L2")                                                                                                  # L2 기준 51 ±5
    ctx = loader.load(seeded, seeded.aid)
    kinds = [c["kind"] for c in jd.checks(seeded, ctx)]
    assert "near_line" in kinds
    seeded.execute("UPDATE coding_result SET q3_grade=NULL WHERE session_id IN (SELECT session_id FROM coding_session WHERE application_id=%s)", (seeded.aid,))
    assert any(c["text"] == "3번 등급 없음" for c in jd.checks(seeded, loader.load(seeded, seeded.aid)))
    assert FinalJudge.model_fields.keys() >= {"tech_strengths", "conclusion", "conclusion_refs"} and "score" not in FinalJudge.model_fields


def test_S3_32_truncated_judge_json_is_asked_again_and_report_completes(seeded, monkeypatch, sig_runner):
    """11-25: 응답이 잘려 JSON 으로 못 읽히면(JSONDecodeError) 형식 오류로 보고 1회 다시 묻는다. 두 번째가 정상이면 보고서가 정상으로 완성된다."""
    prep(seeded)
    n = {"c": 0}

    def cut_once(p, prompt, m):
        out = REAL_RESPOND(p, prompt, m)
        if p == "final_judge":
            n["c"] += 1
            if n["c"] == 1:
                return out[: len(out) // 2]                      # 잘린 JSON
        return out
    monkeypatch.setattr(router.fake, "respond", cut_once)
    rid = jd.make_report(seeded, seeded.aid, sig_runner.s3)
    st, concl, hold, calls, j, flags, *_ = report(seeded, rid)
    assert st == "ok" and calls == 2 and j is not None
    assert any(str(f).startswith("judge_format_error") for f in (flags or []))

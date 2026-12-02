"""최종 결정(S3-70~S3-79): 열리는 조건, 쌓기, 오래된 보고서 거절, 발표일 확정, 모집 인원 경고, AI 의견 없음."""
import json

import psycopg
import pytest

from app.llm import router
from app.s3 import decide, rank
from conftest import posting_unlocked
from test_s3_rank import mk, respond_with


def hr(conn):
    r = conn.execute("SELECT account_id FROM admin_accounts LIMIT 1").fetchone()
    if r:
        return r[0]
    cols = [x[0] for x in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_name='admin_accounts' AND is_nullable='NO' AND column_default IS NULL").fetchall()]
    vals = {"login_id": "kim.test", "email": "kim.test@example.com", "name": "시험 담당자", "password_hash": "x", "display_name": "시험 담당자"}
    conn.execute(f"INSERT INTO admin_accounts({','.join(cols)}) VALUES({','.join(['%s'] * len(cols))})", [vals.get(c, "x") for c in cols])
    return conn.execute("SELECT account_id FROM admin_accounts ORDER BY account_id DESC LIMIT 1").fetchone()[0]


def dates(conn, close=-1, announce=+5):
    """공고 날짜를 정하고, 기본 시험 지원자(아직 면접 중)는 불참 처리해 '응시 중인 지원자'가 없게 한다."""
    conn.execute("ALTER TABLE applications DISABLE TRIGGER applications_status_guard")
    conn.execute("UPDATE applications SET status='no_show' WHERE application_id=%s AND status='interview'", (conn.aid,))
    conn.execute("ALTER TABLE applications ENABLE TRIGGER applications_status_guard")
    conn.execute("UPDATE job_postings SET close_at=now() + make_interval(days => %s), announce_at=now() + make_interval(days => %s) WHERE posting_code='JP-T-01'", (close, announce))
    posting_unlocked(conn, "UPDATE job_postings SET headcount=2 WHERE posting_code='JP-T-01'")     # 시험 준비: 게시한 공고의 모집 인원은 잠긴다(0014)


def report_of(conn, aid):
    return conn.execute("SELECT report_id FROM final_report WHERE application_id=%s ORDER BY created_at DESC, report_id DESC LIMIT 1", (aid,)).fetchone()[0]


def open_posting(conn, monkeypatch):
    respond_with(monkeypatch)
    rank.run_pending(conn, "JP-T-01")
    rank.finalize(conn, "JP-T-01")


def err(fn):
    with pytest.raises(decide.DecisionError) as e:
        fn()
    return e.value.code


def test_S3_70_decision_opens_only_after_close_no_examinee_and_rank_final(seeded, monkeypatch):
    respond_with(monkeypatch)
    a = mk(seeded, 90, 80)
    who = hr(seeded)
    dates(seeded, close=+3)                                                                                    # 전형 마감 전
    assert err(lambda: decide.decide(seeded, a, "pass", who, None, report_of(seeded, a))) == "POSTING_EVAL_INCOMPLETE"
    dates(seeded, close=-1)
    other = mk(seeded, 80, 80, conclusion="not_recommend")
    seeded.execute("ALTER TABLE applications DISABLE TRIGGER applications_status_guard")
    seeded.execute("UPDATE applications SET status='coding' WHERE application_id=%s", (other,))                # 응시 중인 지원자가 있다
    seeded.execute("ALTER TABLE applications ENABLE TRIGGER applications_status_guard")
    assert err(lambda: decide.decide(seeded, a, "pass", who, None, report_of(seeded, a))) == "POSTING_EVAL_INCOMPLETE"
    seeded.execute("ALTER TABLE applications DISABLE TRIGGER applications_status_guard")
    seeded.execute("UPDATE applications SET status='no_show' WHERE application_id=%s", (other,))
    seeded.execute("ALTER TABLE applications ENABLE TRIGGER applications_status_guard")
    assert err(lambda: decide.decide(seeded, a, "pass", who, None, report_of(seeded, a))) == "POSTING_RANK_NOT_FINAL"   # 순위 확정 전
    assert not decide.posting_status(seeded, "JP-T-01")["open"]
    rank.run_pending(seeded, "JP-T-01"); rank.finalize(seeded, "JP-T-01")
    assert decide.posting_status(seeded, "JP-T-01")["open"]
    assert decide.decide(seeded, a, "pass", who, "근거 충분", report_of(seeded, a))
    assert seeded.execute("SELECT count(*) FROM final_decisions").fetchone()[0] == 1


def test_S3_73_decisions_accumulate_with_rank_snapshot_and_anyone_can_be_chosen(seeded, monkeypatch):
    dates(seeded)
    a, b = mk(seeded, 90, 80), mk(seeded, 60, 20, conclusion="not_recommend")
    open_posting(seeded, monkeypatch)
    who = hr(seeded)
    for d in ("hold", "pass", "fail", "pass"):                                                                  # 몇 번이든 바꿀 수 있다
        decide.decide(seeded, a, d, who, f"{d} 사유", report_of(seeded, a))
    decide.decide(seeded, b, "pass", who, "예비 합격자가 아니어도 고를 수 있다", report_of(seeded, b))
    rows = seeded.execute("SELECT decision, rank_at_decision, preliminary_at_decision, decided_by, preliminary_reason_at_decision FROM final_decisions WHERE application_id=%s ORDER BY decision_id", (a,)).fetchall()
    assert [r[0] for r in rows] == ["hold", "pass", "fail", "pass"] and all(r[1] == 1 and r[2] is True and r[3] == who for r in rows)    # 변경마다 새 행, 당시 순위·예비 여부
    assert rows[0][4]["reason"] == "LLM 순위 상위"
    assert decide.latest_decisions(seeded, "JP-T-01")[a]["decision"] == "pass"
    for sql in ("UPDATE final_decisions SET decision='fail'", "DELETE FROM final_decisions"):
        with pytest.raises(psycopg.errors.RaiseException, match="REPORT_IMMUTABLE"):
            seeded.execute(sql)                                                                                 # 결정은 쌓기만 한다(R10)


def test_S3_75_stale_report_and_wrong_phase_are_rejected(seeded, monkeypatch):
    dates(seeded)
    a = mk(seeded, 90, 80)
    open_posting(seeded, monkeypatch)
    who = hr(seeded)
    old = report_of(seeded, a)
    seeded.execute("""INSERT INTO final_report(application_id,interview_session_id,version,graph_version,corpus_version,status,judge,conclusion,judge_calls)
                      SELECT application_id,interview_session_id,2,graph_version,corpus_version,'ok',judge,conclusion,1 FROM final_report WHERE report_id=%s""", (old,))
    assert err(lambda: decide.decide(seeded, a, "pass", who, None, old)) == "DECISION_STALE_REPORT"            # 보고서가 새로 만들어짐
    assert decide.decide(seeded, a, "pass", who, None, report_of(seeded, a))
    assert err(lambda: decide.decide(seeded, a, "pass", who, None, report_of(seeded, a), phase="S2")) == "PHASE_OR_VERSION_MISMATCH"
    assert err(lambda: decide.decide(seeded, a, "pass", who, None, report_of(seeded, a), graph_version="old")) == "PHASE_OR_VERSION_MISMATCH"
    assert seeded.execute("SELECT count(*) FROM final_decisions").fetchone()[0] == 1                            # 무시하고 기록만 남는다


def test_S3_74_announcement_finalizes_last_decision_and_notices_follow(seeded, monkeypatch, sig_runner):
    dates(seeded)
    p, h, u, f = mk(seeded, 95, 80), mk(seeded, 90, 80), mk(seeded, 85, 80), mk(seeded, 80, 80)
    open_posting(seeded, monkeypatch)
    who = hr(seeded)
    decide.decide(seeded, p, "pass", who, None, report_of(seeded, p))
    decide.decide(seeded, h, "hold", who, None, report_of(seeded, h))
    decide.decide(seeded, f, "pass", who, None, report_of(seeded, f)); decide.decide(seeded, f, "fail", who, None, report_of(seeded, f))
    assert decide.finalize_announced(seeded, sig_runner.s3) == 0                                                               # 발표일 전에는 확정하지 않는다
    dates(seeded, close=-8, announce=-1)
    assert err(lambda: decide.decide(seeded, u, "pass", who, None, report_of(seeded, u))) == "DECISION_WINDOW_CLOSED"   # 발표일 뒤 결정 시도
    assert decide.finalize_announced(seeded, sig_runner.s3) == 4
    st = {a: seeded.execute("SELECT status FROM applications WHERE application_id=%s", (a,)).fetchone()[0] for a in (p, h, u, f)}
    assert st == {p: "final_pass", h: "final_fail", u: "final_fail", f: "final_fail"}                           # 합격 → 최종 합격, 보류·미결정·불합격 → 최종 불합격
    sys_rows = seeded.execute("SELECT actor, decided_by FROM final_decisions WHERE actor IS NOT NULL").fetchall()
    assert len(sys_rows) == 4 and all(r == ("system:final_expired", None) for r in sys_rows)
    assert decide.finalize_announced(seeded, sig_runner.s3) == 0                                                               # 여러 번 돌아도 같다. 확정 뒤에는 바뀌지 않는다
    assert err(lambda: decide.decide(seeded, p, "fail", who, None, report_of(seeded, p))) in ("DECISION_WINDOW_CLOSED", "POSTING_EVAL_INCOMPLETE")   # 합격 취소 없음
    # 안내는 발표일 다음 날(T+43)에 나간다
    from app.jobs import signals
    dates(seeded, close=-8, announce=-0.5 if False else 0)
    assert signals.notices_due(seeded, sig_runner.notice_g)["created"] == 0                                                                 # 발표일 당일에는 아직
    dates(seeded, close=-9, announce=-2)
    assert signals.notices_due(seeded, sig_runner.notice_g)["created"] == 8                                                                  # 4명 × (사이트+이메일)


def test_S3_77a_over_headcount_is_saved_with_warning_and_board_counts(seeded, monkeypatch):
    dates(seeded)                                                                                               # 모집 인원 2명
    ids = [mk(seeded, t, 80) for t in (95, 90, 85)]
    open_posting(seeded, monkeypatch)
    who = hr(seeded)
    for a in ids:
        decide.decide(seeded, a, "pass", who, None, report_of(seeded, a))
    b = decide.board(seeded, "JP-T-01")
    assert b["counts"]["pass"] == 3 and b["headcount"] == 2 and "모집 인원(2명)보다 많습니다" in b["warning"]    # 막지 않고 경고만
    assert [i["position"] for i in b["items"]] == [1, 2, 3] and b["status"]["open"] and not b["status"]["read_only"]
    assert all(set(i) >= {"q3_scaled", "tech_score", "gate_pass", "conclusion", "decision", "preliminary"} for i in b["items"])


def test_S3_76_report_without_conclusion_still_open_for_decision(seeded, monkeypatch):
    dates(seeded)
    a = mk(seeded, 90, 80)
    seeded.execute("ALTER TABLE final_report DISABLE TRIGGER final_report_immutable")
    seeded.execute("UPDATE final_report SET conclusion=NULL, status='delayed', judge=NULL WHERE application_id=%s", (a,))
    seeded.execute("ALTER TABLE final_report ENABLE TRIGGER final_report_immutable")
    seeded.execute("DELETE FROM rank_request WHERE application_id=%s", (a,))
    open_posting(seeded, monkeypatch)
    who = hr(seeded)
    assert decide.decide(seeded, a, "pass", who, "AI 의견 없이 결정", report_of(seeded, a))
    it = decide.board(seeded, "JP-T-01")["items"][0]
    assert it["ai_note"] == "AI 의견 없음" and it["decision"] == "pass"


def test_S3_71_signal_job_finalizes_rank_after_close_and_runs_daily_bundle(seeded, monkeypatch, sig_runner):
    respond_with(monkeypatch)
    from app.jobs import signals
    dates(seeded, close=-1, announce=+6)
    mk(seeded, 90, 80); mk(seeded, 85, 80)
    out = signals.daily(seeded, graphs=sig_runner.s3, notice=sig_runner.notice_g)
    assert out["rank_final"] == ["JP-T-01"]                                                                     # 마감 뒤 대기 요청 처리 + 확정 패스
    assert decide.posting_status(seeded, "JP-T-01")["open"]
    assert signals.daily(seeded, graphs=sig_runner.s3, notice=sig_runner.notice_g)["rank_final"] == []                                                            # 여러 번 돌아도 같다

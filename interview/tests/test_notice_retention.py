"""안내·보관(DB-TRD 5·6절, LG-44, DB-74): 안내는 한 번만, 시험 모드는 이메일을 돌려 보낸다, 기한이 지나면 지우고 기록만 남긴다."""
import psycopg
import pytest

from app.jobs import signals
from app.service import notices, retention
from conftest import add_application


@pytest.fixture()
def mails():
    sent = []
    notices.set_sender(lambda to, subject, body: sent.append((to, subject, body)))
    yield sent
    notices.set_sender(None)


def set_status(conn, aid, status, **extra):
    """시험 준비용: 상태 전이 검사(트리거)를 잠깐 끄고 원하는 끝 상태로 만든다. 전이 규칙 자체는 test_db_rules 가 시험한다."""
    conn.execute("ALTER TABLE applications DISABLE TRIGGER applications_status_guard")
    try:
        conn.execute("UPDATE applications SET status=%s WHERE application_id=%s", (status, aid))
        for k, v in extra.items():
            conn.execute(f"UPDATE applications SET {k}=%s WHERE application_id=%s", (v, aid))
    finally:
        conn.execute("ALTER TABLE applications ENABLE TRIGGER applications_status_guard")


def dates(conn, **offsets):
    """공고 날짜를 지금 기준 일수로 바꾼다(음수 = 지남)."""
    for col, days in offsets.items():
        conn.execute(f"UPDATE job_postings SET {col}=now() + make_interval(days => %s) WHERE posting_code='JP-T-01'", (days,))


def test_notice_only_after_time_once_and_email_is_redirected_in_test_mode(seeded, mails, monkeypatch, sig_runner):
    monkeypatch.setenv("NOTICE_TEST_TO", "inbox@test.local")
    set_status(seeded, seeded.aid, "screen_rejected")
    dates(seeded, screen_due_at=+1)
    assert signals.notices_due(seeded, sig_runner.notice_g)["created"] == 0                                       # 시각 전에는 안내 없음
    dates(seeded, screen_due_at=-1)
    r = signals.notices_due(seeded, sig_runner.notice_g)
    assert r["created"] == 2 and r["sent"] == 2                                      # 사이트 + 이메일
    assert mails == [("inbox@test.local", notices.SUBJECT["screen_fail"], notices.BODY["screen_fail"])]    # 지원자 주소로는 나가지 않는다
    assert signals.notices_due(seeded, sig_runner.notice_g)["created"] == 0 and len(mails) == 1                   # 여러 번 돌아도 한 번만(UNIQUE)
    row = seeded.execute("SELECT redirected, sent_to, sent_by FROM applicant_notice WHERE channel='email'").fetchone()
    assert row == (True, "inbox@test.local", "system:auto_notice")
    assert "hong@example.com" not in str(seeded.execute("SELECT * FROM applicant_notice").fetchall())


def test_notice_without_redirect_target_is_skipped_not_faked(seeded, mails, monkeypatch, sig_runner):
    monkeypatch.delenv("NOTICE_TEST_TO", raising=False)
    set_status(seeded, seeded.aid, "final_pass")
    dates(seeded, announce_at=-2)
    signals.notices_due(seeded, sig_runner.notice_g)
    assert mails == []
    st = seeded.execute("SELECT status, fail_reason FROM applicant_notice WHERE channel='email'").fetchone()
    assert st[0] == "skipped" and "NOTICE_TEST_TO" in st[1]                          # 보낸 것처럼 꾸미지 않고 이유를 남긴다


def test_notice_failure_retries_then_alerts_admin_and_holds_retention(seeded, monkeypatch, sig_runner):
    monkeypatch.setenv("NOTICE_TEST_TO", "inbox@test.local")

    def boom(*a):
        raise notices.MailError("SMTP_NOT_CONFIGURED")
    notices.set_sender(boom)
    try:
        set_status(seeded, seeded.aid, "final_fail")
        dates(seeded, announce_at=-3)
        for _ in range(3):
            signals.notices_due(seeded, sig_runner.notice_g)
    finally:
        notices.set_sender(None)
    st = seeded.execute("SELECT status, attempts FROM applicant_notice WHERE channel='email'").fetchone()
    assert st == ("failed", 3)
    assert seeded.execute("SELECT count(*) FROM admin_notifications WHERE kind='notice_failed'").fetchone()[0] == 1
    retention.fill_retain_until(seeded)
    assert seeded.execute("SELECT retain_until FROM applications WHERE application_id=%s", (seeded.aid,)).fetchone()[0] is None     # 삭제 보류


@pytest.mark.parametrize("status,kind,days_key", [("screen_rejected", "screen_fail", "fail_days"), ("final_fail", "final_fail", "fail_days"), ("final_pass", "final_pass", "pass_days")])
def test_retain_until_starts_from_notice_time(seeded, mails, monkeypatch, status, kind, days_key, sig_runner):
    from app.settings import settings
    monkeypatch.setenv("NOTICE_TEST_TO", "inbox@test.local")
    set_status(seeded, seeded.aid, status)
    dates(seeded, screen_due_at=-5, announce_at=-5)
    signals.notices_due(seeded, sig_runner.notice_g)
    assert retention.fill_retain_until(seeded) == 1
    days = settings()["retention"][days_key]
    diff = seeded.execute("""SELECT a.retain_until - max(n.sent_at) FROM applications a JOIN applicant_notice n USING(application_id)
                             WHERE a.application_id=%s GROUP BY a.retain_until""", (seeded.aid,)).fetchone()[0]
    assert abs(diff.total_seconds() - days * 86400) < 5                              # 안내 발송 시각 + 설정 일수
    assert retention.fill_retain_until(seeded) == 0                                  # 이미 채운 건은 건드리지 않는다


def test_retain_until_for_no_show_and_withdrawn(seeded):
    from app.settings import settings
    dates(seeded, close_at=-10, screen_due_at=-10)
    set_status(seeded, seeded.aid, "no_show")
    other = add_application(seeded, "interview")
    set_status(seeded, other, "withdrawn", withdrawn_stage="'exam'" if False else "exam", withdrawn_at="2026-01-01")
    assert retention.fill_retain_until(seeded) == 2
    c = settings()["retention"]
    r = seeded.execute("SELECT a.end_status, a.retain_until - p.close_at FROM applications a JOIN job_postings p USING(posting_code) WHERE a.application_id=%s", (seeded.aid,)).fetchone()
    assert r[0] == "no_show" and abs(r[1].total_seconds() - c["fail_days"] * 86400) < 5                     # 전형 마감 + 3일
    w = seeded.execute("SELECT end_status, retain_until FROM applications WHERE application_id=%s", (other,)).fetchone()
    assert w[0] == "withdrawn" and str(w[1])[:10] == "2026-01-08"                                          # 철회 + 7일


def _populate(conn, aid):
    """삭제 대상 데이터를 두루 채운다."""
    conn.execute("INSERT INTO checkpoints(thread_id,checkpoint_ns,checkpoint_id,type,checkpoint,metadata) VALUES(%s,'','c1','json','{}','{}')", (str(aid),))
    sid = conn.execute("INSERT INTO interview_session(application_id,graph_version,corpus_version,start_band,band_source,consent_api,status) VALUES(%s,'x','1110c','중','x',true,'finished') RETURNING session_id", (aid,)).fetchone()[0]
    conn.execute("INSERT INTO interview_turn(session_id,item,kind,track,question,answer) VALUES(%s,3,'main','tech','질문','답변 원문')", (sid,))
    conn.execute("INSERT INTO proctor_events(application_id,session_id,kind) VALUES(%s,%s,'no_face')", (aid, sid)) if False else None
    conn.execute("INSERT INTO device_check(application_id,try_no,ok,phase) VALUES(%s,1,true,'interview')", (aid,))
    return sid


def test_LG44_DB74_purge_deletes_everything_but_anonymous_row_and_logs_without_pii(seeded):
    from app.settings import settings
    aid = seeded.aid
    sid = _populate(seeded, aid)
    set_status(seeded, aid, "final_fail", retain_until="2000-01-01", end_status="final_fail")
    cand = seeded.execute("SELECT candidate_id FROM applications WHERE application_id=%s", (aid,)).fetchone()[0]
    out = retention.run(seeded)
    assert [p["application_id"] for p in out["purged"]] == [aid]
    # 지원자 개인정보·이력서·답변·체크포인트가 0건
    q = lambda sql, p=(aid,): seeded.execute(sql, p).fetchone()[0]   # noqa: E731
    assert q("SELECT count(*) FROM candidate_pii WHERE candidate_id=%s", (cand,)) == 0
    assert q("SELECT count(*) FROM resumes WHERE application_id=%s") == 0
    assert q("SELECT count(*) FROM handoff WHERE application_id=%s") == 0
    assert q("SELECT count(*) FROM interview_turn WHERE session_id=%s", (sid,)) == 0
    assert q("SELECT count(*) FROM interview_session WHERE application_id=%s") == 0
    assert q("SELECT count(*) FROM coding_session WHERE application_id=%s") == 0
    assert q("SELECT count(*) FROM device_check WHERE application_id=%s") == 0
    assert q("SELECT count(*) FROM checkpoints WHERE thread_id=%s", (str(aid),)) == 0                      # LG-44: 체크포인트 0건
    # 익명 행만 남는다
    assert seeded.execute("SELECT purged_at IS NOT NULL, status FROM applications WHERE application_id=%s", (aid,)).fetchone() == (True, "final_fail")
    log = seeded.execute("SELECT * FROM deletion_log WHERE application_id=%s", (aid,)).fetchall()
    assert len(log) == 1 and "홍길동" not in str(log) and "hong@example.com" not in str(log)                  # 이름·연락처는 적지 않는다
    assert {"resume", "interview", "checkpoint", "account"} <= set(seeded.execute("SELECT deleted_kinds FROM deletion_log WHERE application_id=%s", (aid,)).fetchone()[0])
    assert seeded.execute("SELECT count(*) FROM v_retention_due").fetchone()[0] == 0
    assert retention.run(seeded)["purged"] == []                                                              # 다시 돌려도 같다


def test_purge_waits_for_retain_until_and_never_touches_unfilled(seeded):
    set_status(seeded, seeded.aid, "final_fail", retain_until=None)
    assert retention.run(seeded)["purged"] == []                                                              # 기한이 없으면 지우지 않는다
    seeded.execute("UPDATE applications SET retain_until=now() + interval '1 day' WHERE application_id=%s", (seeded.aid,))
    assert retention.run(seeded)["purged"] == []                                                              # 기한 전에는 지우지 않는다
    assert seeded.execute("SELECT count(*) FROM candidate_pii").fetchone()[0] >= 1


def test_purge_clears_realtime_keys(seeded):
    import redis
    from app.settings import redis_url
    rd = redis.Redis.from_url(redis_url(), decode_responses=True)
    set_status(seeded, seeded.aid, "no_show", retain_until="2000-01-01")
    rd.set(f"tts:{seeded.aid}:3", "x"); rd.set(f"busy:{seeded.aid}", "1"); rd.set(f"identity:{seeded.aid}", "x"); rd.set("tts:99999:3", "other")
    retention.run(seeded, rd)
    assert not rd.exists(f"tts:{seeded.aid}:3") and not rd.exists(f"busy:{seeded.aid}") and not rd.exists(f"identity:{seeded.aid}")
    assert rd.exists("tts:99999:3")                                                                           # 다른 지원 건은 건드리지 않는다
    rd.delete("tts:99999:3")


def test_signal_no_show_at_close_and_daily_bundle_is_idempotent(seeded, mails, monkeypatch, sig_runner):
    from app.jobs import signals
    monkeypatch.setenv("NOTICE_TEST_TO", "inbox@test.local")
    dates(seeded, close_at=+2)
    assert signals.no_show(seeded) == 0                                                                       # 전형 마감 전에는 불참 처리 없음
    dates(seeded, close_at=-1)
    out = signals.daily(seeded, graphs=sig_runner.s3, notice=sig_runner.notice_g)
    assert out["no_show"] == 1
    assert seeded.execute("SELECT status, end_status FROM applications WHERE application_id=%s", (seeded.aid,)).fetchone() == ("no_show", "no_show")
    again = signals.daily(seeded, graphs=sig_runner.s3, notice=sig_runner.notice_g)
    assert again["no_show"] == 0 and again["notices"]["created"] == 0 and again["retention"]["purged"] == []   # 여러 번 돌아도 같다


def test_celery_task_runs_the_daily_bundle(seeded, monkeypatch):
    """Celery 작업은 DB 를 직접 열어 묶음을 돌린다(브로커 없이 함수 호출로 확인)."""
    from app.jobs import celery_app
    dates(seeded, close_at=-1)
    out = celery_app.daily_task.run()
    assert out["no_show"] == 1 and {"no_show", "notices", "retention"} <= set(out)


def test_LG44_purge_removes_s3_reports_decisions_but_only_the_purge_batch_can_delete(seeded):
    """보고서·결정은 평소에 고칠 수도 지울 수도 없지만(R10), 보관 기한 배치는 지운다."""
    import psycopg as pg
    from test_s3_rank import mk
    a = mk(seeded, 90, 80)
    rid = seeded.execute("SELECT report_id FROM final_report WHERE application_id=%s", (a,)).fetchone()[0]
    with pytest.raises(pg.errors.RaiseException, match="REPORT_IMMUTABLE"):
        seeded.execute("DELETE FROM final_report WHERE report_id=%s", (rid,))                                  # 평소에는 지울 수 없다
    set_status(seeded, a, "final_fail", retain_until="2000-01-01", end_status="final_fail")
    out = retention.run(seeded)
    assert a in [p["application_id"] for p in out["purged"]]
    assert seeded.execute("SELECT count(*) FROM final_report WHERE application_id=%s", (a,)).fetchone()[0] == 0
    assert seeded.execute("SELECT count(*) FROM rank_request WHERE application_id=%s", (a,)).fetchone()[0] == 0
    assert "report" in seeded.execute("SELECT deleted_kinds FROM deletion_log WHERE application_id=%s", (a,)).fetchone()[0]
    b = mk(seeded, 80, 80)                                                                                       # 켜 둔 설정은 그 트랜잭션에서만 쓰인다
    with pytest.raises(pg.errors.RaiseException, match="REPORT_IMMUTABLE"):
        seeded.execute("DELETE FROM final_report WHERE application_id=%s", (b,))

"""0012·0013: 쌓기만(R10) 트리거, 게시 뒤 공고 잠금(DB-52), 청크 글 고정(CHUNK_TEXT_CHANGED), 시험 모드 날짜 넘기기(OP-09·OP-09a·DB-57·UI-236),
점검 뷰(DB-80·RC-37 v_card_unknown_jdc). 규칙마다 어기는 UPDATE·DELETE 를 보내 그 코드로 거부되는지 본다."""
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api import auth
from app.jobs import signals
from app.service import notices
from app.service import test_clock as TC
from conftest import DB, add_application, delete_corpus_versions, delete_deletion_log

DATE_COLS = ("apply_until", "edit_until", "screen_start_at", "screen_due_at", "exam_from", "close_at", "announce_at")


def _err(conn, sql, params=()):
    with pytest.raises(psycopg.errors.DatabaseError) as e:
        conn.execute(sql, params)
    return str(e.value)


def _posting_dates(conn, t_days: float = -1.0, code: str = "JP-T-01") -> None:
    """공고 날짜 7개를 T(접수 마감) = 지금 + t_days 일로 채운다(설정 간격 6·7·14·14·35·42)."""
    conn.execute("""UPDATE job_postings SET apply_until=now()+make_interval(secs => %(t)s*86400), edit_until=now()+make_interval(secs => (%(t)s+6)*86400),
                      screen_start_at=now()+make_interval(secs => (%(t)s+7)*86400), screen_due_at=now()+make_interval(secs => (%(t)s+14)*86400),
                      exam_from=now()+make_interval(secs => (%(t)s+14)*86400), close_at=now()+make_interval(secs => (%(t)s+35)*86400),
                      announce_at=now()+make_interval(secs => (%(t)s+42)*86400) WHERE posting_code=%(p)s""", {"t": t_days, "p": code})


@pytest.fixture()
def admin(conn):
    aid = conn.execute("INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES('clock.test',%s,'날짜담당') ON CONFLICT(login_id) DO UPDATE SET display_name='날짜담당' RETURNING account_id",
                       (auth.hash_password("pw-1234"),)).fetchone()[0]
    yield aid
    conn.execute("ALTER TABLE test_clock_advances DISABLE TRIGGER test_clock_advances_guard")
    try:
        conn.execute("DELETE FROM test_clock_advances WHERE admin_account_id=%s", (aid,))
    finally:
        conn.execute("ALTER TABLE test_clock_advances ENABLE TRIGGER test_clock_advances_guard")
    conn.execute("DELETE FROM admin_accounts WHERE account_id=%s", (aid,))


@pytest.fixture()
def mails(monkeypatch):
    sent = []
    monkeypatch.setenv("NOTICE_TEST_TO", "inbox@test.local")
    notices.set_sender(lambda to, subject, body: sent.append((to, subject, body)))
    yield sent
    notices.set_sender(None)


def _daily(runner):
    return lambda c: signals.daily(c, graphs=runner.s3, notice=runner.notice_g, s0=runner.s0, s1=runner.s1, close=runner.close_g, s2=runner)


# ------------------------------------------------------------------------------------------------ R10 쌓기만
def test_R10_DB81_llm_call_rows_cannot_be_updated_or_deleted_except_retention_purge(seeded):
    c = seeded
    sid = c.execute("""INSERT INTO interview_session(application_id,graph_version,corpus_version,start_band,band_source,consent_api,status)
                       VALUES(%s,'x','1110c','중','x',true,'finished') RETURNING session_id""", (c.aid,)).fetchone()[0]
    c.execute("INSERT INTO interview_llm_call(session_id,provider,model,min_tier,purpose) VALUES(%s,'anthropic','m',0,'question')", (sid,))
    c.execute("INSERT INTO screening_llm_call(application_id,node,provider,model,min_tier) VALUES(%s,'score','anthropic','m',0)", (c.aid,))
    c.execute("INSERT INTO final_report_llm_call(application_id,node,attempt,provider,model,min_tier,input_hash) VALUES(%s,'judge',1,'anthropic','m',0,'h')", (c.aid,))
    for t in ("interview_llm_call", "screening_llm_call", "final_report_llm_call"):
        key = "session_id" if t == "interview_llm_call" else "application_id"
        val = sid if t == "interview_llm_call" else c.aid
        assert "LLM_CALL_APPEND_ONLY" in _err(c, f"UPDATE {t} SET model='other' WHERE {key}=%s", (val,))
        assert "LLM_CALL_APPEND_ONLY" in _err(c, f"DELETE FROM {t} WHERE {key}=%s", (val,))
        with c.transaction():                                                         # 보관 기한 삭제만(같은 트랜잭션의 app.purging)
            c.execute("SELECT set_config('app.purging','on',true)")
            assert c.execute(f"DELETE FROM {t} WHERE {key}=%s", (val,)).rowcount == 1
        assert c.execute("SELECT coalesce(current_setting('app.purging', true),'')").fetchone()[0] != "on"     # 설정은 트랜잭션 밖으로 새지 않는다


def test_R10_DB74_deletion_log_has_no_exception(conn):
    conn.execute("""INSERT INTO deletion_log(application_id,posting_code,end_status,retain_until,deleted_kinds,file_count,row_count,actor)
                    VALUES(-1,'JP-T-01','screen_fail',now(),'{resume}',0,1,'system:retention')""")
    try:
        assert "DELETION_LOG_APPEND_ONLY" in _err(conn, "UPDATE deletion_log SET row_count=2 WHERE application_id=-1")
        with conn.transaction():
            conn.execute("SELECT set_config('app.purging','on',true)")                 # 보관 배치 설정으로도 지울 수 없다
            with pytest.raises(psycopg.errors.RaiseException, match="DELETION_LOG_APPEND_ONLY"):
                with conn.transaction():
                    conn.execute("DELETE FROM deletion_log WHERE application_id=-1")
    finally:
        delete_deletion_log(conn, "application_id=-1", ())


def test_R10_DB04_corpus_versions_append_only_except_same_job_rollback(conn):
    conn.execute("INSERT INTO corpus_versions(corpus_version,seq) VALUES('zz-cv',(SELECT max(seq)+1 FROM corpus_versions))")
    try:
        assert "CORPUS_VERSION_IMMUTABLE" in _err(conn, "UPDATE corpus_versions SET note='x' WHERE corpus_version='zz-cv'")
        assert "CORPUS_VERSION_IMMUTABLE" in _err(conn, "DELETE FROM corpus_versions WHERE corpus_version='zz-cv'")
    finally:
        delete_corpus_versions(conn, "corpus_version='zz-cv'")                         # app.corpus_rollback(되돌리기와 같은 설정)
    assert conn.execute("SELECT count(*) FROM corpus_versions WHERE corpus_version='zz-cv'").fetchone()[0] == 0


def test_R10_DOC90_corpus_write_log_only_applied_to_rolled_back_in_rollback(conn):
    lid = conn.execute("INSERT INTO corpus_write_log(corpus_version,source,status) VALUES('zz-log','test','applied') RETURNING log_id").fetchone()[0]
    try:
        assert "CORPUS_WRITE_LOG_APPEND_ONLY" in _err(conn, "DELETE FROM corpus_write_log WHERE log_id=%s", (lid,))
        assert "CORPUS_WRITE_LOG_APPEND_ONLY" in _err(conn, "UPDATE corpus_write_log SET status='rolled_back' WHERE log_id=%s", (lid,))     # 되돌리기 밖
        with conn.transaction():
            conn.execute("SELECT set_config('app.corpus_rollback','on',true)")
            with pytest.raises(psycopg.errors.RaiseException, match="CORPUS_WRITE_LOG_APPEND_ONLY"):
                with conn.transaction():
                    conn.execute("UPDATE corpus_write_log SET status='rolled_back', source='other' WHERE log_id=%s", (lid,))           # 다른 칸은 못 바꾼다
            conn.execute("UPDATE corpus_write_log SET status='rolled_back', detail='{\"reason\": \"t\"}' WHERE log_id=%s", (lid,))   # applied → rolled_back(사유와 함께)
            with pytest.raises(psycopg.errors.RaiseException, match="CORPUS_WRITE_LOG_APPEND_ONLY"):
                with conn.transaction():
                    conn.execute("UPDATE corpus_write_log SET status='applied' WHERE log_id=%s", (lid,))                               # 되돌린 것을 다시 살릴 수 없다
        assert conn.execute("SELECT status FROM corpus_write_log WHERE log_id=%s", (lid,)).fetchone()[0] == "rolled_back"
    finally:
        conn.execute("ALTER TABLE corpus_write_log DISABLE TRIGGER corpus_write_log_ro")
        conn.execute("DELETE FROM corpus_write_log WHERE log_id=%s", (lid,))
        conn.execute("ALTER TABLE corpus_write_log ENABLE TRIGGER corpus_write_log_ro")


def test_R10_DB21_CHUNK_TEXT_CHANGED_confirmed_chunk_text_cannot_change(conn):
    chunk = conn.execute("""SELECT c.chunk_id FROM doc_chunks c JOIN company_docs d USING(doc_id) WHERE d.run_id IS NULL ORDER BY c.chunk_id LIMIT 1""").fetchone()[0]
    assert "CHUNK_TEXT_CHANGED" in _err(conn, "UPDATE doc_chunks SET chunk_text=chunk_text || ' x' WHERE chunk_id=%s", (chunk,))    # 초기 코퍼스(확인된 것으로 본다)


# ------------------------------------------------------------------------------------------------ DB-52 공고 상태·날짜·레벨
def test_DB52_open_posting_status_cannot_change(seeded):
    c = seeded
    for st in ("pending_publish", "draft", "closed"):
        assert "POSTING_STATUS_TRANSITION" in _err(c, "UPDATE job_postings SET status=%s WHERE posting_code='JP-T-01'", (st,))     # open 에서 나가는 전이 없음
    assert c.execute("SELECT status FROM job_postings WHERE posting_code='JP-T-01'").fetchone()[0] == "open"


def test_DB52_posting_status_transitions_draft_pending_open_only(conn):
    conn.execute("INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,status,career_levels) VALUES('JP-T-01','t','t','BE','TKT','draft','{신입}')")
    assert "POSTING_STATUS_TRANSITION" in _err(conn, "UPDATE job_postings SET status='weird' WHERE posting_code='JP-T-01'")
    conn.execute("UPDATE job_postings SET status='pending_publish' WHERE posting_code='JP-T-01'")
    assert "POSTING_STATUS_TRANSITION" in _err(conn, "UPDATE job_postings SET status='draft' WHERE posting_code='JP-T-01'")      # 되돌아가지 않는다
    conn.execute("UPDATE job_postings SET status='open', corpus_version='1110c' WHERE posting_code='JP-T-01'")
    assert "POSTING_STATUS_TRANSITION" in _err(conn, "UPDATE job_postings SET status='pending_publish' WHERE posting_code='JP-T-01'")


def test_DB52_published_dates_and_levels_locked_and_only_test_advance_moves_dates(seeded):
    c = seeded
    _posting_dates(c)
    c.execute("SELECT set_config('app.test_advance','off',false)")                    # 앱 접속과 같은 상태(예외 없음)
    assert "POSTING_VERSION_IMMUTABLE" in _err(c, "UPDATE job_postings SET close_at=close_at - interval '1 day' WHERE posting_code='JP-T-01'")
    assert "POSTING_VERSION_IMMUTABLE" in _err(c, "UPDATE job_postings SET apply_until=apply_until + interval '1 day' WHERE posting_code='JP-T-01'")
    assert "POSTING_VERSION_IMMUTABLE" in _err(c, "UPDATE job_postings SET career_levels='{시니어}' WHERE posting_code='JP-T-01'")   # 레벨 구성
    c.execute("UPDATE job_postings SET public_title='백엔드 개발 신입 모집(오탈자 수정)' WHERE posting_code='JP-T-01'")             # 잠기지 않는 칸
    with c.transaction():                                                             # 시험 모드 날짜 넘기기의 예외(같은 트랜잭션)
        c.execute("SELECT set_config('app.test_advance','on',true)")
        c.execute("UPDATE job_postings SET close_at=close_at - interval '1 day', announce_at=announce_at - interval '1 day' WHERE posting_code='JP-T-01'")
        assert "POSTING_VERSION_IMMUTABLE" in _err(c, "UPDATE job_postings SET career_levels='{시니어}' WHERE posting_code='JP-T-01'")   # 예외는 날짜만
    assert "POSTING_VERSION_IMMUTABLE" in _err(c, "UPDATE job_postings SET close_at=close_at - interval '1 day' WHERE posting_code='JP-T-01'")   # 트랜잭션이 끝나면 다시 막힌다


def test_DB52_pending_posting_dates_can_change(conn):
    conn.execute("SELECT set_config('app.test_advance','off',false)")
    conn.execute("INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,status,career_levels) VALUES('JP-T-01','t','t','BE','TKT','pending_publish','{신입}')")
    _posting_dates(conn, 3)
    conn.execute("UPDATE job_postings SET career_levels='{주니어}' WHERE posting_code='JP-T-01'")                                  # 게시 전에는 고칠 수 있다


# ------------------------------------------------------------------------------------------------ OP-09a·DB-57 기록 표
def test_OP09a_DB57_test_clock_record_needs_test_mode_setting_and_is_append_only(seeded, admin):
    c = seeded
    c.execute("SELECT set_config('app.test_advance','off',false)")
    ins = """INSERT INTO test_clock_advances(posting_code,step,shifted_by,dates_before,dates_after,admin_account_id)
             VALUES('JP-T-01','edit_until',interval '1 day','{}','{}',%s) RETURNING advance_id"""
    assert "TEST_MODE_OFF" in _err(c, ins, (admin,))                                   # 시험 모드 예외 없이는 기록도 없다
    with c.transaction():
        c.execute("SELECT set_config('app.test_advance','on',true)")
        adv = c.execute(ins, (admin,)).fetchone()[0]
    assert c.execute("SELECT actor FROM test_clock_advances WHERE advance_id=%s", (adv,)).fetchone()[0] == "test:advance"
    assert "TEST_CLOCK_APPEND_ONLY" in _err(c, "UPDATE test_clock_advances SET step='close_at' WHERE advance_id=%s", (adv,))
    c.execute("UPDATE test_clock_advances SET job_result='{\"ok\": 1}' WHERE advance_id=%s", (adv,))                           # 결과 요약은 비어 있을 때 한 번만 채운다
    assert "TEST_CLOCK_APPEND_ONLY" in _err(c, "UPDATE test_clock_advances SET job_result='{\"ok\": 2}' WHERE advance_id=%s", (adv,))
    assert "TEST_CLOCK_APPEND_ONLY" in _err(c, "DELETE FROM test_clock_advances WHERE advance_id=%s", (adv,))


def test_OP09a_DB57_actor_must_be_test_advance(seeded, admin):
    c = seeded
    with pytest.raises(psycopg.errors.CheckViolation):
        c.execute("""INSERT INTO test_clock_advances(posting_code,step,shifted_by,dates_before,dates_after,actor,admin_account_id)
                     VALUES('JP-T-01','edit_until','1 day','{}','{}','system:auto',%s)""", (admin,))


# ------------------------------------------------------------------------------------------------ OP-09 날짜 넘기기
def test_OP09_OP09a_seven_presses_walk_the_posting_and_every_press_is_recorded(seeded, admin, mails, sig_runner):
    c = seeded
    _posting_dates(c)                                                                  # 지금 = T+1일(접수 마감 뒤)
    gaps = c.execute("SELECT screen_start_at-edit_until, close_at-screen_due_at, announce_at-apply_until FROM job_postings WHERE posting_code='JP-T-01'").fetchone()
    c.execute("SELECT set_config('app.test_advance','off',false)")                    # 서비스가 스스로 예외를 켜는지 본다
    steps, results = [], []
    for _ in range(10):
        try:
            out = TC.advance(c, "JP-T-01", admin, _daily(sig_runner))
        except TC.AdvanceRefused as e:
            assert e.code == "NOTHING_TO_ADVANCE"
            break
        steps.append(out["step"])
        results.append(out)
        assert out["shifted_by_seconds"] > 0
        col = {"final_notice": None, "retention": None}.get(out["step"], out["step"])
        if col:                                                                        # 넘긴 단계의 날짜가 지금이 된다
            assert c.execute(f"SELECT {col} <= now() FROM job_postings WHERE posting_code='JP-T-01'").fetchone()[0]
    # 수정 마감 → 1차 시작 → 1차 확정 → 전형 마감 → (불참자 보관 기한 T+38) → 발표 → 최종 안내: 버튼 7번
    assert steps == ["edit_until", "screen_start_at", "screen_due_at", "close_at", "retention", "announce_at", "final_notice"], steps
    assert c.execute("SELECT screen_start_at-edit_until, close_at-screen_due_at, announce_at-apply_until FROM job_postings WHERE posting_code='JP-T-01'").fetchone() == gaps   # 간격 유지
    rows = c.execute("SELECT step, actor, admin_account_id, job_result IS NOT NULL, dates_before <> dates_after FROM test_clock_advances WHERE posting_code='JP-T-01' ORDER BY advance_id").fetchall()
    assert [r[0] for r in rows] == steps                                               # 기록 누락 0건
    assert all(r[1] == "test:advance" and r[2] == admin and r[3] and r[4] for r in rows)
    st = c.execute("SELECT status, purged_at IS NOT NULL FROM applications WHERE application_id=%s", (c.aid,)).fetchone()
    assert st == ("no_show", True)                                                     # 면접 중이던 지원 건: 전형 마감에 불참(close 그래프 노드), 보관 기한에 삭제
    assert results[3]["job_result"]["no_show"] >= 1 and c.aid in [p["application_id"] for p in results[4]["job_result"]["retention"]["purged"]]   # 묶음 작업은 다른 공고의 건도 함께 본다
    assert c.execute("SELECT actor FROM deletion_log WHERE application_id=%s", (c.aid,)).fetchone()[0] == "system:retention"    # 삭제는 평소 보관 작업이 했다


def test_OP09a_advance_refused_while_screening_is_pending_and_nothing_moves(seeded, admin):
    c = seeded
    _posting_dates(c, -8)                                                              # 지금 = T+8: 1차 평가 시작 뒤
    add_application(c, status="submitted")                                             # 평가가 아직 없는 제출 건(1차 평가 중)
    before = c.execute(f"SELECT {', '.join(DATE_COLS)} FROM job_postings WHERE posting_code='JP-T-01'").fetchone()
    with pytest.raises(TC.AdvanceRefused) as e:
        TC.advance(c, "JP-T-01", admin, lambda conn: pytest.fail("날짜 작업이 돌면 안 된다"))
    assert e.value.code == "S0_RUNNING" and str(e.value) == "1차 평가가 끝난 뒤에 넘길 수 있습니다"
    assert c.execute(f"SELECT {', '.join(DATE_COLS)} FROM job_postings WHERE posting_code='JP-T-01'").fetchone() == before
    assert c.execute("SELECT count(*) FROM test_clock_advances WHERE posting_code='JP-T-01'").fetchone()[0] == 0


def test_OP09a_advance_refused_when_test_mode_is_off(seeded, admin, monkeypatch):
    from app import settings as S
    _posting_dates(seeded)
    monkeypatch.setitem(S.settings(), "test_mode", False)
    with pytest.raises(TC.AdvanceRefused) as e:
        TC.advance(seeded, "JP-T-01", admin, lambda conn: {})
    assert e.value.code == "TEST_MODE_OFF"


def test_UI236_NF67_advance_api_button_info_and_404_when_test_mode_off(seeded, admin, mails, monkeypatch):
    from app import settings as S
    from app.graph.runner import S2Runner
    from app.main import create_app
    from app.service.orchestrator import Orchestrator
    _posting_dates(seeded)
    runner = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    orch = Orchestrator(runner)
    cl = TestClient(create_app(orch, start_watcher=False))
    cl.__enter__()
    try:
        assert cl.post("/api/admin/login", json={"login_id": "clock.test", "password": "pw-1234"}).status_code == 200
        d = cl.get("/api/admin/job-postings/JP-T-01").json()
        assert d["test_mode"] is True and d["advance"]["step"] == "edit_until" and d["advance"]["label"] == "수정 마감"     # "다음: 수정 마감(…)"
        r = cl.post("/api/admin/job-postings/JP-T-01/advance")
        assert r.status_code == 200, r.text
        assert r.json()["step"] == "edit_until" and r.json()["next"]["step"] == "screen_start_at" and "screen_start" in r.json()["job_result"]
        assert seeded.execute("SELECT admin_account_id FROM test_clock_advances WHERE posting_code='JP-T-01'").fetchone()[0] == admin   # 누가 했는지
        page = cl.get("/admin/job-postings/JP-T-01").text
        assert "다음 날짜로 넘기기" in page and "이 공고의 남은 날짜가 모두 앞당겨집니다" in page
        monkeypatch.setitem(S.settings(), "test_mode", False)
        assert cl.post("/api/admin/job-postings/JP-T-01/advance").status_code == 404                                     # 꺼지면 API 가 없다
        assert cl.get("/api/admin/job-postings/JP-T-01").json()["advance"] is None
    finally:
        cl.__exit__(None, None, None)
        orch.close()
        runner.close()


# ------------------------------------------------------------------------------------------------ DB-80·RC-37 점검 뷰
def test_DB80_RC37_check_views_are_zero(conn):
    for v in ("v_interview_confidential_external", "v_final_confidential_external", "v_screening_confidential_external", "v_card_unknown_jdc"):
        assert conn.execute(f"SELECT count(*) FROM {v}").fetchone()[0] == 0, v
    assert conn.execute("""SELECT count(*) FROM v_search_chunks s JOIN company_docs d USING(doc_id)
                           WHERE d.run_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM doc_runs r WHERE r.run_id=d.run_id AND r.confirm_status='confirmed')""").fetchone()[0] == 0   # 확인 전 문서 노출 0건


def test_RC37_card_pointing_to_unknown_jdc_appears_in_check_view(conn):
    conn.execute("""INSERT INTO company_docs(doc_id,doc_type,title,tier,topic,disclosure,stages,source_file,raw_text)
                    VALUES('CRT-CARD-ZZ-99','criteria','시험 카드',0,NULL,'public','{2차}','x','x')""")
    try:
        conn.execute("""INSERT INTO doc_chunks(chunk_id,doc_id,ord,sec,heading,dept,related,chunk_text,embed_text,first_version)
                        VALUES('CRT-CARD-ZZ-99#s1','CRT-CARD-ZZ-99',1,'s1','시험','{BE}','{JDC-BE-01,JDC-ZZ-99}','카드','카드','1110c')""")
        assert conn.execute("SELECT jdc FROM v_card_unknown_jdc").fetchall() == [("JDC-ZZ-99",)]                         # 있는 JDC(JDC-BE-01)는 나오지 않는다
    finally:
        conn.execute("DELETE FROM doc_chunks WHERE doc_id='CRT-CARD-ZZ-99'")
        conn.execute("DELETE FROM company_docs WHERE doc_id='CRT-CARD-ZZ-99'")


# ------------------------------------------------------------------------------------------------ Studio 준비 도구의 날짜 옮기기(11-23: test_clock 경유)
def test_OP09_DB57_studio_prep_at_moves_dates_via_test_clock_and_records(seeded, admin, monkeypatch):
    """tools/studio_prep.py at 은 날짜를 직접 쓰지 않고 test_clock.shift_to 로 옮긴다: 앱과 같은 새 접속(시험 예외 설정 없음)에서도
    트랜잭션 안의 app.test_advance 로만 열리고, test_clock_advances 에 기록이 남고, 날짜 작업(signals.daily)은 돌지 않는다."""
    import sys
    import pathlib
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
    import studio_prep
    _posting_dates(seeded, -1.0)
    monkeypatch.setattr(studio_prep, "_admin", lambda c: admin)
    monkeypatch.setattr(signals, "daily", lambda *a, **k: (_ for _ in ()).throw(AssertionError("날짜 작업을 돌리면 안 된다")))
    studio_prep.at("JP-T-01", "8")
    t = seeded.execute("SELECT extract(epoch FROM now()-apply_until)/86400.0 FROM job_postings WHERE posting_code='JP-T-01'").fetchone()[0]
    assert abs(float(t) - 8.0) < 0.01
    gaps = seeded.execute("""SELECT extract(epoch FROM edit_until-apply_until)/86400, extract(epoch FROM announce_at-apply_until)/86400
                             FROM job_postings WHERE posting_code='JP-T-01'""").fetchone()
    assert [round(float(x)) for x in gaps] == [6, 42]                     # 간격 유지
    rec = seeded.execute("""SELECT step, actor, dates_after->>'mode', (dates_after->>'t_plus_days')::float, job_result->>'skipped', admin_account_id
                            FROM test_clock_advances WHERE posting_code='JP-T-01' ORDER BY advance_id DESC LIMIT 1""").fetchone()
    assert rec[0] == "screen_start_at" and rec[1] == TC.ACTOR and rec[2] == "shift_to" and rec[3] == 8.0 and rec[4] and rec[5] == admin
    studio_prep.at("JP-T-01", "-2")                                       # 뒤로도 옮긴다(아직 지난 단계 없음 → 다음 단계로 기록)
    assert seeded.execute("SELECT step FROM test_clock_advances WHERE posting_code='JP-T-01' ORDER BY advance_id DESC LIMIT 1").fetchone()[0] == "edit_until"


def test_OP09_shift_to_refused_when_test_mode_off(seeded, admin, monkeypatch):
    from app.settings import settings
    monkeypatch.setitem(settings(), "test_mode", False)
    with pytest.raises(TC.AdvanceRefused) as e:
        TC.shift_to(seeded, "JP-T-01", 7, admin)
    assert e.value.code == "TEST_MODE_OFF"


def test_UI236_advance_api_works_when_server_builds_its_own_orchestrator(seeded, admin, monkeypatch):
    """11-23 결함 재발 막기: create_app() 에 Orchestrator 를 주지 않으면(실제 서버 factory 와 같다) lifespan 에서 만들어진다.
    전에는 등록 때의 None 을 관리자 API 가 쥐고 있어 날짜 넘기기가 'NoneType has no attribute runner' 로 500 이었다.
    가짜 Orchestrator·S2Runner 로 lifespan 을 돌리고, 넘기기 API 가 TC.daily_runner 에서 lifespan 이 만든 것의 runner 를 읽는지 본다(실제 LLM 0건)."""
    import app.main as M

    class StubRunner:
        closed = False

        def close(self):
            StubRunner.closed = True

    class StubMedia:
        async def close(self):
            pass

    class StubOrch:
        made = []

        def __init__(self, runner):
            self.runner, self.media, self.rd = runner, StubMedia(), None
            StubOrch.made.append(self)

        def close(self):
            pass

    seen = []
    real = TC.daily_runner

    def spy(orch):
        real(orch)                                                         # 실제 함수가 orch.runner 를 읽는다(고치기 전에는 여기서 None 오류)
        seen.append(orch.runner)
        return lambda c: {"stub": True}                                    # 날짜 작업은 돌리지 않는다
    monkeypatch.setattr(M, "Orchestrator", StubOrch)
    monkeypatch.setattr(M, "S2Runner", StubRunner)
    monkeypatch.setattr(TC, "daily_runner", spy)
    _posting_dates(seeded)
    with TestClient(M.create_app(start_watcher=False)) as cl:
        assert len(StubOrch.made) == 1                                     # lifespan 이 스스로 만들었다
        assert cl.post("/api/admin/login", json={"login_id": "clock.test", "password": "pw-1234"}).status_code == 200
        r = cl.post("/api/admin/job-postings/JP-T-01/advance")
        assert r.status_code == 200, r.text
        assert r.json()["step"] == "edit_until" and r.json()["job_result"] == {"stub": True}
        assert seen == [StubOrch.made[0].runner]
    assert StubRunner.closed                                               # lifespan 이 만든 것은 lifespan 이 닫는다

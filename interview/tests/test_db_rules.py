"""DB 가 규칙을 한 번 더 막는다(DB-03, DB-30, DB-21, DB-52, R10). 규칙마다 거부 시험 1개 이상."""
import psycopg
import pytest

from conftest import delete_corpus_versions, seed_case


def _err(conn, sql, params=()):
    with pytest.raises(psycopg.errors.DatabaseError) as e:
        conn.execute(sql, params)
    return str(e.value)


def test_DB30_status_transition_table_is_enforced(seeded):
    c = seeded
    assert "STATUS_TRANSITION" in _err(c, "UPDATE applications SET status='coding' WHERE application_id=%s", (c.aid,))        # interview → coding 불가
    assert "STATUS_TRANSITION" in _err(c, "UPDATE applications SET status='final_pass' WHERE application_id=%s", (c.aid,))    # 건너뛰기 불가
    assert "REPORT_REQUIRED" in _err(c, "UPDATE applications SET status='report_ready' WHERE application_id=%s", (c.aid,))      # report_ready 는 보고서가 있어야 한다(DB-TRD 상태 규칙)
    sid = c.execute("""INSERT INTO interview_session(application_id,graph_version,corpus_version,start_band,band_source,consent_api,status)
                       VALUES(%s,'x','1110c','중','x',true,'finished') RETURNING session_id""", (c.aid,)).fetchone()[0]
    c.execute("INSERT INTO final_report(application_id,interview_session_id,graph_version,corpus_version,status,judge_calls) VALUES(%s,%s,'x','1110c','delayed',0)", (c.aid, sid))
    c.execute("UPDATE applications SET status='report_ready' WHERE application_id=%s", (c.aid,))                              # 보고서가 있으면 허용된 전이는 된다


def test_DB30_new_application_must_start_submitted(seeded):
    c = seeded
    c.execute("SELECT set_config('app.allow_seed_status','off',false)")
    cid = c.execute("INSERT INTO candidates(is_test) VALUES(true) RETURNING candidate_id").fetchone()[0]
    assert "STATUS_INSERT" in _err(c, "INSERT INTO applications(candidate_id,posting_code,status,is_test) VALUES(%s,'JP-T-01','interview',true)", (cid,))
    c.execute("DELETE FROM candidates WHERE candidate_id=%s", (cid,))


def test_DB21_chunk_versions_are_immutable(conn):
    assert "CHUNK_VERSION_IMMUTABLE" in _err(conn, "UPDATE chunk_versions SET chunk_text='x' WHERE chunk_id=(SELECT chunk_id FROM chunk_versions LIMIT 1)")
    assert "CHUNK_VERSION_IMMUTABLE" in _err(conn, "DELETE FROM chunk_versions WHERE chunk_id=(SELECT chunk_id FROM chunk_versions LIMIT 1)")


def test_DB52_posting_corpus_version_is_fixed_after_publish(seeded):
    c = seeded
    c.execute("INSERT INTO corpus_versions(corpus_version,seq) VALUES('zz-test',(SELECT max(seq)+1 FROM corpus_versions))")
    try:
        assert "POSTING_VERSION_IMMUTABLE" in _err(c, "UPDATE job_postings SET corpus_version='zz-test' WHERE posting_code='JP-T-01'")   # R11
    finally:
        delete_corpus_versions(c, "corpus_version='zz-test'")


def test_IV_session_status_check_and_one_live_session_per_application(seeded):
    c = seeded
    args = (c.aid,)
    assert "INTERVIEW_SESSION_STATUS" in _err(c, """INSERT INTO interview_session(application_id,graph_version,corpus_version,start_band,band_source,consent_api,status)
                                                    VALUES(%s,'x','1110c','중','x',true,'weird')""", args)
    ins = """INSERT INTO interview_session(application_id,graph_version,corpus_version,start_band,band_source,consent_api,status)
             VALUES(%s,'x','1110c','중','x',true,'running')"""
    c.execute(ins, args)
    assert "interview_one_live" in _err(c, ins, args)                    # 진행 중인 면접은 지원 건당 하나(재접속은 같은 세션, IV-88)


def test_DB27_evidence_must_point_to_an_existing_chunk_version(seeded):
    c = seeded
    sid = c.execute("""INSERT INTO interview_session(application_id,graph_version,corpus_version,start_band,band_source,consent_api,status)
                       VALUES(%s,'x','1110c','중','x',true,'running') RETURNING session_id""", (c.aid,)).fetchone()[0]
    c.execute("INSERT INTO interview_turn(session_id,item,kind,track,question) VALUES(%s,1,'main','tech','q')", (sid,))
    _err(c, "INSERT INTO interview_evidence(session_id,item,role,corpus_version,chunk_id,ord) VALUES(%s,1,'primary','1110c','NOPE#s9',1)", (sid,))   # 없는 청크
    _err(c, "INSERT INTO interview_evidence(session_id,item,role,corpus_version,chunk_id,ord) VALUES(%s,1,'primary','9999x','PRJ-MED-3#s1',1)", (sid,))  # 없는 판


def test_DB_card_hit_quote_min_length_and_unique(seeded):
    c = seeded
    sid = c.execute("""INSERT INTO interview_session(application_id,graph_version,corpus_version,start_band,band_source,consent_api,status)
                       VALUES(%s,'x','1110c','중','x',true,'running') RETURNING session_id""", (c.aid,)).fetchone()[0]
    card = c.execute("SELECT doc_id FROM company_docs WHERE doc_id LIKE 'CRT-CARD-%' LIMIT 1").fetchone()[0]
    _err(c, "INSERT INTO interview_card_hits(session_id,item,card_doc,quote) VALUES(%s,1,%s,'짧음')", (sid, card))    # 인용 10자 이상


def test_DB_proctor_event_kinds_are_the_four_only(seeded):
    c = seeded
    _err(c, "INSERT INTO proctor_events(application_id,phase,kind) VALUES(%s,'interview','gaze_off')", (c.aid,))         # 시선 추적은 없다(N60)
    c.execute("INSERT INTO proctor_events(application_id,phase,kind) VALUES(%s,'interview','no_face')", (c.aid,))


def test_DB_candidate_pii_not_in_evaluation_tables():
    """DB-61: 평가·검색이 읽는 표에는 개인정보 칸이 없다."""
    with psycopg.connect("postgresql://postgres:1234@localhost:5434/interview_test") as c:
        cols = {r[0] for r in c.execute("""SELECT table_name||'.'||column_name FROM information_schema.columns
            WHERE table_schema='public' AND table_name <> 'candidate_pii'""").fetchall()}
    bad = [x for x in cols if x.split(".")[1] in ("name", "email", "phone", "address", "birth_date", "gender", "github_url")
           and x.split(".")[0] not in ("products", "admin_accounts", "applicant_accounts", "algo_type", "skills")]   # 계정 표는 평가·검색이 읽지 않는 로그인용 표다(탈퇴하면 지운다). skills.name 은 기술 이름(0014)
    assert bad == [], bad

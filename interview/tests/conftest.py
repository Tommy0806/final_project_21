"""공용 시험 준비: 가짜 LLM 강제, 시험 지원 건 시드(공고 JP-T-01, 지원 건 interview 상태)."""
import json
import os

# 시험은 항상 시험 전용 DB·Redis 만 쓴다. 데모(interview DB, Redis 1번)를 절대 건드리지 않는다.
TEST_DB = "postgresql://postgres:1234@localhost:5434/interview_test"
os.environ["DATABASE_URL"] = TEST_DB
os.environ["REDIS_URL"] = "redis://localhost:6380/2"

# 기본 시험은 가짜 LLM(LG-63)으로 빠르게 돈다. 실제 LLM 시험은 REAL_LLM=1 로 따로 돌린다(tests/test_real_llm.py).
if os.environ.get("REAL_LLM") != "1":
    os.environ["LLM_FAKE"] = "1"
else:
    os.environ.pop("LLM_FAKE", None)

# LangSmith 추적(10단계): 계정주가 finalproject/.env 에서 추적을 켜도 일반 시험은 보내지 않는다(.env 는 이미 정한 환경변수를 덮지 않는다).
# 추적하며 돌리는 시험만 TRACE_TESTS=1 로 연다.
if os.environ.get("TRACE_TESTS") != "1":
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"

import psycopg
import pytest

DB = TEST_DB

RESUME = {
    "careers": [{"duty": "주문 처리 백엔드 API를 개발하고 대기열 지연 문제를 개선했다"}],
    "projects": [{"title": "배송 경로 추천 API", "role": "경로 계산과 주문 대기열 구현",
                  "process": "응답 지연을 Redis 대기열로 줄이고 재시도 정책을 정리했다"},
                 {"title": "결제 정산 배치", "role": "정산 배치 설계", "process": "중복 처리를 막는 멱등 키를 도입했다"}],
}


def _cleanup(c: psycopg.Connection, codes: tuple = ("JP-T-01",)) -> None:
    codes = list(codes)
    ids = [r[0] for r in c.execute("SELECT application_id FROM applications WHERE posting_code = ANY(%s)", (codes,)).fetchall()]
    for t in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):          # 그래프 체크포인트(thread_id = 지원 건)
        try:
            c.execute(f"DELETE FROM {t} WHERE thread_id = ANY(%s) OR thread_id LIKE ANY(%s)", ([str(i) for i in ids], [f"s3:{i}:%" for i in ids] + [f"{p}:{i}" for i in ids for p in ("s0", "s1", "close", "notice", "withdraw")]))
        except psycopg.errors.UndefinedTable:
            pass
    if ids:
        c.execute("SELECT set_config('app.purging','on',false)")                          # 추가만 하는 표(LLM 호출 기록 등)는 보관 배치만 지운다: 시험 정리도 같은 설정을 쓴다(0012)
        try:
            _cleanup_apps(c, ids, codes)
        finally:
            c.execute("SELECT set_config('app.purging','off',false)")
    c.execute("ALTER TABLE test_clock_advances DISABLE TRIGGER test_clock_advances_guard")   # 날짜 넘기기 기록은 쌓기만 한다(DB-57). 시험이 만든 공고를 지울 때만 트리거를 끈다
    try:
        c.execute("DELETE FROM test_clock_advances WHERE posting_code = ANY(%s)", (codes,))
    finally:
        c.execute("ALTER TABLE test_clock_advances ENABLE TRIGGER test_clock_advances_guard")
    c.execute("DELETE FROM candidate_pii WHERE candidate_id IN (SELECT candidate_id FROM candidates WHERE is_test AND candidate_id NOT IN (SELECT candidate_id FROM applications))")
    c.execute("DELETE FROM candidates WHERE is_test AND candidate_id NOT IN (SELECT candidate_id FROM applications)")
    c.execute("DELETE FROM job_postings WHERE posting_code = ANY(%s)", (codes,))


def _cleanup_apps(c: psycopg.Connection, ids: list, codes: list) -> None:
    """지원 건과 그 평가 기록(호출 쪽이 app.purging 을 켠 채로 부른다)."""
    for tbl, trg in (("screening_evaluations", "screening_evaluations_immutable"), ("screening_labels", "screening_labels_immutable"), ("screening_decisions", "screening_decisions_immutable")):
        c.execute(f"ALTER TABLE {tbl} DISABLE TRIGGER {trg}")
    try:
        c.execute("DELETE FROM screening_decisions WHERE application_id = ANY(%s)", (ids,))
        c.execute("DELETE FROM screening_similarity_opinions WHERE application_id = ANY(%s)", (ids,))
        c.execute("DELETE FROM screening_labels WHERE evaluation_id IN (SELECT evaluation_id FROM screening_evaluations WHERE application_id = ANY(%s))", (ids,))
        c.execute("DELETE FROM screening_evaluations WHERE application_id = ANY(%s)", (ids,))
    finally:
        for tbl, trg in (("screening_evaluations", "screening_evaluations_immutable"), ("screening_labels", "screening_labels_immutable"), ("screening_decisions", "screening_decisions_immutable")):
            c.execute(f"ALTER TABLE {tbl} ENABLE TRIGGER {trg}")
    for tbl in ("resume_similarity", "resume_evidence", "resume_text_units", "screening_filters", "screening_llm_call"):
        c.execute(f"DELETE FROM {tbl} WHERE application_id = ANY(%s)", (ids,))
    c.execute("ALTER TABLE final_report DISABLE TRIGGER final_report_immutable")
    c.execute("ALTER TABLE final_report_ref DISABLE TRIGGER final_report_ref_immutable")
    c.execute("ALTER TABLE final_decisions DISABLE TRIGGER final_decisions_append")
    c.execute("ALTER TABLE rank_comparison DISABLE TRIGGER rank_comparison_append")
    c.execute("ALTER TABLE llm_ranking_run DISABLE TRIGGER llm_ranking_run_append")
    c.execute("ALTER TABLE llm_ranking DISABLE TRIGGER llm_ranking_append")
    try:
        c.execute("DELETE FROM final_decisions WHERE application_id = ANY(%s)", (ids,))
        c.execute("DELETE FROM rank_request WHERE application_id = ANY(%s)", (ids,))
        c.execute("DELETE FROM llm_ranking WHERE posting_code = ANY(%s)", (codes,))
        c.execute("DELETE FROM llm_ranking_run WHERE posting_code = ANY(%s)", (codes,))
        c.execute("DELETE FROM rank_comparison WHERE posting_code = ANY(%s)", (codes,))
        c.execute("DELETE FROM final_report_ref WHERE report_id IN (SELECT report_id FROM final_report WHERE application_id = ANY(%s))", (ids,))
        c.execute("DELETE FROM final_report_llm_call WHERE application_id = ANY(%s)", (ids,))
        c.execute("DELETE FROM final_report WHERE application_id = ANY(%s)", (ids,))
    finally:
        c.execute("ALTER TABLE final_report ENABLE TRIGGER final_report_immutable")
        c.execute("ALTER TABLE final_report_ref ENABLE TRIGGER final_report_ref_immutable")
        c.execute("ALTER TABLE final_decisions ENABLE TRIGGER final_decisions_append")
        c.execute("ALTER TABLE rank_comparison ENABLE TRIGGER rank_comparison_append")
        c.execute("ALTER TABLE llm_ranking_run ENABLE TRIGGER llm_ranking_run_append")
        c.execute("ALTER TABLE llm_ranking ENABLE TRIGGER llm_ranking_append")
    sess = [r[0] for r in c.execute("SELECT session_id FROM interview_session WHERE application_id = ANY(%s)", (ids,)).fetchall()]
    if sess:
        for t in ("affect_note", "interview_affect_trait", "interview_affect_pad", "interview_affect_value", "interview_affect", "interview_affect_run",
                  "interview_card_hits", "interview_context_eval", "interview_eval", "interview_evidence", "interview_turn",
                  "interview_llm_call", "interview_result"):
            c.execute(f"DELETE FROM {t} WHERE session_id = ANY(%s)", (sess,))
        c.execute("DELETE FROM proctor_events WHERE application_id = ANY(%s)", (ids,))
        c.execute("DELETE FROM interview_session WHERE session_id = ANY(%s)", (sess,))
    for t in ("device_check", "handoff", "resumes", "applicant_consents", "proctor_events", "admin_notifications", "applicant_notice", "exam_heartbeat"):
        c.execute(f"DELETE FROM {t} WHERE application_id = ANY(%s)", (ids,))
    c.execute("DELETE FROM coding_grading_jobs WHERE submission_id IN (SELECT s.submission_id FROM coding_submission s JOIN coding_attempt a USING(attempt_id) JOIN coding_session cs USING(session_id) WHERE cs.application_id = ANY(%s))", (ids,))
    c.execute("DELETE FROM coding_submission WHERE attempt_id IN (SELECT a.attempt_id FROM coding_attempt a JOIN coding_session cs USING(session_id) WHERE cs.application_id = ANY(%s))", (ids,))
    c.execute("DELETE FROM coding_review WHERE attempt_id IN (SELECT a.attempt_id FROM coding_attempt a JOIN coding_session cs USING(session_id) WHERE cs.application_id = ANY(%s))", (ids,))
    c.execute("DELETE FROM coding_attempt WHERE session_id IN (SELECT session_id FROM coding_session WHERE application_id = ANY(%s))", (ids,))
    gen = [r[0] for r in c.execute("SELECT problem_id FROM coding_problem WHERE (meta->>'generated_for')::bigint = ANY(%s)", (ids,)).fetchall()] if ids else []
    c.execute("DELETE FROM coding_llm_call WHERE application_id = ANY(%s)", (ids,))     # app.purging 아래(위 _cleanup)
    if gen:
        c.execute("DELETE FROM coding_case WHERE problem_id = ANY(%s)", (gen,))
        c.execute("DELETE FROM coding_wrong_code WHERE problem_id = ANY(%s)", (gen,))
        c.execute("DELETE FROM coding_problem WHERE problem_id = ANY(%s)", (gen,))
    c.execute("DELETE FROM coding_result WHERE session_id IN (SELECT session_id FROM coding_session WHERE application_id = ANY(%s))", (ids,))
    c.execute("DELETE FROM coding_session WHERE application_id = ANY(%s)", (ids,))
    delete_deletion_log(c, "application_id = ANY(%s)", (ids,))
    c.execute("DELETE FROM applications WHERE application_id = ANY(%s)", (ids,))


def posting_unlocked(c: psycopg.Connection, sql: str, params: tuple = ()) -> None:
    """시험 준비 전용: 게시한 공고의 잠긴 칸(직군·제품·모집 인원·레벨, DB-52·0014)을 바꾸는 문장 하나를 잠금 트리거를 잠깐 끄고 돌린다(test_s0 와 같은 방식)."""
    c.execute("ALTER TABLE job_postings DISABLE TRIGGER posting_ver_guard")
    try:
        c.execute(sql, params)
    finally:
        c.execute("ALTER TABLE job_postings ENABLE TRIGGER posting_ver_guard")


def delete_corpus_versions(c: psycopg.Connection, where: str, params: tuple = ()) -> None:
    """코퍼스 판은 쌓기만 한다(0012). 시험이 만든 판은 운영의 되돌리기와 같은 설정(app.corpus_rollback, 한 트랜잭션)으로 지운다."""
    with c.transaction():
        c.execute("SELECT set_config('app.corpus_rollback','on',true)")
        c.execute(f"DELETE FROM corpus_versions WHERE {where}", params)


def delete_deletion_log(c: psycopg.Connection, where: str, params: tuple) -> None:
    """삭제 기록은 예외 없이 쌓기만 한다(0012). 시험이 만든 행을 지울 때만 트리거를 잠시 끈다."""
    c.execute("ALTER TABLE deletion_log DISABLE TRIGGER deletion_log_ro")
    try:
        c.execute(f"DELETE FROM deletion_log WHERE {where}", params)
    finally:
        c.execute("ALTER TABLE deletion_log ENABLE TRIGGER deletion_log_ro")


@pytest.fixture(scope="session", autouse=True)
def skills_seed():
    """시험 DB 에 표준 기술 사전 씨앗(finalproject/seed/skills.json)이 없으면 넣는다(tools/load_seed.py 와 같은 함수, 다시 돌려도 행이 늘지 않는다)."""
    import pathlib
    import sys
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
    import load_seed
    with psycopg.connect(DB, autocommit=True) as c:
        if c.execute("SELECT to_regclass('public.skills') IS NOT NULL").fetchone()[0] and not c.execute("SELECT count(*) FROM skills").fetchone()[0]:
            load_seed.load(c, json.loads(load_seed.resolve("seed/skills.json").read_text(encoding="utf-8")))


@pytest.fixture()
def conn():
    with psycopg.connect(DB, autocommit=True) as c:
        # 시험은 시간이 흐른 것처럼 공고 날짜를 옮긴다. 게시한 공고의 날짜는 시험 모드의 날짜 예외(app.test_advance, DB-52·OP-09a)로만 옮길 수 있어
        # 시험 접속에서 그 예외를 켠다. 앱이 여는 접속에는 이 설정이 없다(앱 경로는 그대로 막힌다). DB-52 시험은 이 설정을 끄고 확인한다.
        c.execute("SELECT set_config('app.test_advance','on',false)")
        _cleanup(c)
        yield c
        _cleanup(c)


@pytest.fixture()
def seeded(conn):
    return seed_case(conn)


@pytest.fixture()
def sig_runner():
    """신호·보고서 시험용: 운영과 같은 그래프 묶음(PostgresSaver 하나). 보고서·발표일 확정·안내 발송은 그래프로만 돈다(R2)."""
    from app.graph.runner import S2Runner
    r = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    yield r
    r.close()


def seed_case(conn, status='interview', consent=True):
    """공고(코퍼스 1110c 고정) + 시험 지원자 + 이력서 + 코딩 결과(band) + handoff. 지원 건은 interview 상태."""
    conn.execute("""INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,status,career_levels,corpus_version)
                    VALUES('JP-T-01','백엔드 개발자','백엔드 개발 신입 모집','BE','TKT','open','{신입}','1110c')""")
    cid = conn.execute("INSERT INTO candidates(is_test) VALUES(true) RETURNING candidate_id").fetchone()[0]
    conn.execute("INSERT INTO candidate_pii(candidate_id,name,email,phone) VALUES(%s,'홍길동','hong@example.com','010-1234-5678')", (cid,))
    conn.execute("SELECT set_config('app.allow_seed_status','on',false)")
    aid = conn.execute("INSERT INTO applications(candidate_id,posting_code,status,is_test) VALUES(%s,'JP-T-01',%s,true) RETURNING application_id",
                       (cid, status)).fetchone()[0]
    conn.execute("INSERT INTO resumes(application_id,extracted,source) VALUES(%s,%s,'fixture')", (aid, json.dumps(RESUME, ensure_ascii=False)))
    sid = conn.execute("INSERT INTO coding_session(application_id) VALUES(%s) RETURNING session_id", (aid,)).fetchone()[0]
    conn.execute("INSERT INTO coding_result(session_id,interview_band,weakness_summary,band_source) VALUES(%s,'중',%s,'rule')",
                 (sid, json.dumps({"weak_tags": ["동시성", "대기열"]}, ensure_ascii=False)))
    conn.execute("INSERT INTO handoff(application_id,check_in_list,weak_value) VALUES(%s,%s,'OWN')",
                 (aid, json.dumps(["배송 경로 추천 API에서 직접 구현한 부분"], ensure_ascii=False)))
    if consent:
        conn.execute("INSERT INTO applicant_consents(application_id,kind,agreed) VALUES(%s,'external_ai',true)", (aid,))
    conn.aid = aid
    return conn


def add_application(conn, status="interview"):
    """같은 공고(JP-T-01)에 지원 건을 하나 더 만든다. 이력서·코딩 결과·handoff·동의까지 갖춘다."""
    cid = conn.execute("INSERT INTO candidates(is_test) VALUES(true) RETURNING candidate_id").fetchone()[0]
    conn.execute("INSERT INTO candidate_pii(candidate_id,name,email,phone) VALUES(%s,'김철수','kim@example.com','010-9999-8888')", (cid,))
    conn.execute("SELECT set_config('app.allow_seed_status','on',false)")
    aid = conn.execute("INSERT INTO applications(candidate_id,posting_code,status,is_test) VALUES(%s,'JP-T-01',%s,true) RETURNING application_id",
                       (cid, status)).fetchone()[0]
    conn.execute("INSERT INTO resumes(application_id,extracted,source) VALUES(%s,%s,'fixture')", (aid, json.dumps(RESUME, ensure_ascii=False)))
    sid = conn.execute("INSERT INTO coding_session(application_id) VALUES(%s) RETURNING session_id", (aid,)).fetchone()[0]
    conn.execute("INSERT INTO coding_result(session_id,interview_band,weakness_summary,band_source) VALUES(%s,'중',%s,'rule')",
                 (sid, json.dumps({"weak_tags": ["동시성", "대기열"]}, ensure_ascii=False)))
    conn.execute("INSERT INTO handoff(application_id,check_in_list,weak_value) VALUES(%s,%s,'OWN')",
                 (aid, json.dumps(["배송 경로 추천 API에서 직접 구현한 부분"], ensure_ascii=False)))
    conn.execute("INSERT INTO applicant_consents(application_id,kind,agreed) VALUES(%s,'external_ai',true)", (aid,))
    return aid

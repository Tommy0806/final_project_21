"""시험 DB 를 같이 쓰는 다른 시험(JP-T-01 정리)과 부딪치지 않게, 측정·골든 기록은 따로 공고 코드로 시드한다.
conftest.seed_case 와 같은 행을 만든다(공고 코드만 다르다). 후보·지원 건을 한 트랜잭션으로 넣어 다른 정리(지원 건 없는 시험 후보 삭제)에 걸리지 않게 한다."""
import json

import conftest

CODE = "JP-T-GD"


def cleanup(c):
    conftest._cleanup(c, (CODE,))


def seed(c, family=("BE", "TKT"), title="백엔드 개발 신입 모집"):
    with c.transaction():
        c.execute("""INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,status,career_levels,corpus_version)
                     VALUES(%s,'백엔드 개발자',%s,%s,%s,'open','{신입}','1110c')""", (CODE, title, family[0], family[1]))
        cid = c.execute("INSERT INTO candidates(is_test) VALUES(true) RETURNING candidate_id").fetchone()[0]
        c.execute("INSERT INTO candidate_pii(candidate_id,name,email,phone) VALUES(%s,'홍길동','hong@example.com','010-1234-5678')", (cid,))
        c.execute("SELECT set_config('app.allow_seed_status','on',true)")
        aid = c.execute("INSERT INTO applications(candidate_id,posting_code,status,is_test) VALUES(%s,%s,'interview',true) RETURNING application_id",
                        (cid, CODE)).fetchone()[0]
        c.execute("INSERT INTO resumes(application_id,extracted,source) VALUES(%s,%s,'fixture')", (aid, json.dumps(conftest.RESUME, ensure_ascii=False)))
        sid = c.execute("INSERT INTO coding_session(application_id) VALUES(%s) RETURNING session_id", (aid,)).fetchone()[0]
        c.execute("INSERT INTO coding_result(session_id,interview_band,weakness_summary,band_source) VALUES(%s,'중',%s,'rule')",
                  (sid, json.dumps({"weak_tags": ["동시성", "대기열"]}, ensure_ascii=False)))
        c.execute("INSERT INTO handoff(application_id,check_in_list,weak_value) VALUES(%s,%s,'OWN')",
                  (aid, json.dumps(["배송 경로 추천 API에서 직접 구현한 부분"], ensure_ascii=False)))
        c.execute("INSERT INTO applicant_consents(application_id,kind,agreed) VALUES(%s,'external_ai',true)", (aid,))
    c.aid = aid
    return aid

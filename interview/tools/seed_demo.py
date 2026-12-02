"""데모·시험 데이터 시드: 관리자 계정 하나, 가상 지원자(fixtures/json)의 지원 건을 '화상 대기(coding)' 상태로 만든다.
사용: python tools/seed_demo.py [지원자코드 ...]   (기본 N15 T01)
정식 S0·S1 이 아직 없으므로 handoff 와 코딩 결과(난이도·약점 요약)는 고정 시험 값이다. 정식 단계가 들어오면 이 파일은 지운다."""
import json
import os
import pathlib
import sys

import psycopg

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from app.api.auth import hash_password  # noqa: E402
from app.settings import ROOT, settings  # noqa: E402
from app.skills import link as skill_link  # noqa: E402

FIX = ROOT.parent / "fixtures" / "json"
FAMILY = {"BE": "백엔드 개발자", "FE": "프론트엔드 개발자", "AI": "AI 엔지니어", "DATA": "데이터 엔지니어", "EMB": "임베디드 개발자"}


def main(codes: list[str]) -> None:
    url = os.environ["DATABASE_URL"]
    pw = os.environ.get("ADMIN_SEED_PASSWORD", "admin-1234")
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("""INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES('kim.hr',%s,'김담당')
                     ON CONFLICT(login_id) DO UPDATE SET password_hash=EXCLUDED.password_hash""", (hash_password(pw),))
        c.execute("SELECT set_config('app.allow_seed_status','on',false)")
        if settings()["test_mode"]:                                                  # 게시한 공고의 날짜는 시험 모드의 날짜 예외(app.test_advance)로만 옮긴다(DB-52). 이 시드의 날짜 옮기기는 test_clock_advances 에 남지 않는다
            c.execute("SELECT set_config('app.test_advance','on',false)")
        for code in codes:
            d = json.loads((FIX / f"{code}.json").read_text(encoding="utf-8"))
            fam = d["posting_code"].split("-")[1]
            c.execute("""INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,status,career_levels,corpus_version)
                         VALUES(%s,%s,%s,%s,'TKT','open','{신입}','1110c') ON CONFLICT DO NOTHING""",
                      (d["posting_code"], FAMILY.get(fam, fam), f"{FAMILY.get(fam, fam)} 신입 모집", fam))
            # 날짜 7개(접수 마감 T 기준 간격). T = 15일 전 이라서 지금이 응시 기간(T+14 ~ T+35) 안이다
            c.execute("""UPDATE job_postings SET apply_until=now()-interval '15 days', edit_until=now()-interval '9 days',
                           screen_start_at=now()-interval '8 days', screen_due_at=now()-interval '1 day', exam_from=now()-interval '1 day',
                           close_at=now()+interval '20 days', announce_at=now()+interval '27 days' WHERE posting_code=%s""", (d["posting_code"],))
            cid = c.execute("INSERT INTO candidates(is_test) VALUES(true) RETURNING candidate_id").fetchone()[0]
            p = d["pii"]
            c.execute("INSERT INTO candidate_pii(candidate_id,name,gender,phone,email,address,github_url) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                      (cid, p["name"], p.get("gender"), p.get("phone"), p.get("email"), p.get("address"), p.get("github_url")))
            aid = c.execute("INSERT INTO applications(candidate_id,posting_code,status,is_test) VALUES(%s,%s,'coding',true) RETURNING application_id",
                            (cid, d["posting_code"])).fetchone()[0]
            rid = c.execute("INSERT INTO resumes(application_id,headline,extracted,source,file_name) VALUES(%s,%s,%s,'fixture',%s) RETURNING resume_id",
                            (aid, d.get("headline"), json.dumps({k: v for k, v in d.items() if k != "pii"}, ensure_ascii=False), d.get("file_name"))).fetchone()[0]
            skill_link.write_resume_skills(c, rid, d.get("skills"))                  # 기술내역 → 표준 기술(APP-36)
            sid = c.execute("INSERT INTO coding_session(application_id) VALUES(%s) RETURNING session_id", (aid,)).fetchone()[0]
            c.execute("INSERT INTO coding_result(session_id,interview_band,weakness_summary,band_source) VALUES(%s,'중',%s,'seed')",
                      (sid, json.dumps({"weak_tags": ["동시성", "대기열", "캐시 일관성"]}, ensure_ascii=False)))
            checks = [f"{pr['title']}에서 직접 맡은 부분: {pr.get('role', '')}" for pr in (d.get("projects") or [])[:3]]
            c.execute("INSERT INTO handoff(application_id,check_in_list,weak_value,is_synthetic) VALUES(%s,%s,'OWN',true)",
                      (aid, json.dumps(checks, ensure_ascii=False)))
            print(f"지원 {aid}: {code} · {d['posting_code']} · {p['name']}(가상)")
    print(f"관리자: kim.hr / {pw}")


if __name__ == "__main__":
    main(sys.argv[1:] or ["N15", "T01"])

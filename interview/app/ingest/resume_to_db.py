"""PDF 에서 읽은 지원서를 DB 로 보낸다(필수요청사항: 이력서 PDF → 자동으로 DB).
- 인적사항은 candidate_pii 에만 둔다. 평가·검색이 읽는 resumes.extracted 에는 넣지 않는다(DB-61).
- 새 지원 건은 submitted 로만 들어온다(상태 트리거). 시험 모드에서만 화상 대기(coding)로 시드할 수 있다.
- S0·S1 이 아직 없으므로 시험 모드에서는 화상이 읽는 두 칸(handoff, coding_result)을 고정 시험 값으로 채운다(정식 단계가 들어오면 지운다)."""
from __future__ import annotations

import json

import psycopg

from app.skills import link as skill_link


class IngestError(ValueError):
    pass


def ingest(conn: psycopg.Connection, parsed: dict, *, posting_code: str | None = None, is_test: bool = False,
           seed_status: str | None = None) -> int:
    code = posting_code or parsed.get("posting_code")
    if not code:
        raise IngestError("지원 공고 코드를 찾을 수 없습니다")
    if not conn.execute("SELECT 1 FROM job_postings WHERE posting_code=%s", (code,)).fetchone():
        raise IngestError(f"공고가 없습니다: {code}")
    p = parsed["pii"]
    if not p.get("name"):
        raise IngestError("성명을 읽을 수 없습니다")
    cid = conn.execute("INSERT INTO candidates(is_test) VALUES(%s) RETURNING candidate_id", (is_test,)).fetchone()[0]
    conn.execute("INSERT INTO candidate_pii(candidate_id,name,gender,birth_date,phone,email,address,github_url) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
                 (cid, p["name"], p.get("gender"), p.get("birth_date"), p.get("phone"), p.get("email"), p.get("address"), p.get("github_url")))
    if seed_status:
        if not is_test:
            raise IngestError("시험 지원자만 상태를 시드할 수 있습니다")
        conn.execute("SELECT set_config('app.allow_seed_status','on',false)")
    aid = conn.execute("INSERT INTO applications(candidate_id,posting_code,status,is_test) VALUES(%s,%s,%s,%s) RETURNING application_id",
                       (cid, code, seed_status or "submitted", is_test)).fetchone()[0]
    body = {k: v for k, v in parsed.items() if k != "pii"}          # 평가 표에는 인적사항을 두지 않는다
    rid = conn.execute("INSERT INTO resumes(application_id,headline,extracted,source,file_name,file_sha256) VALUES(%s,%s,%s,'pdf',%s,%s) RETURNING resume_id",
                       (aid, parsed.get("headline"), json.dumps(body, ensure_ascii=False), parsed.get("file_name"), parsed.get("file_sha256"))).fetchone()[0]
    skill_link.write_resume_skills(conn, rid, body.get("skills"))           # 기술내역 → 표준 기술(APP-36)
    return aid


def seed_s2_inputs(conn: psycopg.Connection, aid: int, parsed: dict) -> None:
    """시험 전용: 정식 S0·S1 이 없는 동안 화상이 읽는 입력(handoff, coding_result)을 고정 값으로 채운다."""
    sid = conn.execute("INSERT INTO coding_session(application_id) VALUES(%s) RETURNING session_id", (aid,)).fetchone()[0]
    conn.execute("INSERT INTO coding_result(session_id,interview_band,weakness_summary,band_source) VALUES(%s,'중',%s,'seed')",
                 (sid, json.dumps({"weak_tags": ["동시성", "대기열", "캐시 일관성"]}, ensure_ascii=False)))
    checks = [f"{pr['title']}에서 직접 맡은 부분: {pr.get('role', '')}" for pr in (parsed.get("projects") or [])[:3]]
    conn.execute("INSERT INTO handoff(application_id,check_in_list,weak_value,is_synthetic) VALUES(%s,%s,'OWN',true)",
                 (aid, json.dumps(checks, ensure_ascii=False)))

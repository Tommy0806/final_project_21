"""보관 기한(DB-TRD 6절, LG-44): 그래프 밖 배치. retain_until 채우기 + 기한이 지난 건 삭제 + deletion_log.
- 삭제는 개인정보·이력서·사진·제출 글·점수 기록·체크포인트·실시간 키를 지우고 통계에 필요한 익명 행(applications)만 남긴다.
- LLM 호출은 없다. 여러 번 돌려도 결과가 같다(이미 지운 건은 다시 지우지 않는다).
- 기준값은 설정(R8)."""
from __future__ import annotations

import os

import psycopg

from app.settings import settings

ACTOR = "system:retention"
SESSION_CHILDREN = ["affect_note", "interview_affect_trait", "interview_affect_pad", "interview_affect_value", "interview_affect",
                    "interview_affect_run", "interview_card_hits", "interview_context_eval", "interview_eval", "interview_evidence",
                    "interview_llm_call", "interview_result", "interview_turn"]


def cfg() -> dict:
    return settings()["retention"]


# ------------------------------------------------------------------ retain_until 채우기(안내 발송 시각이 기준)
def fill_retain_until(conn: psycopg.Connection) -> int:
    """끝 상태마다 보관 기한을 채운다. 안내가 모두 나가지 않은 건은 채우지 않는다(삭제 보류, DB-TRD 6절). 이미 채운 건은 건드리지 않는다."""
    c = cfg()
    n = 0

    def fill(sql: str, params: tuple = ()) -> None:
        nonlocal n
        n += conn.execute(sql, params).rowcount

    # 안내가 끝나야 기한이 시작되는 상태: 모든 채널이 sent 여야 한다
    for status, kind, end, days in (("screen_rejected", "screen_fail", "screen_fail", c["fail_days"]),
                                    ("final_fail", "final_fail", "final_fail", c["fail_days"]),
                                    ("final_pass", "final_pass", "final_pass", c["pass_days"])):
        fill("""UPDATE applications a SET retain_until=s.last_sent + make_interval(days => %s), end_status=%s
                FROM (SELECT application_id, max(sent_at) AS last_sent FROM applicant_notice WHERE kind=%s
                      GROUP BY application_id HAVING count(*)=2 AND bool_and(status IN ('sent','skipped'))) s
                WHERE a.application_id=s.application_id AND a.status=%s AND a.retain_until IS NULL AND a.purged_at IS NULL""",
             (days, end, kind, status))
    fill("""UPDATE applications a SET retain_until=p.close_at + make_interval(days => %s), end_status='no_show'
            FROM job_postings p WHERE p.posting_code=a.posting_code AND a.status='no_show' AND a.retain_until IS NULL AND a.purged_at IS NULL""",
         (c["fail_days"],))
    fill("""UPDATE applications a SET end_status='withdrawn',
              retain_until=CASE WHEN a.withdrawn_stage='pre_screen' THEN p.screen_due_at + make_interval(days => %s)
                                ELSE coalesce(a.withdrawn_at, now()) + make_interval(days => %s) END
            FROM job_postings p WHERE p.posting_code=a.posting_code AND a.status='withdrawn' AND a.retain_until IS NULL AND a.purged_at IS NULL""",
         (c["fail_days"], c["withdraw_days"]))
    return n


# ------------------------------------------------------------------ 삭제
def purge_application(conn: psycopg.Connection, application_id: int, rd=None) -> dict:
    """한 건을 지운다(한 트랜잭션). deletion_log 에는 번호·종류·개수만 적고 이름·연락처는 적지 않는다(DB-74)."""
    app = conn.execute("SELECT posting_code, status, end_status, retain_until, candidate_id, purged_at FROM applications WHERE application_id=%s FOR UPDATE",
                       (application_id,)).fetchone()
    if app is None or app[5] is not None:
        return {"skipped": True}
    posting, status, end_status, retain_until, cand, _ = app
    kinds: list[str] = []
    rows = files = 0

    def delete(sql: str, params: tuple, kind: str) -> int:
        nonlocal rows
        n = conn.execute(sql, params).rowcount
        rows += n
        if n and kind not in kinds:
            kinds.append(kind)
        return n

    with conn.transaction():
        sids = [r[0] for r in conn.execute("SELECT session_id FROM interview_session WHERE application_id=%s", (application_id,)).fetchall()]
        csids = [r[0] for r in conn.execute("SELECT session_id FROM coding_session WHERE application_id=%s", (application_id,)).fetchall()]
        # S3 기록(R10: 평소에는 고칠 수 없다. 이 배치만 같은 트랜잭션 안에서 app.purging 을 켜고 지운다, LG-44)
        conn.execute("SELECT set_config('app.purging','on',true)")
        delete("DELETE FROM final_decisions WHERE application_id=%s", (application_id,), "report")
        delete("DELETE FROM rank_request WHERE application_id=%s", (application_id,), "report")
        delete("DELETE FROM final_report_ref WHERE report_id IN (SELECT report_id FROM final_report WHERE application_id=%s)", (application_id,), "report")
        delete("DELETE FROM final_report_llm_call WHERE application_id=%s", (application_id,), "report")
        delete("DELETE FROM final_report WHERE application_id=%s", (application_id,), "report")
        for t in SESSION_CHILDREN:
            if sids:
                delete(f"DELETE FROM {t} WHERE session_id = ANY(%s)", (sids,), "interview" if not t.startswith("affect") else "interview")
        delete("DELETE FROM proctor_events WHERE application_id=%s", (application_id,), "interview")
        delete("DELETE FROM interview_session WHERE application_id=%s", (application_id,), "interview")
        if csids:
            delete("DELETE FROM coding_grading_jobs WHERE submission_id IN (SELECT s.submission_id FROM coding_submission s JOIN coding_attempt a USING(attempt_id) WHERE a.session_id = ANY(%s))", (csids,), "coding")
            delete("DELETE FROM coding_submission WHERE attempt_id IN (SELECT attempt_id FROM coding_attempt WHERE session_id = ANY(%s))", (csids,), "coding")
            delete("DELETE FROM coding_review WHERE attempt_id IN (SELECT attempt_id FROM coding_attempt WHERE session_id = ANY(%s))", (csids,), "coding")
            gen = [r[0] for r in conn.execute("SELECT DISTINCT a.problem_id FROM coding_attempt a JOIN coding_problem p USING(problem_id, version) WHERE a.session_id = ANY(%s) AND p.meta ? 'generated_for'", (csids,)).fetchall()]
            delete("DELETE FROM coding_attempt WHERE session_id = ANY(%s)", (csids,), "coding")
            if gen:                                                          # 지원 건 하나를 위해 즉석에서 만든 3번 문제도 함께 지운다(풀의 문제는 지우지 않는다)
                delete("DELETE FROM coding_case WHERE problem_id = ANY(%s)", (gen,), "coding")
                delete("DELETE FROM coding_wrong_code WHERE problem_id = ANY(%s)", (gen,), "coding")
                delete("DELETE FROM coding_problem WHERE problem_id = ANY(%s)", (gen,), "coding")
            delete("DELETE FROM coding_result WHERE session_id = ANY(%s)", (csids,), "coding")
        delete("DELETE FROM coding_llm_call WHERE application_id=%s", (application_id,), "coding")
        delete("DELETE FROM coding_session WHERE application_id=%s", (application_id,), "coding")
        # S0 1차 서류 기록(쌓기만 하는 표는 app.purging 아래에서 이 배치만 지운다)
        for tbl in ("screening_decisions", "screening_similarity_opinions"):
            delete(f"DELETE FROM {tbl} WHERE application_id=%s", (application_id,), "screening")
        delete("DELETE FROM screening_labels WHERE evaluation_id IN (SELECT evaluation_id FROM screening_evaluations WHERE application_id=%s)", (application_id,), "screening")
        delete("DELETE FROM screening_evaluations WHERE application_id=%s", (application_id,), "screening")
        for tbl in ("resume_similarity", "resume_evidence", "resume_text_units", "screening_filters", "screening_llm_call"):
            delete(f"DELETE FROM {tbl} WHERE application_id=%s", (application_id,), "screening")
        delete("DELETE FROM handoff WHERE application_id=%s", (application_id,), "screening")
        delete("DELETE FROM resume_revisions WHERE application_id=%s", (application_id,), "revisions")       # 개정 사본(app.purging 아래에서만 지운다)
        delete("DELETE FROM validation_log WHERE application_id=%s", (application_id,), "resume")
        delete("DELETE FROM resume_skill_items WHERE resume_skill_id IN (SELECT k.resume_skill_id FROM resume_skills k JOIN resumes r USING(resume_id) WHERE r.application_id=%s)", (application_id,), "resume")
        delete("DELETE FROM resume_skills WHERE resume_id IN (SELECT resume_id FROM resumes WHERE application_id=%s)", (application_id,), "resume")   # 기술내역 연결(APP-36)
        delete("DELETE FROM resumes WHERE application_id=%s", (application_id,), "resume")
        for t in ("device_check", "exam_heartbeat", "applicant_consents", "admin_notifications", "applicant_notice"):
            delete(f"DELETE FROM {t} WHERE application_id=%s", (application_id,), "interview" if t != "applicant_notice" else "report")
        # 체크포인트(LG-44): thread_id = application_id
        cp = 0
        for t in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            cp += conn.execute(f"DELETE FROM {t} WHERE thread_id=%s OR thread_id LIKE %s", (str(application_id), f"s3:{application_id}:%")).rowcount   # S2 thread + S3 thread(LG-44)
            cp += conn.execute(f"DELETE FROM {t} WHERE thread_id = ANY(%s)", ([f"s0:{application_id}", f"s1:{application_id}", f"close:{application_id}",
                                                                               f"notice:{application_id}", f"withdraw:{application_id}"],)).rowcount   # S0·S1·전형 마감·안내·철회 thread
        rows += cp
        if cp:
            kinds.append("checkpoint")
        # 개인정보와 사진. 같은 사람의 다른 지원 건이 살아 있으면 개인정보는 남긴다
        from app.applications.service import UPLOADS                       # 원본 PDF: 1차 합격자의 것만 남긴다. 그 밖은 기한에 지운다(APP-46)
        pdf = UPLOADS / f"{application_id}.pdf"
        if pdf.is_file():
            pdf.unlink()
            files += 1
            kinds.append("pdf")
        others = conn.execute("SELECT count(*) FROM applications WHERE candidate_id=%s AND application_id<>%s AND purged_at IS NULL", (cand, application_id)).fetchone()[0]
        if not others:
            photo = conn.execute("SELECT photo_path FROM candidate_pii WHERE candidate_id=%s", (cand,)).fetchone()
            if photo and photo[0] and os.path.isfile(photo[0]):
                os.remove(photo[0])
                files += 1
                kinds.append("photo")
            if delete("DELETE FROM candidate_pii WHERE candidate_id=%s", (cand,), "account"):
                pass
        conn.execute("UPDATE applications SET purged_at=now(), end_status=coalesce(end_status,%s) WHERE application_id=%s", (status, application_id))
        conn.execute("""INSERT INTO deletion_log(application_id,posting_code,end_status,retain_until,deleted_kinds,file_count,row_count,actor)
                        VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""", (application_id, posting, end_status or status, retain_until, kinds, files, rows, ACTOR))
    if rd is not None:                                                         # 실시간 키(Redis)도 지운다
        for pat in (f"*:{application_id}", f"*:{application_id}:*"):
            for k in rd.scan_iter(pat):
                rd.delete(k)
        rd.delete(f"identity:{application_id}")
    return {"application_id": application_id, "kinds": kinds, "rows": rows, "files": files}


def run(conn: psycopg.Connection, rd=None) -> dict:
    """매일 도는 작업: 기한 채우기 → 기한 지난 건 삭제."""
    filled = fill_retain_until(conn)
    drafts = purge_drafts(conn)
    done = [purge_application(conn, r[0], rd) for r in conn.execute("SELECT application_id FROM v_retention_due ORDER BY application_id").fetchall()]
    return {"filled": filled, "drafts": drafts, "purged": [d for d in done if not d.get("skipped")]}


def purge_drafts(conn: psycopg.Connection) -> int:
    """제출하지 않은 초안: 접수 마감 + draft_retain_days 가 지나면 초안과 올린 파일을 지운다(APP-21, 보관 규칙 6절). 마감 때 자동 제출하지 않는다."""
    from app.applications.service import PHOTOS, UPLOADS
    days = settings()["application"]["draft_retain_days"]
    rows = conn.execute("""SELECT d.draft_id, d.photo_path FROM application_drafts d JOIN job_postings p USING(posting_code)
                           WHERE p.apply_until IS NOT NULL AND now() >= p.apply_until + make_interval(days => %s)""", (days,)).fetchall()
    for did, photo in rows:
        for f in (UPLOADS / f"draft-{did}.pdf", __import__("pathlib").Path(photo) if photo else None):
            if f and f.is_file():
                f.unlink()
        conn.execute("DELETE FROM application_drafts WHERE draft_id=%s", (did,))
    return len(rows)

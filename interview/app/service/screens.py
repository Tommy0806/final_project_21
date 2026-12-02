"""화면용 읽기 뷰(LG-17: 화면은 DB 의 기록만 읽는다). 지원자 화면 CAN-007·008, 관리자 화면 ADM-025·030·034·035.
- 지원자 화면에는 공고 코드 대신 제목을 보인다(UI-05). 날짜는 서버 시각으로 판정한다(UI-06).
- 점수·AI 결론·불합격 사유는 지원자에게 보이지 않는다.
- 다른 단계(D·S0·S1·S3)가 아직 없어서 비어 있는 칸은 비어 있다고 그대로 보인다. 지어내지 않는다."""
from __future__ import annotations

import datetime as dt
import json

import psycopg
import psycopg.rows

from app.applications.service import ACTIVE_NOT
from app.s3 import resume_source
from app.service import notices
from app.settings import settings

STAGE = {  # 지원 현황의 상태 이름(지원자용)
    "submitted": ("접수 완료", "gray"), "screen_passed": ("1차 합격", "green"), "screen_rejected": ("1차 불합격", "red"),
    "coding_waiting": ("1차 합격 · 응시 가능", "green"), "coding": ("1차 합격 · 응시 가능", "green"), "interview": ("응시 중", "blue"),
    "report_ready": ("응시 완료 · 결과 대기", "blue"), "final_pass": ("최종 합격", "green"), "final_fail": ("최종 불합격", "red"),
    "no_show": ("불참", "gray"), "withdrawn": ("지원 철회", "gray"),
}
ADMIN_STATUS = {"submitted": "접수", "screen_passed": "1차 합격", "screen_rejected": "서류 불합격", "coding_waiting": "코딩 대기", "coding": "화상 대기",
                "interview": "화상 면접 중", "report_ready": "평가 완료(결과 대기)", "final_pass": "최종 합격", "final_fail": "최종 불합격",
                "no_show": "불참", "withdrawn": "철회"}


def _d(x: dt.datetime | None) -> str | None:
    return x.isoformat() if x else None


def _md(x: dt.datetime | None) -> str:
    return f"{x.month}월 {x.day}일" if x else "—"


def _timeline(p: dict) -> list[dict]:
    return [{"key": "apply", "label": "접수 마감", "date": _d(p["apply_until"])}, {"key": "edit", "label": "수정 마감", "date": _d(p["edit_until"])},
            {"key": "screen", "label": "1차 결과", "date": _d(p["screen_due_at"])},
            {"key": "exam", "label": "응시 기간", "date": _d(p["exam_from"]), "to": _d(p["close_at"])},
            {"key": "announce", "label": "최종 발표", "date": _d(p["announce_at"])}]


def _now(conn) -> dt.datetime:
    return conn.execute("SELECT now()").fetchone()[0]   # 서버 시각으로 판정한다(UI-06)


def _posting(conn, aid: int) -> dict | None:
    cur = conn.cursor(row_factory=psycopg.rows.dict_row)
    return cur.execute(
        """SELECT a.application_id,a.status,a.submitted_at,a.revision,a.candidate_id,a.is_test,p.posting_code,p.title,p.public_title,p.job_family,
                  p.career_levels,p.apply_until,p.edit_until,p.screen_due_at,p.exam_from,p.close_at,p.announce_at,p.public_id
           FROM applications a JOIN job_postings p USING(posting_code) WHERE a.application_id=%s""", (aid,)).fetchone()


def next_action(p: dict, now: dt.datetime) -> dict:
    """"다음 할 일" 상자. 상황별 문구는 화면 정의서 CAN-007 표를 따른다."""
    st, aid = p["status"], p["application_id"]
    ex_from, close = p["exam_from"], p["close_at"]
    if st == "coding_waiting":                                                       # 1차 합격 → 코딩 테스트(3문항) → 화상면접
        if ex_from and now < ex_from:
            return {"title": "다음 할 일: 2차 응시 (코딩 테스트 + AI 화상면접)", "sub": f"응시 기간은 {_md(ex_from)}부터입니다", "button": None}
        if close and now > close:
            return {"title": "응시 기간이 끝났습니다", "sub": "미응시는 불참으로 처리됩니다", "button": None}
        left = f" · {max((close - now).days, 0)}일 남음" if close else ""
        return {"title": "다음 할 일: 2차 응시 (코딩 테스트 + AI 화상면접)", "sub": f"{_md(close)}까지{left} · 한 번 시작하면 다시 시작할 수 없습니다 · 끝나면 AI 화상면접이 이어집니다",
                "button": {"label": "응시하기", "href": f"/interview/{aid}/guide"}}
    if st in ("coding", "coding_waiting"):
        if ex_from and now < ex_from:
            return {"title": "다음 할 일: 2차 응시 (AI 화상면접)", "sub": f"응시 기간은 {_md(ex_from)}부터입니다", "button": None}
        if close and now > close:
            return {"title": "응시 기간이 끝났습니다", "sub": "미응시는 불참으로 처리됩니다", "button": None}
        left = f" · {max((close - now).days, 0)}일 남음" if close else ""
        return {"title": "다음 할 일: 2차 응시 (AI 화상면접)", "sub": f"{_md(close)}까지{left} · 한 번 시작하면 다시 시작할 수 없습니다",
                "button": {"label": "응시하기", "href": f"/interview/{aid}/guide"}}
    if st == "interview":
        return {"title": "AI 화상면접을 진행 중입니다", "sub": "끊겨도 같은 문항에서 이어서 할 수 있습니다", "button": {"label": "이어서 응시하기", "href": f"/interview/{aid}/ready"}}
    if st == "report_ready":
        return {"title": "응시를 마쳤습니다", "sub": f"최종 결과는 {_md(p['announce_at'] + dt.timedelta(days=1) if p['announce_at'] else None)}(발표일 다음 날)에 안내합니다", "button": None}
    if st == "submitted":
        if p["edit_until"] and now < p["edit_until"]:
            return {"title": "지원서가 접수되었습니다", "sub": f"{_md(p['edit_until'])}까지 지원서를 고칠 수 있습니다", "button": None}
        return {"title": "서류 심사 중", "sub": f"1차 결과는 {_md(p['screen_due_at'])}에 안내합니다", "button": None}
    if st in ("final_pass", "final_fail"):
        return {"title": "최종 결과", "sub": "합격 여부만 안내합니다. 점수와 사유는 보이지 않습니다", "button": None}
    return {"title": STAGE.get(st, (st, ""))[0], "sub": "자료는 보관 기한이 지나면 삭제됩니다", "button": None}


def my_applications_for_account(conn: psycopg.Connection, account_id: int) -> list[dict]:
    ids = [r[0] for r in conn.execute("SELECT application_id FROM applications WHERE account_id=%s ORDER BY application_id DESC", (account_id,)).fetchall()]
    return _cards(conn, ids)


def my_applications(conn: psycopg.Connection, aid: int) -> list[dict]:
    me = _posting(conn, aid)
    if not me:
        return []
    cur = conn.cursor(row_factory=psycopg.rows.dict_row)
    ids = [r["application_id"] for r in cur.execute("SELECT application_id FROM applications WHERE candidate_id=%s ORDER BY application_id DESC", (me["candidate_id"],)).fetchall()]
    return _cards(conn, ids)


def _cards(conn: psycopg.Connection, ids: list[int]) -> list[dict]:
    now, out = _now(conn), []
    for i in ids:
        p = _posting(conn, i)
        label, tone = STAGE.get(p["status"], (p["status"], "gray"))
        out.append({"application_id": i, "title": p["public_title"], "submitted_at": _d(p["submitted_at"]), "revision": p["revision"],
                    "status_label": label, "tone": tone, "timeline": _timeline(p), "next": next_action(p, now),
                    "result_url": (f"/me/results/{p['public_id']}" if p.get("public_id") and p["status"] != "submitted" else None),
                    "can_edit": bool(p["edit_until"] and now < p["edit_until"] and p["status"] == "submitted"), "edit_until": _d(p["edit_until"]),
                    "is_test": p["is_test"], "active": p["status"] not in ACTIVE_NOT,
                    "coding_done": p["status"] in ("coding", "interview", "report_ready", "final_pass", "final_fail"),                    # "코딩 결과 보기"(UI-159b)
                    "purge_on_withdraw": _withdraw_purge_on(p, now) if p["status"] not in ACTIVE_NOT else None})            # 철회 확인 창의 "자료는 ○월 ○일에 삭제됩니다"(UI-114)                                     # 진행 중인 지원이 있으면 다른 공고에 지원할 수 없다(UI-104)
    return out


def _withdraw_purge_on(p: dict, now: dt.datetime) -> str | None:
    """지금 철회하면 자료가 지워지는 날: 1차 평가 전이면 1차 확정일 + fail_days, 코딩·화상 단계면 철회일 + withdraw_days(retention.fill_retain_until 과 같은 규칙)."""
    r = settings()["retention"]
    if p["status"] == "submitted":
        return _d(p["screen_due_at"] + dt.timedelta(days=r["fail_days"])) if p["screen_due_at"] else None
    return _d(now + dt.timedelta(days=r["withdraw_days"]))


def my_notifications(conn: psycopg.Connection, aid: int) -> dict:
    if not aid:
        return {"items": [], "stored": True}
    """사이트 알림. 알림 저장 표가 아직 없어서 상태에서 계산한 것이다(저장되지 않는다). 메일과 같은 내용이어야 하지만 메일은 아직 없다."""
    p = _posting(conn, aid)
    items = []
    if p:
        edit_note = notices.site_text("submitted_edit_note", edit_until=_md(p["edit_until"])) if p["edit_until"] else ""     # 문구는 템플릿 파일(OP-15)
        items.append({"text": notices.site_text("submitted", edit_note=edit_note), "at": _d(p["submitted_at"]), "new": False})
        if p["status"] in ("coding", "coding_waiting", "interview", "report_ready", "final_pass", "final_fail"):
            rng = notices.site_text("screen_passed_range_note", exam_from=_md(p["exam_from"]), close_at=_md(p["close_at"])) if p["exam_from"] else ""
            items.insert(0, {"text": notices.site_text("screen_passed", range_note=rng), "at": _d(p["screen_due_at"]) or _d(p["submitted_at"]), "new": p["status"] in ("coding", "coding_waiting"),
                             "href": f"/me/results/{p['public_id']}"})
    for n in conn.execute("""SELECT kind, body, sent_at, read_at FROM applicant_notice WHERE application_id=%s AND channel='site' AND status='sent' ORDER BY sent_at DESC""", (aid,)).fetchall():
        href = f"/me/results/{p['public_id']}" if p and n[0] in ("screen_fail", "exam_invite") else "/me/applications"       # 누르면 해당 화면으로(UI-134): 1차 결과 · 최종 결과는 이 화면
        items.insert(0, {"text": n[1], "at": _d(n[2]), "new": n[3] is None, "kind": n[0], "href": href})       # 저장된 사이트 알림(메일과 같은 문구)
    return {"items": items, "stored": True}


def mark_notifications_read(conn: psycopg.Connection, aid: int) -> int:
    return conn.execute("UPDATE applicant_notice SET read_at=now() WHERE application_id=%s AND channel='site' AND read_at IS NULL", (aid,)).rowcount


PASSED_STATUS = ("coding_waiting", "coding", "interview", "report_ready", "final_pass", "final_fail", "no_show", "screen_passed")


def my_document_result(conn: psycopg.Connection, public_id: str, account_id: int | None, aid: int | None) -> dict | None:
    """CAN-006 1차 서류 결과. 점수·AI 근거·불합격 사유는 돌려주지 않는다. 1차 확정일(screen_due_at) 전에는 '서류 심사 중'이다.
    돌려주는 값: {state: pending|pass|fail, title, ...}. 지원 건이 없으면 None."""
    cur = conn.cursor(row_factory=psycopg.rows.dict_row)
    where, args = ("a.account_id=%s", account_id) if account_id else ("a.application_id=%s", aid)
    a = cur.execute(f"""SELECT a.application_id, a.status, a.retain_until, a.end_status, p.public_title, p.screen_due_at, p.exam_from, p.close_at, p.announce_at
                        FROM applications a JOIN job_postings p USING(posting_code) WHERE p.public_id=%s AND {where} AND a.purged_at IS NULL ORDER BY a.application_id DESC LIMIT 1""", (public_id, args)).fetchone()
    if not a:
        return None
    now = _now(conn)
    base = {"title": a["public_title"], "application_id": a["application_id"], "result_at": _d(a["screen_due_at"]), "exam_from": _d(a["exam_from"]), "close_at": _d(a["close_at"]), "announce_at": _d(a["announce_at"])}
    confirmed = bool(a["screen_due_at"] and now >= a["screen_due_at"])
    if not confirmed or a["status"] in ("submitted", "withdrawn"):
        return {**base, "state": "pending", "message": "서류 심사 중입니다" if not confirmed else "결과를 정리하고 있습니다"}
    if a["status"] in PASSED_STATUS:
        return {**base, "state": "pass", "prep": ["Chrome 브라우저", "카메라", "마이크", "조용한 곳"], "ready_now": bool(a["exam_from"] and now >= a["exam_from"] and (not a["close_at"] or now <= a["close_at"]))}
    if a["status"] == "screen_rejected":
        return {**base, "state": "fail", "delete_on": _d(a["retain_until"])}
    return {**base, "state": "pending", "message": "결과를 정리하고 있습니다"}


def guide_info(conn: psycopg.Connection, aid: int) -> dict:
    p = _posting(conn, aid)
    now = _now(conn)
    st = p["status"]
    eligible = st in ("coding", "coding_waiting", "interview", "report_ready")
    in_window = bool((not p["exam_from"] or now >= p["exam_from"]) and (not p["close_at"] or now <= p["close_at"]))
    ended = bool(p["close_at"] and now > p["close_at"])
    before = bool(p["exam_from"] and now < p["exam_from"])
    ann = p["announce_at"]
    started = bool(conn.execute("SELECT 1 FROM coding_session WHERE application_id=%s AND deadline_at IS NOT NULL AND status='active'", (aid,)).fetchone())
    return {"phase": "coding" if st == "coding_waiting" else "interview", "coding_started": started, "title": p["public_title"], "status": st, "eligible": eligible, "exam_from": _d(p["exam_from"]), "close_at": _d(p["close_at"]),
            "days_left": max((p["close_at"] - now).days, 0) if p["close_at"] and not ended else None,
            "before_window": before, "ended": ended, "can_start": eligible and in_window and st in ("coding", "coding_waiting", "interview"),
            "continue": st == "interview", "announce_at": _d(ann), "message": "결과는 발표일 다음 날 알림과 메일로 안내합니다"}


# ----------------------------------------------------------------------------- 관리자
def result_header(conn: psycopg.Connection, aid: int) -> dict | None:
    p = _posting(conn, aid)
    if not p:
        return None
    pii = conn.execute("SELECT name FROM candidate_pii WHERE candidate_id=%s", (p["candidate_id"],)).fetchone()
    return {"application_id": aid, "name": pii[0] if pii else None, "posting_code": p["posting_code"], "posting_title": p["title"],
            "family": p["job_family"], "levels": p["career_levels"], "is_test": p["is_test"], "status": p["status"],
            "status_label": ADMIN_STATUS.get(p["status"], p["status"]), "announce_at": _d(p["announce_at"])}


def _age(b: dt.date | None) -> int | None:
    return (dt.date.today().year - b.year) if b else None


def admin_applicants(conn: psycopg.Connection, posting: str | None, status: str | None) -> dict:
    cur = conn.cursor(row_factory=psycopg.rows.dict_row)
    rows = cur.execute(
        """SELECT a.application_id,a.status,a.is_test,a.posting_code,pii.name,pii.gender,pii.birth_date,
                  EXISTS(SELECT 1 FROM coding_result cr JOIN coding_session cs USING(session_id) WHERE cs.application_id=a.application_id) AS has_coding,
                  (SELECT r.tech_score FROM interview_result r JOIN interview_session s USING(session_id) WHERE s.application_id=a.application_id ORDER BY s.session_id DESC LIMIT 1) AS tech_score,
                  (SELECT s.status FROM interview_session s WHERE s.application_id=a.application_id ORDER BY s.session_id DESC LIMIT 1) AS iv_status,
                  (SELECT e.conclusion FROM screening_evaluations e WHERE e.application_id=a.application_id ORDER BY e.evaluation_id DESC LIMIT 1) AS ai_first,
                  EXISTS(SELECT 1 FROM screening_evaluations e WHERE e.application_id=a.application_id) AS evaluated, a.purged_at, a.retain_until
           FROM applications a LEFT JOIN candidate_pii pii USING(candidate_id)
           WHERE (%s::text IS NULL OR a.posting_code=%s) AND (%s::text IS NULL OR a.status=%s) ORDER BY a.application_id DESC""",
        (posting, posting, status, status)).fetchall()
    postings = [r["posting_code"] for r in cur.execute("SELECT DISTINCT posting_code FROM applications ORDER BY 1").fetchall()]
    items = [{"application_id": r["application_id"], "name": r["name"] if not r["purged_at"] else None, "is_test": r["is_test"], "gender": r["gender"], "age": _age(r["birth_date"]),
              "status": r["status"], "status_label": ("삭제됨" if r["purged_at"] else ADMIN_STATUS.get(r["status"], r["status"])), "posting_code": r["posting_code"],
              "purged": r["purged_at"] is not None, "retain_until": _d(r["retain_until"]),
              "ai_first": (CONCL_LABEL.get(r["ai_first"], "빈칸") if r["evaluated"] else None),                     # 1차 평가 전에는 칸이 비어 있다(평가 결과 칸 없음)
              "coding": "기록 있음" if r["has_coding"] else "—",
              "interview": ("평가 완료" if r["iv_status"] == "finished" else "진행 중" if r["iv_status"] else "—"),
              "tech_score": float(r["tech_score"]) if r["tech_score"] is not None else None} for r in rows]
    n = len(items)
    return {"items": items, "postings": postings, "count": n, "test_count": sum(1 for i in items if i["is_test"]),
            "gender": {"남": sum(1 for i in items if i["gender"] == "남"), "여": sum(1 for i in items if i["gender"] == "여")},
            "ages": [min(a, max(a, 0)) for a in (i["age"] for i in items) if a is not None]}


def admin_applicant(conn: psycopg.Connection, aid: int) -> dict | None:
    cur = conn.cursor(row_factory=psycopg.rows.dict_row)
    a = cur.execute("""SELECT a.application_id,a.status,a.is_test,a.posting_code,a.submitted_at,a.revision,pii.* FROM applications a
                       LEFT JOIN candidate_pii pii USING(candidate_id) WHERE a.application_id=%s""", (aid,)).fetchone()
    if not a:
        return None
    st = cur.execute("SELECT purged_at, retain_until, end_status FROM applications WHERE application_id=%s", (aid,)).fetchone()
    revs = cur.execute("SELECT revision, source, file_name, loaded_at, headline FROM resumes WHERE application_id=%s ORDER BY revision DESC", (aid,)).fetchall()
    forms = cur.execute("SELECT revision, form, saved_by, created_at FROM resume_revisions WHERE application_id=%s ORDER BY revision DESC", (aid,)).fetchall()   # 개정 사본(APP-41)
    sp = cur.execute("SELECT sparse, sparse_reason FROM screening_filters WHERE application_id=%s AND rule='sparse_check' ORDER BY checked_at DESC LIMIT 1", (aid,)).fetchone()
    warn = cur.execute("SELECT DISTINCT field, code FROM validation_log WHERE application_id=%s AND level='warn' ORDER BY field", (aid,)).fetchall()
    ex = cur.execute("SELECT extracted FROM resumes WHERE application_id=%s ORDER BY revision DESC LIMIT 1", (aid,)).fetchone()
    body = (ex or {}).get("extracted") or {}
    body = body if isinstance(body, dict) else json.loads(body)
    return {"application_id": aid, "status_label": ADMIN_STATUS.get(a["status"], a["status"]), "is_test": a["is_test"], "posting_code": a["posting_code"],
            "pii": {"name": a["name"], "gender": a["gender"], "birth_date": str(a["birth_date"]) if a["birth_date"] else None, "age": _age(a["birth_date"]),
                    "phone": a["phone"], "email": a["email"], "address": a["address"], "github_url": a["github_url"]},
            "revisions": [{"revision": r["revision"], "source": r["source"], "file_name": r["file_name"], "loaded_at": _d(r["loaded_at"])} for r in revs],
            "resume": {k: body.get(k) for k in ("headline", "educations", "awards", "careers", "certs", "trainings", "skills", "projects", "essays")},
            "warnings": body.get("warnings") or [],
            "revision_forms": [{"revision": f["revision"], "saved_by": f["saved_by"], "saved_at": _d(f["created_at"]),
                                "resume": {k: (f["form"] or {}).get(k) for k in ("headline", "educations", "awards", "careers", "certs", "trainings", "skills", "projects", "essays")}} for f in forms],
            "sparse": ({"sparse": bool(sp["sparse"]), "reason": sp["sparse_reason"]} if sp else None),                # 기재 부족 알림(평가 입력에는 넣지 않는다, R6)
            "repeat_warnings": [{"field": w["field"], "code": w["code"], "message": WARN_TEXT.get(w["code"], w["code"])} for w in warn],   # 반복 내용 등 경고(제출은 막지 않았다)
            "original_pdf": (f"/api/admin/applications/{aid}/pdf" if _pdf_path(aid).is_file() else None),
            "purged": bool(st and st["purged_at"]), "retain_until": _d(st["retain_until"]) if st else None, "end_status": st["end_status"] if st else None}


CONCL_LABEL = {"recommend": "추천", "not_recommend": "비추천", "hold": "빈칸", None: "빈칸"}                            # S0 board 와 같은 이름(참고 값)
WARN_TEXT = {"TEXT_LOW_QUALITY": "반복된 내용이 있습니다. 확인해 주세요"}                                              # validate.py 의 경고 코드(제출은 막지 않는다)


def _pdf_path(aid: int):
    from app.applications.service import UPLOADS
    return UPLOADS / f"{aid}.pdf"


def interview_setting(posting_code: str) -> dict:
    """면접 기준값을 보여 준다. 바꿀 수 없다(UI-235). 값은 설정 파일에서 읽는다(R8)."""
    c = settings()
    s2 = c["s2"]
    return {"posting_code": posting_code, "locked": True,
            "questions": {"total": s2["total_items"], "technical": s2["tech_items"], "max_tail_depth": s2["max_tail_depth"], "retry_per_topic": s2["retry_per_topic"]},
            "time": {"think_nontech": s2["think_seconds"]["nontech"], "think_tech": s2["think_seconds"]["tech"], "answer": s2["answer_seconds"],
                     "silent_nontech": s2["silent_seconds_nontech"]},
            "branch": {"pass": s2["pass_score"], "fail": s2["fail_score"], "near_line": s2["near_line"], "ce_min": s2["ce_min"], "nli": s2["nli"]},
            "limits": {"agent_calls_per_item": c["agent"]["calls_per_item"], "agent_calls_total": c["agent"]["calls_total"],
                       "item_seconds": c["agent"]["item_seconds"], "nudges": c["agent"]["nudges"]},
            "models": {"external": c["llm"]["external"], "internal": c["llm"]["internal"], "stt": c["stt"]["model"], "tts": c["tts"]["provider"],
                       "embed": c["corpus"]["embed_model"], "face": c["face"]["model"]},
            "rule": "기밀(tier 1·2) 문서가 들어간 질문의 생성·채점은 사내 모델만 한다. 외부 모델에는 가린 글만 보낸다."}


def summary(conn: psycopg.Connection, aid: int, interview: dict) -> dict:
    """종합 결과 화면(ADM-035): 1차 서류(AI 결론·담당자 결정), 코딩 3번 환산 점수, 화상 기술 점수, S3 보고서. 종합 점수는 없다(R3)."""
    cur = conn.cursor(row_factory=psycopg.rows.dict_row)
    cr = cur.execute("""SELECT cr.q3_scaled, cr.q3_grade, g.min_q3, cr.interview_band, cr.band_source, cr.weakness_summary FROM coding_result cr
                        JOIN coding_session cs USING(session_id) LEFT JOIN gate_coding_by_grade g ON g.grade=cr.q3_grade
                        WHERE cs.application_id=%s ORDER BY cr.created_at DESC LIMIT 1""", (aid,)).fetchone()
    cards = (interview or {}).get("cards") or {}
    table = (interview or {}).get("table") or []
    need = []
    thr = settings()["s2"]["pass_score"]
    if cards.get("tech_score") is not None and cards["tech_score"] < thr:
        need.append(f"화상 기술 점수가 기준({thr})에 {round(thr - cards['tech_score'], 1)}점 모자랍니다.")
    near = [t["item"] for t in table if "기준선 근처" in t.get("flags", [])]
    if near:
        need.append(f"화상 {' · '.join(str(i) for i in near)}번이 기준선 근처(65~74점)입니다. 같은 답변도 판에 따라 꼬리 질문 여부가 바뀔 수 있는 구간입니다.")
    for t in table:
        for f in t.get("flags", []):
            if f.startswith("인용 확인 실패"):
                need.append(f"{t['item']}번의 {f}건은 인용이 답변 원문에 없어 이 평가에서 뺐습니다.")
    if cards.get("unevaluated"):
        need.append(f"평가에 실패한 문항이 {cards['unevaluated']}개 있어 기술 점수는 '확정 아님'입니다.")
    if cards.get("no_answer"):
        need.append(f"무응답 문항이 {cards['no_answer']}개 있습니다.")
    s3 = s3_report(conn, aid)
    if s3:                                                                      # S3 보고서가 있으면 그 확인 필요를 앞에 둔다
        need = [c["text"] for c in s3["checks"]] + need
    last = conn.execute("""SELECT decision, reason, decided_at FROM final_decisions WHERE application_id=%s AND actor IS NULL ORDER BY decided_at DESC, decision_id DESC LIMIT 1""",
                        (aid,)).fetchone()
    ev = conn.execute("SELECT conclusion FROM screening_evaluations WHERE application_id=%s ORDER BY evaluation_id DESC LIMIT 1", (aid,)).fetchone()
    dec = conn.execute("SELECT decision FROM screening_decisions WHERE application_id=%s ORDER BY decided_at DESC, decision_id DESC LIMIT 1", (aid,)).fetchone()
    posting = conn.execute("SELECT posting_code FROM applications WHERE application_id=%s", (aid,)).fetchone()
    screening = {"evaluated": ev is not None, "ai": CONCL_LABEL.get(ev[0], "빈칸") if ev else None,                          # AI 결론은 참고 값
                 "decision": {"pass": "합격", "fail": "불합격", "hold": "보류"}.get(dec[0]) if dec else None,
                 "href": f"/admin/documents?posting={posting[0]}" if posting else "/admin/documents"}
    return {"screening": screening,
            "coding": {"q3_scaled": float(cr["q3_scaled"]) if cr and cr["q3_scaled"] is not None else None, "band": cr["interview_band"] if cr else None,
                       "weakness": cr["weakness_summary"] if cr else None, "q3_grade": cr["q3_grade"] if cr else None,
                       "grade_label": settings()["coding"]["grade_labels"].get(cr["q3_grade"]) if cr and cr["q3_grade"] else None,   # 실버 1 ~ 골드 2(L1~L5)
                       "gate": float(cr["min_q3"]) if cr and cr["min_q3"] is not None else None,                                 # 등급별 추천 기준(참고 값, R8)
                       "met": (float(cr["q3_scaled"]) >= float(cr["min_q3"])) if cr and cr["q3_scaled"] is not None and cr["min_q3"] is not None else None},
            "interview": {"tech_score": cards.get("tech_score"), "provisional": cards.get("provisional"), "threshold": thr,
                          "met": (cards.get("recommend") or {}).get("met")},
            "need_check": need, "ai_recommendation": (s3 or {}).get("conclusion_view"),
            "ai_note": "AI 의견 없음" + (" · 보고서 지연(수치·문항표·확인 필요만 보입니다)" if s3 and s3["status"] == "delayed" else " · 종합 평가 전") if not (s3 and s3["conclusion_view"]) else None,
            "s3": s3,
            "overall": (interview or {}).get("summary"), "reference": (interview or {}).get("reference"),
            "decision": ({"decision": last[0], "reason": last[1], "at": last[2].isoformat()} if last else None),
            "no_total_note": "종합 점수는 없습니다. 코딩 3번 점수와 화상 기술 점수를 합치거나 가중하지 않습니다."}


CONCL_LABEL = {"recommend": "추천", "extra_interview": "추가 면접", "not_recommend": "비추천", "hold": "자동 보류"}


def s3_report(conn: psycopg.Connection, aid: int) -> dict | None:
    """S3 보고서(뷰로만 읽는다, S3-03). 감정 칸이 없다."""
    cur = conn.cursor(row_factory=psycopg.rows.dict_row)
    r = cur.execute("""SELECT * FROM v_final_report_display WHERE application_id=%s ORDER BY created_at DESC, report_id DESC LIMIT 1""", (aid,)).fetchone()
    if not r:
        return None
    j = r["judge"] if isinstance(r["judge"], dict) else json.loads(r["judge"] or "null")
    checks = r["checks"] if isinstance(r["checks"], list) else json.loads(r["checks"] or "[]")
    view = None
    if r["conclusion"]:
        view = {"label": CONCL_LABEL[r["conclusion"]], "value": r["conclusion"], "reason": r["conclusion_reason"],
                "followups": (j or {}).get("followup_questions") or [] if r["conclusion"] == "extra_interview" else []}
    elif r["auto_hold"] is not None and r["conclusion_reason"]:
        view = None
    return {"report_id": r["report_id"], "status": r["status"], "conclusion": r["conclusion"], "auto_hold": r["auto_hold"], "conclusion_view": view,
            "hold_reason": r["conclusion_reason"] if r["auto_hold"] else None, "checks": checks, "judge": j,
            "q3_scaled": float(r["q3_scaled"]) if r["q3_scaled"] is not None else None, "q3_grade": r["q3_grade"],
            "tech_score": float(r["tech_score"]) if r["tech_score"] is not None else None, "gate_pass": bool(r["gate_pass"]),
            "position": r["position"], "rank_source": r["rank_source"], "preliminary": bool(r["preliminary"]), "preliminary_reason": r["preliminary_reason"],
            "resume_sources": resume_source.for_report(conn, r["report_id"]),          # S3-24·UI-277: 이력서 대조 근거의 원문(관리자 화면 전용)
            "created_at": r["created_at"].isoformat()}


def results_list(conn: psycopg.Connection) -> list[dict]:
    cur = conn.cursor(row_factory=psycopg.rows.dict_row)
    rows = cur.execute(
        """SELECT a.application_id,a.status,a.is_test,a.posting_code,pii.name,
                  (SELECT r.tech_score FROM interview_result r JOIN interview_session s USING(session_id) WHERE s.application_id=a.application_id ORDER BY s.session_id DESC LIMIT 1) AS tech_score,
                  (SELECT r.provisional FROM interview_result r JOIN interview_session s USING(session_id) WHERE s.application_id=a.application_id ORDER BY s.session_id DESC LIMIT 1) AS prov
           FROM applications a LEFT JOIN candidate_pii pii USING(candidate_id)
           WHERE EXISTS(SELECT 1 FROM interview_session s WHERE s.application_id=a.application_id) ORDER BY a.application_id DESC""").fetchall()
    return [{"application_id": r["application_id"], "name": r["name"], "posting_code": r["posting_code"], "is_test": r["is_test"],
             "status_label": ADMIN_STATUS.get(r["status"], r["status"]), "tech_score": float(r["tech_score"]) if r["tech_score"] is not None else None,
             "provisional": bool(r["prov"])} for r in rows]

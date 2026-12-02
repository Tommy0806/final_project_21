"""지원서(CAN-005, APP-10~46): 초안 → PDF 올리기·추출 → 확인·수정 → 제출 → 마감 전 수정(개정 사본 쌓기) → 잠금 → 철회.
- 초안은 지원 건이 아니다. 마감 때 자동 제출하지 않는다(APP-21). 제출하면 서버가 다시 검사하고 이력서 표에 적재한다(APP-40).
- 인적사항은 candidate_pii 에만, 나머지는 resumes.extracted(평가가 읽는 확정값)에 둔다. 추출값은 초안에 따로 보관한다(APP-18).
- 웹 양식과 PDF 로 낸 지원서는 같은 표·같은 행 구조를 만든다(APP-20). 수정 마감 판정은 서버 시각이다(APP-42).
- PDF 추출은 외부 서비스를 쓰지 않는다(글자 층 + 서버 안 OCR + 규칙 파서). 인적사항은 규칙 파서만 읽고 LLM 은 읽지 않는다(APP-13)."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib

import psycopg

from app.applications import validate as V
from app.ingest import pdf_parse
from app.skills import link as skill_link
from app.settings import ROOT, settings

UPLOADS = ROOT / "data" / "uploads"
PHOTOS = ROOT / "data" / "photos"
ACTIVE_NOT = ("screen_rejected", "withdrawn", "no_show", "final_pass", "final_fail")
FAMILY_NAME = {"BE": "백엔드", "AI": "AI", "FE": "프론트엔드", "EMB": "임베디드", "DATA": "데이터"}      # 지원자 화면에 보이는 직무 이름
EMPTY_FORM = {"pii": {}, "educations": [], "awards": [], "careers": [], "certs": [], "trainings": [], "skills": [], "projects": [],
              "essays": {"지원동기": "", "기술수행경험": "", "입사후포부": "", "성격장단점": ""}, "headline": None}


class AppError(RuntimeError):
    def __init__(self, code: str, message: str | None = None, status: int = 409):
        super().__init__(message or V.MESSAGES.get(code, code))
        self.code, self.status = code, status


class ValidationFailed(AppError):
    def __init__(self, errors: list[dict]):
        super().__init__("VALIDATION_FAILED", "입력을 확인해 주세요.", 422)
        self.errors = errors


# ------------------------------------------------------------------ 공고
def postings(conn: psycopg.Connection) -> list[dict]:
    """지원자용 공고 목록. 응답에 공고 코드(JP-…)는 없다. 공개 식별자(id)만 있다(N64·DOC-98)."""
    rows = conn.execute("""SELECT public_id, public_title, career_levels, job_family, apply_until, edit_until, apply_until IS NULL OR now() <= apply_until,
                                  headcount, exam_from, close_at, announce_at,
                                  CASE WHEN published_at IS NOT NULL AND published_at > now() THEN 'upcoming'
                                       WHEN apply_until IS NULL OR now() <= apply_until THEN 'open'
                                       WHEN announce_at IS NOT NULL AND now() > announce_at THEN 'past'
                                       ELSE 'screening' END,
                                  CASE WHEN apply_until IS NOT NULL AND now() <= apply_until THEN ceil(extract(epoch FROM (apply_until - now())) / 86400)::int END
                           FROM job_postings WHERE status='open' ORDER BY apply_until NULLS LAST, posting_code""").fetchall()
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    return [{"id": r[0], "title": r[1], "levels": list(r[2]), "family": r[3], "family_name": FAMILY_NAME.get(r[3], r[3]), "headcount": r[7], "apply_until": iso(r[4]), "open": bool(r[6]),
             "phase": r[11], "days_left": r[12], "edit_until": iso(r[5]), "exam_from": iso(r[8]), "close_at": iso(r[9]), "announce_at": iso(r[10])} for r in rows]       # 공고 구분은 날짜로 코드가 정한다(UI-102). 공고 코드는 내보내지 않는다


def resolve(conn: psycopg.Connection, ident: str) -> str:
    """공개 식별자(또는 내부 코드)를 내부 공고 코드로 바꾼다. 응답에는 쓰지 않는다."""
    r = conn.execute("SELECT posting_code FROM job_postings WHERE public_id=%s OR posting_code=%s", (ident, ident)).fetchone()
    if not r:
        raise AppError("POSTING_NOT_FOUND", "공고를 찾을 수 없습니다", 404)
    return r[0]


def public_of(conn: psycopg.Connection, code: str) -> str:
    return conn.execute("SELECT public_id FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0]


def posting(conn: psycopg.Connection, code: str) -> dict:
    code = resolve(conn, code)
    r = conn.execute("SELECT posting_code, public_title, apply_until, edit_until, status FROM job_postings WHERE posting_code=%s", (code,)).fetchone()
    if not r or r[4] != "open":
        raise AppError("POSTING_NOT_FOUND", "공고를 찾을 수 없습니다", 404)
    now = conn.execute("SELECT now()").fetchone()[0]
    return {"code": r[0], "title": r[1], "apply_until": r[2], "edit_until": r[3], "open": r[2] is None or now <= r[2]}


def _active_application(conn: psycopg.Connection, account_id: int) -> int | None:
    r = conn.execute(f"SELECT application_id FROM applications WHERE account_id=%s AND status NOT IN {ACTIVE_NOT} LIMIT 1", (account_id,)).fetchone()
    return r[0] if r else None


# ------------------------------------------------------------------ 초안
def _draft_row(conn, draft_id: int, account_id: int) -> dict:
    r = conn.execute("""SELECT draft_id,posting_code,form,extract_status,extract_error,extract_notes,auto_fields,file_name,photo_path,consent_external,source,is_test
                        FROM application_drafts WHERE draft_id=%s AND account_id=%s""", (draft_id, account_id)).fetchone()
    if not r:
        raise AppError("DRAFT_NOT_FOUND", "초안을 찾을 수 없습니다", 404)
    return {"draft_id": r[0], "posting_id": public_of(conn, r[1]), "_posting": r[1], "form": r[2] if isinstance(r[2], dict) else json.loads(r[2]), "extract_status": r[3], "extract_error": r[4],
            "extract_notes": list(r[5]), "auto_fields": list(r[6]), "file_name": r[7], "has_photo": bool(r[8]), "consent_external": r[9], "source": r[10], "is_test": r[11]}


def create_draft(conn: psycopg.Connection, account_id: int, posting_code: str) -> dict:
    p = posting(conn, posting_code)
    posting_code = p["code"]
    if not p["open"]:
        raise AppError("POSTING_CLOSED", status=409)
    if _active_application(conn, account_id):
        raise AppError("ACTIVE_APPLICATION_EXISTS", "진행 중인 지원이 있습니다", 409)
    acc = conn.execute("SELECT name, email, phone, is_test FROM applicant_accounts WHERE account_id=%s", (account_id,)).fetchone()
    form = json.loads(json.dumps(EMPTY_FORM))
    form["pii"] = {"name": acc[0] if not acc[3] else "", "email": acc[1] if not acc[3] else "", "phone": acc[2] or ""}      # 계정 정보로 시작한다(시험 계정은 비워 둔다)
    conn.execute("INSERT INTO application_drafts(account_id,posting_code,form,is_test) VALUES(%s,%s,%s,%s) ON CONFLICT(account_id,posting_code) DO NOTHING",
                 (account_id, posting_code, json.dumps(form, ensure_ascii=False), acc[3]))
    d = conn.execute("SELECT draft_id FROM application_drafts WHERE account_id=%s AND posting_code=%s", (account_id, posting_code)).fetchone()[0]
    return _draft_row(conn, d, account_id)


def get_draft(conn, account_id: int, draft_id: int) -> dict:
    return _draft_row(conn, draft_id, account_id)


def save_draft(conn, account_id: int, draft_id: int, form: dict, consent: bool | None = None) -> dict:
    """임시 저장. 초안은 지원이 아니다(APP-21). 고친 칸은 '자동 입력' 표시가 사라진다(APP-19)."""
    d = _draft_row(conn, draft_id, account_id)
    form = V.nfc(form)
    auto = [p for p in d["auto_fields"] if _same(d["form"], form, p)]
    conn.execute("UPDATE application_drafts SET form=%s, auto_fields=%s, consent_external=coalesce(%s, consent_external), updated_at=now() WHERE draft_id=%s",
                 (json.dumps(form, ensure_ascii=False), auto, consent, draft_id))
    return _draft_row(conn, draft_id, account_id)


def _get(form: dict, path: str):
    cur = form
    for part in path.split("."):
        if isinstance(cur, list):
            cur = cur[int(part)] if part.isdigit() and int(part) < len(cur) else None
        elif isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def _same(old: dict, new: dict, path: str) -> bool:
    return _get(old, path) == _get(new, path)


# ------------------------------------------------------------------ PDF
def _auto_paths(parsed: dict) -> list[str]:
    """자동으로 채운 칸 경로. 값이 있는 칸만 표시한다(APP-19)."""
    out = []
    for k in ("name", "gender", "birth_date", "phone", "email", "address", "github_url"):
        if (parsed.get("pii") or {}).get(k):
            out.append(f"pii.{k}")
    for sec in ("educations", "awards", "careers", "certs", "trainings", "skills", "projects"):
        for i, row in enumerate(parsed.get(sec) or []):
            for k, v in row.items():
                if v not in (None, "", []):
                    out.append(f"{sec}.{i}.{k}")
    for k, v in (parsed.get("essays") or {}).items():
        if v:
            out.append(f"essays.{k}")
    return out


def extract_pdf(conn: psycopg.Connection, account_id: int, draft_id: int, raw: bytes, file_name: str | None) -> dict:
    """PDF 를 읽어 초안을 채운다. 실패해도 지원을 막지 않고 직접 작성으로 안내한다(APP-17)."""
    d = _draft_row(conn, draft_id, account_id)
    conn.execute("UPDATE application_drafts SET extract_status='running', extract_error=NULL WHERE draft_id=%s", (draft_id,))
    try:
        import pymupdf
        try:
            n = pymupdf.open(stream=raw, filetype="pdf").page_count
        except Exception as e:  # noqa: BLE001
            raise pdf_parse.PdfError("PDF 를 열 수 없습니다") from e
        mx = conn.execute("SELECT pdf_max_pages FROM hiring_policy WHERE id=1").fetchone()[0]       # 기준값은 hiring_policy 한 곳(R8)
        if n > mx:                                                                          # APP-11: 최대 50쪽
            raise pdf_parse.PdfError(f"{mx}쪽을 넘는 파일입니다")
        parsed = pdf_parse.parse_pdf(raw, file_name)
    except pdf_parse.PdfError as e:
        conn.execute("UPDATE application_drafts SET extract_status='failed', extract_error=%s WHERE draft_id=%s", (f"PARSE_FAILED: {e}", draft_id))
        return _draft_row(conn, draft_id, account_id)
    except Exception as e:  # noqa: BLE001
        conn.execute("UPDATE application_drafts SET extract_status='failed', extract_error=%s WHERE draft_id=%s", (f"PARSE_FAILED: {type(e).__name__}", draft_id))
        return _draft_row(conn, draft_id, account_id)
    form = {k: parsed.get(k) for k in ("pii", "educations", "awards", "careers", "certs", "trainings", "skills", "projects", "essays", "headline")}
    if d["is_test"]:
        pass
    UPLOADS.mkdir(parents=True, exist_ok=True)
    (UPLOADS / f"draft-{draft_id}.pdf").write_bytes(raw)
    conn.execute("""UPDATE application_drafts SET form=%s, extracted=%s, auto_fields=%s, extract_status='done', extract_notes=%s, file_name=%s, file_sha256=%s, source='pdf', updated_at=now()
                    WHERE draft_id=%s""", (json.dumps(V.nfc(form), ensure_ascii=False), json.dumps(V.nfc(form), ensure_ascii=False), _auto_paths(form), parsed.get("warnings", []),
                                          file_name, hashlib.sha256(raw).hexdigest(), draft_id))
    return _draft_row(conn, draft_id, account_id)


def save_photo(conn: psycopg.Connection, account_id: int, draft_id: int, raw: bytes, ext: str = "jpg") -> None:
    """증명사진은 본인 확인의 기준 사진이다. LLM 과 평가에 쓰지 않는다(APP-04)."""
    _draft_row(conn, draft_id, account_id)
    PHOTOS.mkdir(parents=True, exist_ok=True)
    p = PHOTOS / f"draft-{draft_id}.{ext}"
    p.write_bytes(raw)
    conn.execute("UPDATE application_drafts SET photo_path=%s WHERE draft_id=%s", (str(p), draft_id))


# ------------------------------------------------------------------ 검증·제출
def _months(c: dict) -> int | None:
    a, b = V._d(c.get("start_ym")), V._d(c.get("end_ym"))
    return (b.year * 12 + b.month - (a.year * 12 + a.month)) + 1 if a and b and b >= a else None


def normalize(form: dict) -> dict:
    """코드가 채우는 값: 경력 개월(없으면). 지원 구분·레벨 칸은 없다(APP-09)."""
    f = V.nfc(json.loads(json.dumps(form)))
    for c in f.get("careers") or []:
        if c.get("months") in (None, ""):
            m = _months(c)
            if m is not None:
                c["months"] = m
        # is_relevant(관련 IT 경력 여부)는 누가 판정하는지 TRD 에 정해져 있지 않다. 지어내지 않고 비워 둔다 → 1차에서 '면접관 확인(미판정 경력)'이 된다.
    return f


def check(conn: psycopg.Connection, form: dict, *, posting_code: str, is_test: bool, photo: bool, consent: bool | None, today: dt.date | None = None, check_consent: bool = True) -> list[dict]:
    p = posting(conn, posting_code)
    today = today or conn.execute("SELECT current_date").fetchone()[0]
    return V.validate(normalize(form), today=today, is_test=is_test, photo=photo, consent=consent, posting_open=p["open"], check_consent=check_consent)


def _log(conn, errors: list[dict], application_id: int | None = None, draft_id: int | None = None) -> None:
    for e in errors:                                                                     # 반려와 경고를 모두 기록한다(APP-35)
        conn.execute("INSERT INTO validation_log(application_id,draft_id,field,code,level) VALUES(%s,%s,%s,%s,%s)", (application_id, draft_id, e["field"], e["code"], e["level"]))


def submit(conn: psycopg.Connection, account_id: int, draft_id: int, consent: bool | None) -> dict:
    d = _draft_row(conn, draft_id, account_id)
    if _active_application(conn, account_id):
        raise AppError("ACTIVE_APPLICATION_EXISTS", "진행 중인 지원이 있습니다", 409)
    acc = conn.execute("SELECT is_test FROM applicant_accounts WHERE account_id=%s", (account_id,)).fetchone()
    consent = consent if consent is not None else d["consent_external"]
    errors = check(conn, d["form"], posting_code=d["_posting"], is_test=bool(acc[0]), photo=d["has_photo"], consent=consent)
    _log(conn, errors, draft_id=draft_id)
    rejects = [e for e in errors if e["level"] == "reject"]
    if rejects:
        if any(e["code"] == "POSTING_CLOSED" for e in rejects):
            raise AppError("POSTING_CLOSED", status=409)
        raise ValidationFailed(errors)
    f = normalize(d["form"])
    pii = f["pii"]
    body = {k: v for k, v in f.items() if k != "pii"}
    with conn.transaction():
        cid = conn.execute("INSERT INTO candidates(is_test) VALUES(%s) RETURNING candidate_id", (bool(acc[0]),)).fetchone()[0]
        photo_path = None
        conn.execute("INSERT INTO candidate_pii(candidate_id,name,gender,birth_date,phone,email,address,github_url) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
                     (cid, pii["name"], pii.get("gender"), pii.get("birth_date"), pii.get("phone"), pii.get("email"), pii.get("address"), pii.get("github_url")))
        aid = conn.execute("INSERT INTO applications(candidate_id,posting_code,status,is_test,account_id) VALUES(%s,%s,'submitted',%s,%s) RETURNING application_id",
                           (cid, d["_posting"], bool(acc[0]), account_id)).fetchone()[0]
        rid = conn.execute("INSERT INTO resumes(application_id,headline,extracted,source,file_name,file_sha256) VALUES(%s,%s,%s,%s,%s,%s) RETURNING resume_id",
                           (aid, f.get("headline"), json.dumps(body, ensure_ascii=False), "pdf" if d["source"] == "pdf" else ("fixture" if d["source"] == "fixture" else "form"), d["file_name"],
                            conn.execute("SELECT file_sha256 FROM application_drafts WHERE draft_id=%s", (draft_id,)).fetchone()[0])).fetchone()[0]
        skill_link.write_resume_skills(conn, rid, body.get("skills"))                      # 기술내역 → 표준 기술(APP-36). 미등록 토큰은 skill_id 를 비우고 제출을 막지 않는다(APP-36c)
        conn.execute("INSERT INTO resume_revisions(application_id,revision,form,saved_by) VALUES(%s,1,%s,%s)", (aid, json.dumps(f, ensure_ascii=False), account_id))
        conn.execute("INSERT INTO applicant_consents(application_id,kind,agreed) VALUES(%s,'external_ai',true)", (aid,))
        # 파일은 지원 건 번호로 옮긴다(원본 PDF 는 1차 합격자의 것만 남기고 나머지는 보관 기한에 지운다, APP-46)
        for src, dst_dir, ext in ((UPLOADS / f"draft-{draft_id}.pdf", UPLOADS, "pdf"),):
            if src.exists():
                src.replace(dst_dir / f"{aid}.{ext}")
        ph = conn.execute("SELECT photo_path FROM application_drafts WHERE draft_id=%s", (draft_id,)).fetchone()[0]
        if ph and pathlib.Path(ph).exists():
            ext = pathlib.Path(ph).suffix
            new = PHOTOS / f"{aid}{ext}"
            pathlib.Path(ph).replace(new)
            conn.execute("UPDATE candidate_pii SET photo_path=%s WHERE candidate_id=%s", (str(new), cid))
        conn.execute("DELETE FROM application_drafts WHERE draft_id=%s", (draft_id,))       # 초안은 지원 건이 아니다. 제출하면 초안은 없어진다
        _log(conn, [e for e in errors if e["level"] == "warn"], application_id=aid)
    return {"application_id": aid, "warnings": [e for e in errors if e["level"] == "warn"]}


# ------------------------------------------------------------------ 제출 뒤
def _owned(conn, account_id: int, aid: int) -> dict:
    r = conn.execute("""SELECT a.application_id,a.status,a.posting_code,a.candidate_id,a.revision,p.edit_until,a.is_test,now()
                        FROM applications a JOIN job_postings p USING(posting_code) WHERE a.application_id=%s AND a.account_id=%s""", (aid, account_id)).fetchone()
    if not r:
        raise AppError("APPLICATION_NOT_FOUND", "지원 건을 찾을 수 없습니다", 404)
    return {"aid": r[0], "status": r[1], "posting": r[2], "cand": r[3], "revision": r[4], "edit_until": r[5], "is_test": r[6], "now": r[7]}


def get_application(conn, account_id: int, aid: int) -> dict:
    a = _owned(conn, account_id, aid)
    pii = conn.execute("SELECT name,gender,birth_date,phone,email,address,github_url FROM candidate_pii WHERE candidate_id=%s", (a["cand"],)).fetchone()
    ex = conn.execute("SELECT extracted FROM resumes WHERE application_id=%s ORDER BY revision DESC LIMIT 1", (aid,)).fetchone()[0]
    ex = ex if isinstance(ex, dict) else json.loads(ex)
    form = {**ex, "pii": dict(zip(["name", "gender", "birth_date", "phone", "email", "address", "github_url"], [str(x) if x is not None and not isinstance(x, str) else x for x in pii]))}
    editable = a["status"] == "submitted" and (a["edit_until"] is None or a["now"] < a["edit_until"])
    return {"application_id": aid, "status": a["status"], "posting_id": public_of(conn, a["posting"]), "revision": a["revision"], "form": form, "editable": editable,
            "edit_until": a["edit_until"].isoformat() if a["edit_until"] else None}


def revise(conn: psycopg.Connection, account_id: int, aid: int, form: dict) -> dict:
    """수정 마감(edit_until)까지 몇 번이든. 저장할 때마다 개정 사본이 쌓인다(R10). 마감 뒤에는 저장을 거부한다(서버 시각)."""
    a = _owned(conn, account_id, aid)
    if a["status"] != "submitted" or (a["edit_until"] is not None and a["now"] >= a["edit_until"]):
        raise AppError("RESUME_EDIT_CLOSED", status=409)
    errors = check(conn, form, posting_code=a["posting"], is_test=a["is_test"], photo=True, consent=True, check_consent=False)
    _log(conn, errors, application_id=aid)
    if [e for e in errors if e["level"] == "reject" and e["code"] != "POSTING_CLOSED"]:   # 수정은 접수 마감 뒤에도 할 수 있다(수정 기한까지)
        raise ValidationFailed(errors)
    f = normalize(form)
    pii = f["pii"]
    with conn.transaction():
        conn.execute("UPDATE candidate_pii SET name=%s,gender=%s,birth_date=%s,phone=%s,email=%s,address=%s,github_url=%s WHERE candidate_id=%s",
                     (pii["name"], pii.get("gender"), pii.get("birth_date"), pii.get("phone"), pii.get("email"), pii.get("address"), pii.get("github_url"), a["cand"]))
        rev = conn.execute("SELECT coalesce(max(revision),0)+1 FROM resume_revisions WHERE application_id=%s", (aid,)).fetchone()[0]
        for (rid,) in conn.execute("UPDATE resumes SET extracted=%s, headline=%s, revision=%s, updated_at=now() WHERE application_id=%s RETURNING resume_id",
                                   (json.dumps({k: v for k, v in f.items() if k != "pii"}, ensure_ascii=False), f.get("headline"), rev, aid)).fetchall():
            skill_link.write_resume_skills(conn, rid, f.get("skills"))                     # 고친 기술내역으로 다시 연결한다(APP-36)
        conn.execute("UPDATE applications SET revision=%s WHERE application_id=%s", (rev, aid))
        conn.execute("INSERT INTO resume_revisions(application_id,revision,form,saved_by) VALUES(%s,%s,%s,%s)", (aid, rev, json.dumps(f, ensure_ascii=False), account_id))
    return {"application_id": aid, "revision": rev, "warnings": [e for e in errors if e["level"] == "warn"]}


def withdraw(conn: psycopg.Connection, account_id: int, aid: int, graphs) -> dict:
    """철회: 1차 평가 전이면 '철회'로 표시하고 평가하지 않는다(APP-45). 코딩·화상 단계면 순위에서 빠진다(S3-54).
    여기서는 본인 확인과 진행 중 여부만 본다. 상태는 철회 그래프(graphs: WithdrawGraphs)의 코드 노드가 바꾼다(R2)."""
    a = _owned(conn, account_id, aid)
    if a["status"] in ACTIVE_NOT:
        raise AppError("ALREADY_ENDED", "이미 끝난 지원입니다", 409)
    res = graphs.withdraw(aid)
    if not res.get("withdrawn"):                                         # 그 사이에 끝난 건(동시 요청 등)
        raise AppError("ALREADY_ENDED", "이미 끝난 지원입니다", 409)
    return {"application_id": aid, "status": "withdrawn", "stage": res["stage"]}

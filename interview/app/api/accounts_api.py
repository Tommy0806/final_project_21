"""지원자 계정·지원서 API(CAN-002~005). main.create_app 이 부른다.
- 지원자 세션(role=account)과 관리자 세션(role=admin)은 쿠키 값의 역할이 달라 서로의 API 에 닿을 수 없다.
- 오류는 {code, message, errors?} 로 돌려준다. 시스템 오류를 입력 오류 문구로 안내하지 않는다(APP-32)."""
from __future__ import annotations

import json
import pathlib
import secrets
import threading

import psycopg
from fastapi import Cookie, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel

from app.accounts import service as acc
from app.api import auth
from app.applications import service as apps
from app.settings import ROOT, database_url, settings

FIXTURES = ROOT.parent / "fixtures"
STATE_COOKIE = "s2oauth"


def _db() -> psycopg.Connection:
    return psycopg.connect(database_url(), autocommit=True)


def account_guard(s2sess: str | None = Cookie(default=None, alias=auth.APPLICANT_COOKIE)) -> int:
    sess = auth.read(s2sess)
    if not sess or sess.get("role") != "account":
        raise HTTPException(401, {"code": "LOGIN_REQUIRED", "message": "로그인이 필요합니다"})
    return sess["id"]


class SignupIn(BaseModel):
    name: str
    email: str
    phone: str | None = None
    password: str
    agree: bool = False


class LoginIn(BaseModel):
    email: str
    password: str


class MeIn(BaseModel):
    name: str | None = None
    phone: str | None = None


class PasswordIn(BaseModel):
    current: str | None = None
    new: str


class CompleteIn(BaseModel):
    name: str | None = None
    phone: str | None = None
    agree: bool = False


class TestStartIn(BaseModel):
    kind: str = "new"                      # new | json | pdf
    code: str | None = None                # json: N15 등, pdf: P01 등
    posting_code: str | None = None        # json·pdf: 가상 지원자 파일의 공고 대신 이 공고에 지원한다(시험 모드 전용 API 라 운영에는 없다)


class DraftIn(BaseModel):
    posting_code: str


class SaveIn(BaseModel):
    form: dict
    consent_external: bool | None = None


class SubmitIn(BaseModel):
    consent_external: bool | None = None


def _err(e: acc.AccountError):
    return HTTPException(422 if e.code not in ("EMAIL_TAKEN", "LOGIN_FAILED", "GOOGLE_ACCOUNT") else (409 if e.code == "EMAIL_TAKEN" else 401),
                         {"code": e.code, "message": str(e), "field": e.field})


def _app_err(e: apps.AppError):
    detail = {"code": e.code, "message": str(e)}
    if isinstance(e, apps.ValidationFailed):
        detail["errors"] = e.errors
    return HTTPException(e.status, detail)


def register(app, orch) -> None:
    def login_cookie(response: Response, account_id: int) -> None:
        auth.set_session(response, "account", account_id)

    # ------------------------------------------------------------------ 설정·가입·로그인
    @app.get("/api/auth/config")
    def auth_config():
        return {"google": acc.google_enabled(), "test_mode": bool(settings()["test_mode"])}

    @app.post("/api/auth/signup", status_code=201)
    def signup(body: SignupIn, response: Response):
        with _db() as c:
            try:
                aid = acc.signup(c, body.name, body.email, body.phone, body.password, body.agree)
            except acc.AccountError as e:
                raise _err(e)
        login_cookie(response, aid)
        return {"account_id": aid}

    @app.post("/api/auth/login")
    def login(body: LoginIn, response: Response):
        with _db() as c:
            try:
                aid = acc.login(c, body.email, body.password)
            except acc.AccountError as e:
                raise _err(e)
        login_cookie(response, aid)
        return {"account_id": aid}

    @app.post("/api/auth/logout")
    def logout(response: Response):
        response.delete_cookie(auth.APPLICANT_COOKIE)
        return {"ok": True}

    # ------------------------------------------------------------------ 내 정보(CAN-004)
    @app.get("/api/me")
    def me(account: int = Depends(account_guard)):
        with _db() as c:
            a = acc.get(c, account)
            if not a:
                raise HTTPException(401, {"code": "LOGIN_REQUIRED", "message": "로그인이 필요합니다"})
            a["google_enabled"] = acc.google_enabled()
            return a

    @app.put("/api/me")
    def me_update(body: MeIn, account: int = Depends(account_guard)):
        with _db() as c:
            try:
                return acc.update(c, account, body.name, body.phone)
            except acc.AccountError as e:
                raise _err(e)

    @app.post("/api/me/password")
    def me_password(body: PasswordIn, account: int = Depends(account_guard)):
        with _db() as c:
            try:
                acc.change_password(c, account, body.current, body.new)
            except acc.AccountError as e:
                raise _err(e)
        return {"ok": True}

    @app.post("/api/me/leave")
    def me_leave(response: Response, account: int = Depends(account_guard)):
        with _db() as c:
            try:
                acc.leave(c, account)
            except acc.AccountError as e:
                raise HTTPException(409, {"code": e.code, "message": str(e)})
        response.delete_cookie(auth.APPLICANT_COOKIE)
        return {"ok": True}

    # ------------------------------------------------------------------ Google(키가 없으면 404)
    def _redirect_uri(request: Request) -> str:
        return str(request.base_url).rstrip("/") + "/api/auth/social/google/callback"

    def _need_google():
        if not acc.google_enabled():
            raise HTTPException(404, "Google 로그인을 쓸 수 없습니다")

    @app.get("/api/auth/social/google/start")
    def google_start(request: Request, link: bool = False):
        _need_google()
        verifier, challenge = acc.pkce()
        state = secrets.token_urlsafe(24)
        url = acc.provider().authorize_url(state, challenge, _redirect_uri(request))
        r = RedirectResponse(url)
        r.set_cookie(STATE_COOKIE, auth.issue("oauth", 0) + "|" + json.dumps({"state": state, "v": verifier, "link": link}), httponly=True, samesite="lax", max_age=600)
        return r

    def _read_state(raw: str | None) -> dict | None:
        if not raw or "|" not in raw:
            return None
        tok, _, payload = raw.partition("|")
        if not auth.read(tok):
            return None
        try:
            return json.loads(payload)
        except ValueError:
            return None

    @app.get("/api/auth/social/google/callback")
    def google_callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
                        s2oauth: str | None = Cookie(default=None), s2sess: str | None = Cookie(default=None, alias=auth.APPLICANT_COOKIE)):
        _need_google()
        saved = _read_state(s2oauth)
        if error:                                                                      # Google 에서 취소하고 돌아옴
            return RedirectResponse("/login?msg=google_cancelled")
        if not saved or not state or saved["state"] != state or not code:             # state 불일치 거절
            raise HTTPException(400, {"code": "STATE_MISMATCH", "message": "로그인 요청이 올바르지 않습니다"})
        info = acc.provider().exchange(code, saved["v"], _redirect_uri(request))
        with _db() as c:
            try:
                if saved.get("link"):
                    sess = auth.read(s2sess)
                    if not sess or sess.get("role") != "account":
                        return RedirectResponse("/login")
                    acc.google_link(c, sess["id"], info)
                    return RedirectResponse("/me?msg=google_linked")
                kind, val = acc.google_login_or_pending(c, info)
            except acc.AccountError as e:
                return RedirectResponse(f"/login?msg={e.code}")
        if kind == "login":
            r = RedirectResponse("/me/applications")
            login_cookie(r, val)
            r.delete_cookie(STATE_COOKIE)
            return r
        r = RedirectResponse("/signup/social")                                         # 처음 온 계정: 마무리 화면
        r.set_cookie(STATE_COOKIE, auth.issue("oauth-pending", 0) + "|" + json.dumps(val), httponly=True, samesite="lax", max_age=900)
        return r

    @app.get("/api/auth/social/pending")
    def google_pending(s2oauth: str | None = Cookie(default=None)):
        v = _read_state(s2oauth)
        if not v or "sub" not in v:
            raise HTTPException(404, "마무리할 가입이 없습니다")
        return {"name": v["name"], "email": v["email"]}                                # 이메일은 고칠 수 없다

    @app.post("/api/auth/social/complete", status_code=201)
    def google_complete(body: CompleteIn, response: Response, s2oauth: str | None = Cookie(default=None)):
        v = _read_state(s2oauth)
        if not v or "sub" not in v:
            raise HTTPException(404, "마무리할 가입이 없습니다")
        with _db() as c:
            try:
                aid = acc.google_complete(c, v, body.name or v["name"], body.phone, body.agree)
            except acc.AccountError as e:
                raise _err(e)
        login_cookie(response, aid)
        response.delete_cookie(STATE_COOKIE)
        return {"account_id": aid}

    @app.post("/api/me/google/unlink")
    def google_unlink(account: int = Depends(account_guard)):
        with _db() as c:
            try:
                acc.google_unlink(c, account)
            except acc.AccountError as e:
                raise HTTPException(409, {"code": e.code, "message": str(e)})
        return {"ok": True}

    # ------------------------------------------------------------------ 시험 지원자로 시작(N83)
    @app.get("/api/test/fixtures")
    def test_fixtures():
        if not settings()["test_mode"]:
            raise HTTPException(404)
        out = {"json": [], "pdf": []}
        for p in sorted((FIXTURES / "json").glob("*.json")):
            d = json.loads(p.read_text(encoding="utf-8"))
            out["json"].append({"code": p.stem, "name": d["pii"]["name"], "posting_code": d.get("posting_code")})
        for i, p in enumerate(sorted((FIXTURES / "pdf").glob("*.pdf")), 1):
            out["pdf"].append({"code": f"P{i:02d}", "file": p.name, "posting_code": p.name.split("_")[0], "name": p.stem.split("_", 1)[1]})
        return out

    def _public_draft(d):
        return {k: v for k, v in d.items() if not k.startswith("_")} if d else d

    @app.post("/api/auth/test-start", status_code=201)
    def test_start(body: TestStartIn, response: Response):
        """가입 절차 없이 계정이 새로 만들어지고 바로 로그인된다. 같은 사람을 다시 골라도 새 계정이다. 시험 모드가 꺼져 있으면 404."""
        if not settings()["test_mode"]:
            raise HTTPException(404)
        with _db() as c:
            name = None
            draft = None
            if body.kind in ("json", "pdf"):
                if body.kind == "json":
                    p = FIXTURES / "json" / f"{body.code}.json"
                    if not p.exists():
                        raise HTTPException(404, "가상 지원자를 찾을 수 없습니다")
                    d = json.loads(p.read_text(encoding="utf-8"))
                    name, posting_code = d["pii"]["name"], d["posting_code"]
                else:
                    files = sorted((FIXTURES / "pdf").glob("*.pdf"))
                    idx = int((body.code or "P0")[1:]) - 1
                    if not (body.code or "").startswith("P") or not 0 <= idx < len(files):
                        raise HTTPException(404, "가상 지원자를 찾을 수 없습니다")
                    p = files[idx]
                    name, posting_code = p.stem.split("_", 1)[1], p.name.split("_")[0]
                if body.posting_code:                                                         # 시험 모드 전용: 가상 지원자를 다른 공고(예: 방금 게시한 공고)에 지원시킨다(시연 녹화 도구)
                    posting_code = body.posting_code
            aid = acc.test_account(c, name)
            if body.kind == "json":
                try:
                    draft = apps.create_draft(c, aid, posting_code)
                except apps.AppError as e:
                    raise _app_err(e)
                form = {k: d.get(k) for k in ("pii", "educations", "awards", "careers", "certs", "trainings", "skills", "projects", "essays", "headline")}
                c.execute("UPDATE application_drafts SET form=%s, source='fixture', is_test=true WHERE draft_id=%s", (json.dumps(form, ensure_ascii=False), draft["draft_id"]))
                draft = apps.get_draft(c, aid, draft["draft_id"])
            elif body.kind == "pdf":
                try:
                    draft = apps.create_draft(c, aid, posting_code)
                except apps.AppError as e:
                    raise _app_err(e)
                draft = apps.extract_pdf(c, aid, draft["draft_id"], p.read_bytes(), p.name)         # 그 PDF 가 올라간 상태(추출 실행)로 시작
        login_cookie(response, aid)
        return {"account_id": aid, "draft": _public_draft(draft)}

    # ------------------------------------------------------------------ 공고·초안·PDF·사진·제출(CAN-005)
    @app.get("/api/site/postings")
    def site_postings():
        with _db() as c:
            return {"items": apps.postings(c)}

    @app.post("/api/site/applications/drafts", status_code=201)
    def draft_create(body: DraftIn, account: int = Depends(account_guard)):
        with _db() as c:
            try:
                return _public_draft(apps.create_draft(c, account, body.posting_code))
            except apps.AppError as e:
                raise _app_err(e)

    @app.get("/api/site/applications/drafts/{draft_id}")
    def draft_get(draft_id: int, account: int = Depends(account_guard)):
        with _db() as c:
            try:
                return _public_draft(apps.get_draft(c, account, draft_id))
            except apps.AppError as e:
                raise _app_err(e)

    @app.put("/api/site/applications/drafts/{draft_id}")
    def draft_save(draft_id: int, body: SaveIn, account: int = Depends(account_guard)):
        with _db() as c:
            try:
                return _public_draft(apps.save_draft(c, account, draft_id, body.form, body.consent_external))
            except apps.AppError as e:
                raise _app_err(e)

    @app.post("/api/site/applications/pdf", status_code=202)
    async def pdf_upload(draft_id: int = Form(...), file: UploadFile = File(...), account: int = Depends(account_guard)):
        """PDF 를 올린다. 읽기는 뒤에서 돌고, 화면은 2초마다 상태를 확인한다(APP-19)."""
        raw = await file.read()
        if len(raw) > 60 * 1024 * 1024:
            raise HTTPException(413, {"code": "FILE_TOO_LARGE", "message": "파일이 너무 큽니다"})
        with _db() as c:
            try:
                apps.get_draft(c, account, draft_id)
                c.execute("UPDATE application_drafts SET extract_status='running', extract_error=NULL WHERE draft_id=%s", (draft_id,))
            except apps.AppError as e:
                raise _app_err(e)

        def work():
            with _db() as c2:
                apps.extract_pdf(c2, account, draft_id, raw, file.filename)
        threading.Thread(target=work, daemon=True).start()
        return {"accepted": True, "draft_id": draft_id}

    @app.get("/api/site/applications/pdf/{draft_id}")
    def pdf_status(draft_id: int, account: int = Depends(account_guard)):
        with _db() as c:
            try:
                d = apps.get_draft(c, account, draft_id)
            except apps.AppError as e:
                raise _app_err(e)
        return {"status": d["extract_status"], "error": d["extract_error"], "notes": d["extract_notes"], "auto_fields": d["auto_fields"], "form": d["form"] if d["extract_status"] == "done" else None}

    @app.post("/api/site/applications/photo", status_code=201)
    async def photo_upload(draft_id: int = Form(...), file: UploadFile = File(...), account: int = Depends(account_guard)):
        raw = await file.read()
        if not raw or len(raw) > 8 * 1024 * 1024:
            raise HTTPException(422, {"code": "FORMAT_INVALID", "message": "사진 파일을 확인해 주세요"})
        ext = pathlib.Path(file.filename or "x.jpg").suffix.lower().lstrip(".") or "jpg"
        if ext not in ("jpg", "jpeg", "png"):
            raise HTTPException(422, {"code": "FORMAT_INVALID", "message": "jpg 또는 png 사진을 올려 주세요"})
        with _db() as c:
            try:
                apps.save_photo(c, account, draft_id, raw, ext)
            except apps.AppError as e:
                raise _app_err(e)
        return {"ok": True}

    @app.post("/api/site/applications/drafts/{draft_id}/validate")
    def draft_validate(draft_id: int, account: int = Depends(account_guard)):
        with _db() as c:
            try:
                d = apps.get_draft(c, account, draft_id)
                is_test = c.execute("SELECT is_test FROM applicant_accounts WHERE account_id=%s", (account,)).fetchone()[0]
                return {"errors": apps.check(c, d["form"], posting_code=d["_posting"], is_test=is_test, photo=d["has_photo"], consent=d["consent_external"])}
            except apps.AppError as e:
                raise _app_err(e)

    @app.post("/api/site/applications/drafts/{draft_id}/submit", status_code=201)
    def draft_submit(draft_id: int, body: SubmitIn, account: int = Depends(account_guard)):
        with _db() as c:
            try:
                return apps.submit(c, account, draft_id, body.consent_external)
            except apps.AppError as e:
                raise _app_err(e)

    @app.get("/api/site/applications/{aid}")
    def application_get(aid: int, account: int = Depends(account_guard)):
        with _db() as c:
            try:
                return apps.get_application(c, account, aid)
            except apps.AppError as e:
                raise _app_err(e)

    @app.put("/api/site/applications/{aid}")
    def application_revise(aid: int, body: SaveIn, account: int = Depends(account_guard)):
        with _db() as c:
            try:
                return apps.revise(c, account, aid, body.form)
            except apps.AppError as e:
                raise _app_err(e)

    @app.post("/api/site/applications/{aid}/withdraw")
    def application_withdraw(aid: int, account: int = Depends(account_guard)):
        with _db() as c:
            try:
                return apps.withdraw(c, account, aid, orch.runner.withdraw_g)        # 상태는 철회 그래프 노드가 바꾼다(R2)
            except apps.AppError as e:
                raise _app_err(e)

    @app.get("/api/site/my-draft")
    def my_draft(account: int = Depends(account_guard)):
        with _db() as c:
            r = c.execute("SELECT draft_id FROM application_drafts WHERE account_id=%s ORDER BY updated_at DESC LIMIT 1", (account,)).fetchone()
            return {"draft": _public_draft(apps.get_draft(c, account, r[0])) if r else None}

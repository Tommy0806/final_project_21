"""인증(시험 판 최소): 지원자는 시험 모드의 "시험 지원자로 시작"(N83), 관리자는 사내 아이디·비밀번호(N31). 역할을 나누지 않는다(N62).
세션은 서명 쿠키다. 비밀번호는 argon2 해시만 저장한다(DB-63).
UI-08: 지원자 쿠키와 관리자 쿠키를 따로 둔다(이름은 config/settings.yaml web.cookie_*). 서명 salt 도 달라서
지원자 쿠키 값을 관리자 쿠키 자리에 넣어도(또는 그 반대) 서명이 맞지 않아 읽히지 않는다."""
from __future__ import annotations

import os

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Cookie, HTTPException
from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.settings import database_url, settings

APPLICANT_COOKIE = settings()["web"]["cookie_applicant"]
ADMIN_COOKIE = settings()["web"]["cookie_admin"]
ADMIN_ROLES = {"admin"}
_ph = PasswordHasher()


def _ser(kind: str) -> URLSafeTimedSerializer:
    secret = os.environ.get(settings()["web"]["session_secret_env"]) or "dev-only-secret-change-me"
    return URLSafeTimedSerializer(secret, salt=f"s2-session-{kind}")


def _kind(role: str) -> str:
    return "admin" if role in ADMIN_ROLES else "applicant"


def cookie_name(role: str) -> str:
    """역할에 맞는 쿠키 이름(지원자: applicant·account, 관리자: admin)."""
    return ADMIN_COOKIE if _kind(role) == "admin" else APPLICANT_COOKIE


def issue(role: str, ident: int) -> str:
    return _ser(_kind(role)).dumps({"role": role, "id": ident})


def _read(token: str | None, kind: str) -> dict | None:
    if not token:
        return None
    try:
        s = _ser(kind).loads(token, max_age=12 * 3600)
    except BadSignature:
        return None
    return s if isinstance(s, dict) and _kind(str(s.get("role"))) == kind else None


def read(token: str | None) -> dict | None:
    """지원자 쿠키 값 읽기(시험 지원자·지원자 계정)."""
    return _read(token, "applicant")


def read_admin(token: str | None) -> dict | None:
    """관리자 쿠키 값 읽기."""
    return _read(token, "admin")


def set_session(response, role: str, ident: int) -> None:
    response.set_cookie(cookie_name(role), issue(role, ident), httponly=True, samesite="lax")


def applicant_guard(aid: int, app_sess: str | None = Cookie(default=None, alias=APPLICANT_COOKIE)) -> int:
    """지원자는 자기 지원 건만 본다. 관리자 세션도 허용하지 않는다(응시 화면은 지원자 전용, 관리자 쿠키는 읽지 않는다)."""
    sess = read(app_sess)
    if sess and sess.get("role") == "account":                           # 지원자 계정: 자기 계정의 지원 건만
        with psycopg.connect(database_url(), autocommit=True) as c:
            if c.execute("SELECT 1 FROM applications WHERE application_id=%s AND account_id=%s", (aid, sess["id"])).fetchone():
                return aid
        raise HTTPException(403, "내 지원 건이 아닙니다")
    if not sess or sess.get("role") != "applicant" or sess.get("id") != aid:
        raise HTTPException(401, "로그인이 필요합니다")
    return aid


def admin_guard(admin_sess: str | None = Cookie(default=None, alias=ADMIN_COOKIE)) -> int:
    """관리자 쿠키만 본다. 지원자 쿠키로는 관리자 경로에 들어올 수 없다(UI-08)."""
    sess = read_admin(admin_sess)
    if not sess or sess.get("role") != "admin":
        raise HTTPException(401, "관리자 로그인이 필요합니다")
    return sess["id"]


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def check_admin(login_id: str, password: str) -> int | None:
    with psycopg.connect(database_url(), autocommit=True) as c:
        row = c.execute("SELECT account_id, password_hash FROM admin_accounts WHERE login_id=%s", (login_id,)).fetchone()
    if not row:
        return None
    try:
        _ph.verify(row[1], password)
    except VerifyMismatchError:
        return None
    return row[0]

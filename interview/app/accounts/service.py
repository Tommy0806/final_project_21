"""지원자 계정(CAN-002~004, UI-110~118): 이메일 가입·로그인·내 정보, Google 로그인(OAuth 2.0 코드 + PKCE + state), 시험 지원자로 시작(N83).
- 비밀번호는 argon2 해시만 저장한다. Google 은 sub 만 저장하고 토큰은 저장하지 않는다(N79). 같은 이메일을 자동으로 합치지 않는다.
- 지원자 세션과 관리자 세션은 쿠키 값의 역할로 분리한다(account ↔ admin). 서로의 API 에 닿을 수 없다.
- 오류 문구는 계정 존재 여부를 알려 주지 않는다(로그인)."""
from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
import urllib.parse

import psycopg
from argon2.exceptions import VerifyMismatchError

from app.api.auth import _ph, hash_password
from app.settings import settings

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"01[016789]-?\d{3,4}-?\d{4}")


class AccountError(ValueError):
    def __init__(self, code: str, message: str, field: str | None = None):
        super().__init__(message)
        self.code, self.field = code, field


def norm_phone(p: str) -> str:
    d = re.sub(r"\D", "", p or "")
    return f"{d[:3]}-{d[3:-4]}-{d[-4:]}" if len(d) >= 10 else p


def check_password(pw: str) -> None:
    if len(pw or "") < 8 or not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
        raise AccountError("PASSWORD_RULE", "8자 이상, 영문·숫자를 섞어 주세요", "password")


def _basic(name: str, email: str, phone: str | None) -> tuple[str, str, str | None]:
    errs = []
    name, email = (name or "").strip(), (email or "").strip()
    if not name:
        raise AccountError("FIELD_REQUIRED", "필수 항목입니다.", "name")
    if not EMAIL.fullmatch(email):
        raise AccountError("FORMAT_INVALID", "이메일 형식이 아닙니다.", "email")
    if phone and not PHONE.fullmatch(phone.replace(" ", "")):
        raise AccountError("FORMAT_INVALID", "휴대폰 번호 형식이 아닙니다.", "phone")
    return name, email, norm_phone(phone) if phone else None


def signup(conn: psycopg.Connection, name: str, email: str, phone: str | None, password: str, agree: bool, *, is_test: bool = False) -> int:
    name, email, phone = _basic(name, email, phone)
    check_password(password)
    if not agree:
        raise AccountError("AGREE_REQUIRED", "약관에 동의해 주세요.", "agree")
    if conn.execute("SELECT 1 FROM applicant_accounts WHERE lower(email)=lower(%s) AND left_at IS NULL", (email,)).fetchone():
        raise AccountError("EMAIL_TAKEN", "이미 가입된 이메일입니다. 로그인해 주세요", "email")
    return conn.execute("INSERT INTO applicant_accounts(email,password_hash,name,phone,is_test,terms_agreed_at) VALUES(%s,%s,%s,%s,%s,now()) RETURNING account_id",
                        (email, hash_password(password), name, phone, is_test)).fetchone()[0]


def login(conn: psycopg.Connection, email: str, password: str) -> int:
    row = conn.execute("SELECT account_id, password_hash, google_sub FROM applicant_accounts WHERE lower(email)=lower(%s) AND left_at IS NULL", ((email or "").strip(),)).fetchone()
    if row and row[1] is None and row[2]:
        raise AccountError("GOOGLE_ACCOUNT", "Google로 가입한 계정입니다. Google로 계속하기를 눌러 주세요")
    if not row or row[1] is None:
        _ph.hash("x")                                                         # 계정이 없어도 비슷한 시간이 걸리게 한다
        raise AccountError("LOGIN_FAILED", "이메일 또는 비밀번호가 맞지 않습니다")
    try:
        _ph.verify(row[1], password or "")
    except VerifyMismatchError:
        raise AccountError("LOGIN_FAILED", "이메일 또는 비밀번호가 맞지 않습니다")
    return row[0]


def get(conn: psycopg.Connection, account_id: int) -> dict | None:
    r = conn.execute("SELECT account_id,email,name,phone,google_sub IS NOT NULL,password_hash IS NOT NULL,is_test FROM applicant_accounts WHERE account_id=%s AND left_at IS NULL", (account_id,)).fetchone()
    return {"account_id": r[0], "email": r[1], "name": r[2], "phone": r[3], "google_linked": r[4], "has_password": r[5], "is_test": r[6]} if r else None


def update(conn: psycopg.Connection, account_id: int, name: str | None, phone: str | None) -> dict:
    cur = get(conn, account_id)
    n, _, p = _basic(name if name is not None else cur["name"], cur["email"], phone if phone is not None else cur["phone"])
    conn.execute("UPDATE applicant_accounts SET name=%s, phone=%s WHERE account_id=%s", (n, p, account_id))
    return get(conn, account_id)


def change_password(conn: psycopg.Connection, account_id: int, current: str | None, new: str) -> None:
    row = conn.execute("SELECT password_hash FROM applicant_accounts WHERE account_id=%s", (account_id,)).fetchone()
    if row[0] is not None:
        try:
            _ph.verify(row[0], current or "")
        except VerifyMismatchError:
            raise AccountError("CURRENT_PASSWORD", "지금 비밀번호가 맞지 않습니다", "current")
    check_password(new)
    conn.execute("UPDATE applicant_accounts SET password_hash=%s WHERE account_id=%s", (hash_password(new), account_id))


def leave(conn: psycopg.Connection, account_id: int) -> None:
    """회원 탈퇴. 진행 중인 지원이 있으면 먼저 철회를 안내한다(UI-115)."""
    if conn.execute("SELECT 1 FROM applications WHERE account_id=%s AND status NOT IN('screen_rejected','withdrawn','no_show','final_pass','final_fail')", (account_id,)).fetchone():
        raise AccountError("ACTIVE_APPLICATION", "진행 중인 지원이 있습니다. 먼저 지원을 철회해 주세요")
    conn.execute("UPDATE applicant_accounts SET left_at=now(), password_hash=NULL, google_sub=NULL, name='(탈퇴)', phone=NULL, email='left-'||account_id||'@left.invalid' WHERE account_id=%s", (account_id,))


# ------------------------------------------------------------------ Google(OAuth 2.0 + PKCE + state)
class Provider:
    """제공사 추상화. 시험은 가짜 제공사를 끼운다. 실제 호출은 키가 있을 때만."""

    def authorize_url(self, state: str, challenge: str, redirect_uri: str) -> str:
        q = urllib.parse.urlencode({"client_id": os.environ["GOOGLE_CLIENT_ID"], "redirect_uri": redirect_uri, "response_type": "code", "scope": "openid email profile",
                                    "state": state, "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account"})
        return "https://accounts.google.com/o/oauth2/v2/auth?" + q

    def exchange(self, code: str, verifier: str, redirect_uri: str) -> dict:
        """코드를 사용자 정보로 바꾼다: {sub, email, email_verified, name}. 토큰은 저장하지 않는다."""
        import httpx
        r = httpx.post("https://oauth2.googleapis.com/token", data={"code": code, "client_id": os.environ["GOOGLE_CLIENT_ID"], "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
                                                                    "redirect_uri": redirect_uri, "grant_type": "authorization_code", "code_verifier": verifier}, timeout=15)
        r.raise_for_status()
        u = httpx.get("https://openidconnect.googleapis.com/v1/userinfo", headers={"Authorization": "Bearer " + r.json()["access_token"]}, timeout=15)
        u.raise_for_status()
        j = u.json()
        return {"sub": j["sub"], "email": j.get("email"), "email_verified": bool(j.get("email_verified")), "name": j.get("name") or ""}


_provider: Provider | None = None


def set_provider(p: Provider | None) -> None:
    global _provider
    _provider = p


def provider() -> Provider:
    return _provider or Provider()


def google_enabled() -> bool:
    """키가 없으면 Google 버튼을 숨긴다. 시험의 가짜 제공사가 끼워져 있으면 켠다."""
    return _provider is not None or bool(os.environ.get("GOOGLE_CLIENT_ID") and os.environ.get("GOOGLE_CLIENT_SECRET"))


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def google_login_or_pending(conn: psycopg.Connection, info: dict) -> tuple[str, int | dict]:
    """콜백 뒤 판정. ('login', account_id) | ('pending', 마무리 화면에 쓸 값) | 예외. 같은 이메일을 자동으로 합치지 않는다."""
    if not info.get("email_verified"):
        raise AccountError("EMAIL_UNVERIFIED", "이메일 확인이 끝난 Google 계정으로 다시 시도해 주세요")
    row = conn.execute("SELECT account_id FROM applicant_accounts WHERE google_sub=%s AND left_at IS NULL", (info["sub"],)).fetchone()
    if row:
        return "login", row[0]
    if conn.execute("SELECT 1 FROM applicant_accounts WHERE lower(email)=lower(%s) AND left_at IS NULL", (info["email"],)).fetchone():
        raise AccountError("EMAIL_TAKEN_BY_PASSWORD", "이미 가입된 이메일입니다. 비밀번호로 로그인한 뒤 내 정보에서 Google을 연결해 주세요")
    return "pending", {"sub": info["sub"], "email": info["email"], "name": info.get("name", "")}


def google_complete(conn: psycopg.Connection, pending: dict, name: str, phone: str | None, agree: bool) -> int:
    n, _, p = _basic(name or pending["name"], pending["email"], phone)
    if not agree:
        raise AccountError("AGREE_REQUIRED", "약관에 동의해 주세요.", "agree")
    return conn.execute("INSERT INTO applicant_accounts(email,google_sub,name,phone,terms_agreed_at) VALUES(%s,%s,%s,%s,now()) RETURNING account_id",
                        (pending["email"], pending["sub"], n, p)).fetchone()[0]


def google_link(conn: psycopg.Connection, account_id: int, info: dict) -> None:
    if not info.get("email_verified"):
        raise AccountError("EMAIL_UNVERIFIED", "이메일 확인이 끝난 Google 계정으로 다시 시도해 주세요")
    other = conn.execute("SELECT account_id FROM applicant_accounts WHERE google_sub=%s", (info["sub"],)).fetchone()
    if other and other[0] != account_id:
        raise AccountError("GOOGLE_TAKEN", "이 Google 계정은 다른 계정에 연결돼 있습니다")
    conn.execute("UPDATE applicant_accounts SET google_sub=%s WHERE account_id=%s", (info["sub"], account_id))


def google_unlink(conn: psycopg.Connection, account_id: int) -> None:
    if conn.execute("SELECT password_hash FROM applicant_accounts WHERE account_id=%s", (account_id,)).fetchone()[0] is None:
        raise AccountError("NO_PASSWORD", "비밀번호가 있는 계정만 해제할 수 있습니다")
    conn.execute("UPDATE applicant_accounts SET google_sub=NULL WHERE account_id=%s", (account_id,))


# ------------------------------------------------------------------ 시험 지원자(N83)
def test_account(conn: psycopg.Connection, name: str | None = None) -> int:
    """가입 절차 없이 새 계정. 같은 사람을 여러 번 골라도 매번 새 계정이다. 이메일은 닿지 않는 시험용 주소."""
    tag = secrets.token_hex(4)
    return conn.execute("INSERT INTO applicant_accounts(email,password_hash,name,phone,is_test,terms_agreed_at) VALUES(%s,%s,%s,%s,true,now()) RETURNING account_id",
                        (f"test-{tag}@test.invalid", hash_password(secrets.token_urlsafe(12)), name or "시험 지원자", None)).fetchone()[0]

"""지원자 계정(CAN-002~004)과 지원서(CAN-005, APP-01~46): 가입·로그인·Google·세션 분리·시험 지원자·초안·PDF·검증·제출·수정·잠금·철회."""
import io
import json
import pathlib
import re

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.accounts import service as acc
from app.graph.runner import S2Runner
from app.main import create_app
from app.service.orchestrator import Orchestrator
from conftest import DB, delete_deletion_log

FIX = pathlib.Path(__file__).resolve().parent.parent.parent / "fixtures"


def purge_accounts(conn):
    ids = [r[0] for r in conn.execute("SELECT account_id FROM applicant_accounts").fetchall()]
    conn.execute("ALTER TABLE resume_revisions DISABLE TRIGGER resume_revisions_append")
    conn.execute("DELETE FROM resume_revisions WHERE application_id IN (SELECT application_id FROM applications WHERE account_id IS NOT NULL)")
    conn.execute("ALTER TABLE resume_revisions ENABLE TRIGGER resume_revisions_append")
    conn.execute("DELETE FROM validation_log")
    conn.execute("DELETE FROM application_drafts")
    apps = [r[0] for r in conn.execute("SELECT application_id FROM applications WHERE account_id IS NOT NULL").fetchall()]
    cands = [r[0] for r in conn.execute("SELECT candidate_id FROM applications WHERE account_id IS NOT NULL").fetchall()]
    for t in ("applicant_consents", "resumes", "screening_filters", "resume_text_units", "applicant_notice"):
        if apps:
            conn.execute(f"DELETE FROM {t} WHERE application_id = ANY(%s)", (apps,))
    if apps:
        conn.execute("DELETE FROM applications WHERE application_id = ANY(%s)", (apps,))
    if cands:
        conn.execute("DELETE FROM candidate_pii WHERE candidate_id = ANY(%s)", (cands,))
        conn.execute("DELETE FROM candidates WHERE candidate_id = ANY(%s)", (cands,))
    delete_deletion_log(conn, "posting_code='JP-T-01'", ())
    conn.execute("DELETE FROM applicant_accounts")


@pytest.fixture()
def env(seeded):
    conn = seeded
    purge_accounts(conn)
    conn.execute("UPDATE job_postings SET apply_until=now()+interval '5 days', edit_until=now()+interval '11 days', screen_start_at=now()+interval '12 days' WHERE posting_code='JP-T-01'")
    # 시험 지원자(JSON)가 지원하는 공고(JP-BE-01·03)는 접수 중이어야 한다: 데모 시드는 코딩 단계 날짜라서 시험이 접수 날짜로 맞춘다(날짜 7개를 순서대로)
    conn.execute("""UPDATE job_postings SET apply_until=now()+interval '5 days', edit_until=now()+interval '11 days', screen_start_at=now()+interval '12 days', screen_due_at=now()+interval '19 days',
                      exam_from=now()+interval '19 days', close_at=now()+interval '40 days', announce_at=now()+interval '47 days' WHERE posting_code IN ('JP-BE-01','JP-BE-03')""")
    runner = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    orch = Orchestrator(runner)
    client = TestClient(create_app(orch, start_watcher=False))
    client.__enter__()
    yield type("E", (), {"c": client, "db": conn, "orch": orch, "runner": runner})
    client.__exit__(None, None, None)
    acc.set_provider(None)
    purge_accounts(conn)
    orch.close()
    runner.close()


def new_client(env):
    c = TestClient(create_app(env.orch, start_watcher=False))
    c.__enter__()
    return c


GOOD = {"name": "한가람", "email": "garam@example.com", "phone": "010-1234-5678", "password": "pass1234", "agree": True}


def signup(c, **kw):
    return c.post("/api/auth/signup", json={**GOOD, **kw})


def signup_as(c, email, **kw):
    return c.post("/api/auth/signup", json={**GOOD, "email": email, **kw})


# ---------------------------------------------------------------------------------------------------- 가입·로그인·내 정보
def test_UI110_signup_rules_duplicate_and_login_messages(env):
    c = env.c
    assert signup(c).status_code == 201 and c.get("/api/me").json()["email"] == "garam@example.com"
    r = signup(new_client(env))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "EMAIL_TAKEN" and "이미 가입된 이메일" in r.json()["detail"]["message"]
    for bad, code in (({"password": "short1"}, "PASSWORD_RULE"), ({"password": "onlyletters"}, "PASSWORD_RULE"), ({"email": "x@y"}, "FORMAT_INVALID"),
                      ({"phone": "02-123"}, "FORMAT_INVALID"), ({"agree": False}, "AGREE_REQUIRED"), ({"name": " "}, "FIELD_REQUIRED")):
        r = signup_as(new_client(env), f"u{abs(hash(code + str(bad)))}@example.com", **{k: v for k, v in bad.items() if k != "email"}) if "email" not in bad else signup(new_client(env), **bad)
        assert r.status_code == 422 and r.json()["detail"]["code"] == code, (bad, r.json())
    assert "8자 이상, 영문·숫자를 섞어 주세요" in signup_as(new_client(env), "z@example.com", password="abc").json()["detail"]["message"]
    # 로그인: 어느 쪽이 틀렸는지 말하지 않는다
    other = new_client(env)
    a = other.post("/api/auth/login", json={"email": "garam@example.com", "password": "wrong1234"})
    b = other.post("/api/auth/login", json={"email": "nobody@example.com", "password": "pass1234"})
    assert a.status_code == b.status_code == 401 and a.json()["detail"]["message"] == b.json()["detail"]["message"] == "이메일 또는 비밀번호가 맞지 않습니다"
    assert other.post("/api/auth/login", json={"email": "GARAM@example.com", "password": "pass1234"}).status_code == 200
    pw = env.db.execute("SELECT password_hash FROM applicant_accounts WHERE email='garam@example.com'").fetchone()[0]
    assert pw.startswith("$argon2")                                                                       # argon2 해시만 저장(DB-63)


def test_UI113_me_update_password_leave(env):
    c = env.c
    signup(c)
    assert c.put("/api/me", json={"name": "한가람2", "phone": "01099998888"}).json()["phone"] == "010-9999-8888"
    assert c.put("/api/me", json={"phone": "abc"}).status_code == 422
    r = c.post("/api/me/password", json={"current": "nope", "new": "newpass123"})
    assert r.status_code == 422 and r.json()["detail"]["message"] == "지금 비밀번호가 맞지 않습니다"
    assert c.post("/api/me/password", json={"current": "pass1234", "new": "newpass123"}).status_code == 200
    assert new_client(env).post("/api/auth/login", json={"email": "garam@example.com", "password": "newpass123"}).status_code == 200
    assert c.post("/api/me/leave").status_code == 200 and c.get("/api/me").status_code == 401             # 탈퇴
    assert env.db.execute("SELECT email FROM applicant_accounts").fetchone()[0].endswith("@left.invalid")  # 개인정보는 남기지 않는다


def test_N62_sessions_are_separated_between_applicant_and_admin(env):
    from app.api import auth
    env.db.execute("INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES('sep.hr',%s,'분리') ON CONFLICT(login_id) DO NOTHING", (auth.hash_password("pw-1234"),))
    try:
        c = env.c
        signup(c)
        assert c.get("/api/admin/me").status_code == 401 and c.get("/api/admin/final").status_code == 401        # 지원자 세션으로 관리자 API 에 닿을 수 없다
        adm = new_client(env)
        assert adm.post("/api/admin/login", json={"login_id": "sep.hr", "password": "pw-1234"}).status_code == 200
        assert adm.get("/api/me").status_code == 401 and adm.get("/api/site/my-draft").status_code == 401        # 관리자 세션으로 지원자 API 에 닿을 수 없다
        assert adm.get("/api/admin/me").status_code == 200
    finally:
        env.db.execute("DELETE FROM admin_accounts WHERE login_id='sep.hr'")


def test_UI08_applicant_and_admin_cookies_are_separate_and_coexist(env):
    """UI-08: 지원자 쿠키와 관리자 쿠키가 따로다. 같은 브라우저에서 둘 다 로그인해도 서로 덮지 않고, 한쪽 쿠키로 다른 쪽 경로에 닿을 수 없다."""
    from app.api import auth
    from app.settings import settings
    assert (auth.APPLICANT_COOKIE, auth.ADMIN_COOKIE) == (settings()["web"]["cookie_applicant"], settings()["web"]["cookie_admin"])   # 이름은 설정에(R8)
    assert auth.APPLICANT_COOKIE != auth.ADMIN_COOKIE
    env.db.execute("INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES('ui08.hr',%s,'분리') ON CONFLICT(login_id) DO NOTHING", (auth.hash_password("pw-1234"),))
    try:
        both = new_client(env)                                                                                   # 같은 브라우저
        assert signup(both).status_code == 201
        assert both.post("/api/admin/login", json={"login_id": "ui08.hr", "password": "pw-1234"}).status_code == 200
        assert set(both.cookies.keys()) >= {auth.APPLICANT_COOKIE, auth.ADMIN_COOKIE}
        assert both.get("/api/me").status_code == 200 and both.get("/api/admin/me").status_code == 200           # 관리자 로그인이 지원자 세션을 덮지 않는다
        assert both.post("/api/admin/logout").status_code == 200
        assert both.get("/api/admin/me").status_code == 401 and both.get("/api/me").status_code == 200           # 관리자만 나갔다
        # 쿠키 값을 바꿔 넣어도 통하지 않는다(서명 salt 가 다르다)
        app_tok, adm_tok = auth.issue("account", 1), auth.issue("admin", 1)
        assert auth.read_admin(app_tok) is None and auth.read(adm_tok) is None
        x = new_client(env)
        x.cookies.set(auth.ADMIN_COOKIE, app_tok)
        assert x.get("/api/admin/me").status_code == 401                                                         # 지원자 세션 값을 관리자 쿠키에 넣어도 거절
        y = new_client(env)
        y.cookies.set(auth.APPLICANT_COOKIE, adm_tok)
        assert y.get("/api/me").status_code == 401 and y.get("/api/me/applications").status_code == 401         # 관리자 세션 값을 지원자 쿠키에 넣어도 거절
    finally:
        env.db.execute("DELETE FROM admin_accounts WHERE login_id='ui08.hr'")


# ---------------------------------------------------------------------------------------------------- Google
class FakeGoogle(acc.Provider):
    def __init__(self, **info):
        self.info = {"sub": "g-123", "email": "gg@example.com", "email_verified": True, "name": "구글 이름", **info}
        self.last = None

    def authorize_url(self, state, challenge, redirect_uri):
        self.last = {"state": state, "challenge": challenge, "redirect": redirect_uri}
        return "https://accounts.example/auth?state=" + state

    def exchange(self, code, verifier, redirect_uri):
        import base64, hashlib
        assert base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode() == self.last["challenge"]      # PKCE 검증
        return self.info


def google_round(c, prov, **kw):
    r = c.get("/api/auth/social/google/start", follow_redirects=False)
    assert r.status_code in (302, 307) and "state=" in r.headers["location"]
    return c.get("/api/auth/social/google/callback", params={"code": "abc", "state": kw.get("state", prov.last["state"])}, follow_redirects=False)


def test_UI111_google_first_time_finalize_then_second_time_direct_login(env, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)                                                       # 실제 키가 설정돼 있어도 이 시험은 키 없는 상태에서 시작한다
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    c = env.c
    assert c.get("/api/auth/config").json()["google"] is False and c.get("/api/auth/social/google/start", follow_redirects=False).status_code == 404   # 키가 없으면 숨김
    prov = FakeGoogle()
    acc.set_provider(prov)
    assert c.get("/api/auth/config").json()["google"] is True
    r = google_round(c, prov)
    assert r.headers["location"] == "/signup/social"                                                          # 처음이면 마무리 화면
    assert env.db.execute("SELECT count(*) FROM applicant_accounts").fetchone()[0] == 0                       # 마무리를 닫고 나가면 계정이 만들어지지 않는다
    assert c.get("/api/auth/social/pending").json() == {"name": "구글 이름", "email": "gg@example.com"}
    assert c.post("/api/auth/social/complete", json={"phone": "01011112222", "agree": False}).status_code == 422
    r = c.post("/api/auth/social/complete", json={"name": "고친 이름", "phone": "01011112222", "agree": True})
    assert r.status_code == 201 and c.get("/api/me").json()["google_linked"] is True and c.get("/api/me").json()["has_password"] is False
    again = new_client(env)
    r2 = google_round(again, prov)
    assert r2.headers["location"] == "/me/applications" and again.get("/api/me").status_code == 200           # 두 번째는 바로 로그인
    assert env.db.execute("SELECT count(*) FROM applicant_accounts").fetchone()[0] == 1


def test_UI111_google_state_mismatch_unverified_same_email_cancel_and_unlink(env):
    prov = FakeGoogle()
    acc.set_provider(prov)
    c = env.c
    c.get("/api/auth/social/google/start", follow_redirects=False)
    bad = c.get("/api/auth/social/google/callback", params={"code": "abc", "state": "forged"}, follow_redirects=False)
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "STATE_MISMATCH"                          # state 불일치 거절
    c.get("/api/auth/social/google/start", follow_redirects=False)
    cancel = c.get("/api/auth/social/google/callback", params={"error": "access_denied"}, follow_redirects=False)
    assert cancel.headers["location"] == "/login?msg=google_cancelled"
    prov.info["email_verified"] = False
    assert "EMAIL_UNVERIFIED" in google_round(new_client(env), prov).headers["location"]
    prov.info.update(email_verified=True, email="garam@example.com")
    signup(new_client(env))                                                                                     # 같은 이메일의 비밀번호 계정이 이미 있다
    r = google_round(new_client(env), prov)
    assert "EMAIL_TAKEN_BY_PASSWORD" in r.headers["location"]                                                   # 자동으로 합치지 않는다
    assert env.db.execute("SELECT count(*) FROM applicant_accounts").fetchone()[0] == 1
    # 연결·해제: 비밀번호 계정은 Google 을 연결하고 해제할 수 있고, Google 전용 계정은 해제할 수 없다
    pw = new_client(env)
    pw.post("/api/auth/login", json={"email": "garam@example.com", "password": "pass1234"})
    pw.get("/api/auth/social/google/start", params={"link": "true"}, follow_redirects=False)
    assert pw.get("/api/auth/social/google/callback", params={"code": "x", "state": prov.last["state"]}, follow_redirects=False).headers["location"].startswith("/me")
    assert pw.get("/api/me").json()["google_linked"] and pw.post("/api/me/google/unlink").status_code == 200
    prov.info.update(sub="g-999", email="only@example.com")
    go = new_client(env)
    google_round(go, prov)
    go.post("/api/auth/social/complete", json={"phone": "01011112222", "agree": True})
    assert go.post("/api/me/google/unlink").status_code == 409                                                  # Google 전용 계정은 해제 불가
    other = new_client(env)
    other.post("/api/auth/login", json={"email": "garam@example.com", "password": "pass1234"})
    other.get("/api/auth/social/google/start", params={"link": "true"}, follow_redirects=False)
    r = other.get("/api/auth/social/google/callback", params={"code": "x", "state": prov.last["state"]}, follow_redirects=False)   # 이미 다른 계정에 연결된 Google
    assert env.db.execute("SELECT count(*) FROM applicant_accounts WHERE google_sub='g-999'").fetchone()[0] == 1
    pw2 = new_client(env)
    login = pw2.post("/api/auth/login", json={"email": "only@example.com", "password": "whatever1"})
    assert login.status_code == 401 and "Google로 가입한 계정입니다" in login.json()["detail"]["message"]


# ---------------------------------------------------------------------------------------------------- 시험 지원자로 시작
def test_UI116_117_test_start_new_json_pdf_and_off_switch(env, monkeypatch):
    c = env.c
    fx = c.get("/api/test/fixtures").json()
    assert len(fx["json"]) == 19 and len(fx["pdf"]) == 19                                                       # 38명
    r = c.post("/api/auth/test-start", json={"kind": "new"})
    assert r.status_code == 201 and r.json()["draft"] is None and c.get("/api/me").json()["is_test"] is True
    a = env.db.execute("SELECT count(*) FROM applicant_accounts").fetchone()[0]
    assert new_client(env).post("/api/auth/test-start", json={"kind": "json", "code": "N15"}).status_code == 201
    j2 = new_client(env).post("/api/auth/test-start", json={"kind": "json", "code": "N15"})
    assert j2.status_code == 201 and env.db.execute("SELECT count(*) FROM applicant_accounts").fetchone()[0] == a + 2    # 같은 사람을 다시 골라도 새 계정
    d = j2.json()["draft"]
    assert d["source"] == "fixture" and d["form"]["pii"]["name"] == "백지훈" and d["consent_external"] is None                # 채워진 지원서, 동의는 직접 고른다
    assert "posting_code" not in d and d["posting_id"] and "JP-" not in json.dumps(j2.json())                     # 공고 코드는 지원자 응답에 없다(N64·DOC-98)
    pdf = new_client(env).post("/api/auth/test-start", json={"kind": "pdf", "code": "P10"})
    assert pdf.status_code == 201 and pdf.json()["draft"]["extract_status"] == "done" and pdf.json()["draft"]["auto_fields"]    # PDF 가 올라가 추출된 상태
    assert env.db.execute("SELECT email FROM applicant_accounts WHERE is_test LIMIT 1").fetchone()[0].endswith("@test.invalid")
    from app import settings as S
    s = S.settings()
    monkeypatch.setitem(s, "test_mode", False)                                                                  # 시험 모드가 꺼지면 버튼도 API 도 없다
    assert new_client(env).post("/api/auth/test-start", json={"kind": "new"}).status_code == 404
    assert new_client(env).get("/api/test/fixtures").status_code == 404
    assert new_client(env).get("/api/auth/config").json()["test_mode"] is False


def test_UI116_test_start_posting_override_for_demo_recording(env, monkeypatch):
    """시험 모드 전용: 가상 지원자(JSON·PDF)를 파일의 공고 대신 고른 공고(방금 게시한 공고)에 지원시킨다(tools/demo_record.py).
    공고는 내부 코드나 공개 번호로 고를 수 있고, 없는 공고는 거절한다. 고르지 않으면 지금처럼 파일의 공고다. 시험 모드가 꺼지면 API 가 없다."""
    pub = env.db.execute("SELECT public_id FROM job_postings WHERE posting_code='JP-T-01'").fetchone()[0]
    where = lambda r: env.db.execute("SELECT posting_code FROM application_drafts WHERE draft_id=%s", (r.json()["draft"]["draft_id"],)).fetchone()[0]
    j = new_client(env).post("/api/auth/test-start", json={"kind": "json", "code": "N15", "posting_code": "JP-T-01"})
    assert j.status_code == 201 and where(j) == "JP-T-01" and j.json()["draft"]["posting_id"] == pub
    assert j.json()["draft"]["form"]["pii"]["name"] == "백지훈" and "JP-" not in json.dumps(j.json())          # 지원서는 그 사람 것, 공고 코드는 응답에 없다
    by_pub = new_client(env).post("/api/auth/test-start", json={"kind": "json", "code": "N15", "posting_code": pub})
    assert by_pub.status_code == 201 and where(by_pub) == "JP-T-01"                                                 # 지원하기 주소(/jobs/{공개 번호}/apply)의 번호로도
    pdf = new_client(env).post("/api/auth/test-start", json={"kind": "pdf", "code": "P10", "posting_code": "JP-T-01"})
    assert pdf.status_code == 201 and where(pdf) == "JP-T-01"
    plain = new_client(env).post("/api/auth/test-start", json={"kind": "json", "code": "N15"})
    assert plain.status_code == 201 and where(plain) == "JP-BE-03"                                                # 고르지 않으면 파일의 공고
    assert new_client(env).post("/api/auth/test-start", json={"kind": "json", "code": "N15", "posting_code": "JP-NONE-99"}).status_code == 404
    from app import settings as S
    monkeypatch.setitem(S.settings(), "test_mode", False)
    assert new_client(env).post("/api/auth/test-start", json={"kind": "json", "code": "N15", "posting_code": "JP-T-01"}).status_code == 404

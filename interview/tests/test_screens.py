"""화면 12개와 화면 API 시험: CAN-007·008·009, ADM-001·025·030·033·034·035."""
import json
import pathlib
import time

import cv2
import numpy as np
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api import auth
from app.graph.runner import S2Runner
from app.main import create_app
from app.service.orchestrator import Orchestrator
from conftest import DB, add_application, seed_case

ROOT = pathlib.Path(__file__).resolve().parent.parent
FACE = ROOT / "data" / "face_a.png"
PAGES = ["/", "/login", "/signup", "/signup/social", "/me", "/jobs", "/jobs/JP-T-01/apply", "/dev", "/me/applications", "/interview/1/guide", "/interview/1/precheck", "/interview/1/ready", "/interview/1/live", "/interview/1/done",
         "/admin/login", "/admin/applicants", "/admin/applicants/1", "/admin/results", "/admin/results/1/coding", "/admin/results/1/interview",
         "/admin/results/1/summary", "/admin/postings/JP-T-01/interview-setting", "/admin/pending/문서 올리기"]


@pytest.fixture()
def env(seeded):
    runner = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    orch = Orchestrator(runner)
    orch.rd.flushdb()
    client = TestClient(create_app(orch, start_watcher=False))
    client.__enter__()
    assert client.post("/api/test/login", json={"application_id": seeded.aid}).status_code == 200
    yield type("E", (), {"c": client, "orch": orch, "aid": seeded.aid, "db": seeded})
    client.__exit__(None, None, None)
    orch.close(); runner.close()


def set_dates(db, apply_days_ago=15):
    """접수 마감 T 를 기준으로 날짜 7개를 채운다(T+6, +7, +14, +14~+35, +42)."""
    db.execute("""UPDATE job_postings SET apply_until=now()-make_interval(days=>%s), edit_until=now()-make_interval(days=>%s)+interval '6 days',
                  screen_start_at=now()-make_interval(days=>%s)+interval '7 days', screen_due_at=now()-make_interval(days=>%s)+interval '14 days',
                  exam_from=now()-make_interval(days=>%s)+interval '14 days', close_at=now()-make_interval(days=>%s)+interval '35 days',
                  announce_at=now()-make_interval(days=>%s)+interval '42 days' WHERE posting_code='JP-T-01'""", (apply_days_ago,) * 7)


@pytest.mark.parametrize("path", PAGES)
def test_every_screen_is_served(env, path):
    r = env.c.get(path)
    assert r.status_code == 200 and "<html" in r.text and "정돌테크" in r.text


def test_static_assets_are_served(env):
    for f in ("light.css", "admin.css", "admin.js", "common.js", "app.css"):
        assert env.c.get(f"/static/{f}").status_code == 200


# ----------------------------------------------------------------------------- 지원자 화면
def test_CAN007_status_card_dates_and_next_action_follow_the_server_clock(conn):
    s = seed_case(conn, status="coding")
    runner = S2Runner(DB); orch = Orchestrator(runner)
    try:
        c = TestClient(create_app(orch, start_watcher=False)); c.__enter__()
        c.post("/api/test/login", json={"application_id": s.aid})
        set_dates(s, 15)                                                         # 응시 기간(T+14~T+35) 안
        d = c.get("/api/me/applications").json()["items"][0]
        assert d["title"] == "백엔드 개발 신입 모집" and "JP-T-01" not in json.dumps(d, ensure_ascii=False)   # 공고 코드 대신 제목(UI-05)
        assert [t["label"] for t in d["timeline"]] == ["접수 마감", "수정 마감", "1차 결과", "응시 기간", "최종 발표"]
        assert d["next"]["button"]["label"] == "응시하기" and d["next"]["button"]["href"].endswith("/guide") and "일 남음" in d["next"]["sub"]
        set_dates(s, 10)                                                         # 응시 기간 전(T+10)
        d = c.get("/api/me/applications").json()["items"][0]
        assert d["next"]["button"] is None and "부터입니다" in d["next"]["sub"]
        set_dates(s, 40)                                                         # 응시 기간이 끝남
        d = c.get("/api/me/applications").json()["items"][0]
        assert d["next"]["button"] is None and "끝났습니다" in d["next"]["title"]
        low = json.dumps(d, ensure_ascii=False)
        assert "score" not in low and "점수" not in d["next"]["sub"]               # 점수·AI 결론은 보이지 않는다
        n = c.get("/api/me/notifications").json()
        assert n["items"] and n["stored"] is True                                   # 안내 표가 생겨 저장된 사이트 알림을 함께 보여 준다(0003)
        c.__exit__(None, None, None)
    finally:
        orch.close(); runner.close()


def test_CAN007_requires_login(env):
    anon = TestClient(create_app(env.orch, start_watcher=False))
    assert anon.get("/api/me/applications").status_code == 401


def test_CAN008_guide_info_eligibility_and_window(conn):
    s = seed_case(conn, status="coding")
    runner = S2Runner(DB); orch = Orchestrator(runner)
    try:
        c = TestClient(create_app(orch, start_watcher=False)); c.__enter__()
        c.post("/api/test/login", json={"application_id": s.aid})
        set_dates(s, 15)
        g = c.get(f"/api/interview/{s.aid}/guide-info").json()
        assert g["eligible"] and g["can_start"] and g["days_left"] is not None and not g["ended"]
        set_dates(s, 10)
        g = c.get(f"/api/interview/{s.aid}/guide-info").json()
        assert g["before_window"] and not g["can_start"]                            # 응시 기간 전: 시작 버튼 꺼짐
        set_dates(s, 40)
        g = c.get(f"/api/interview/{s.aid}/guide-info").json()
        assert g["ended"] and not g["can_start"]
        c.__exit__(None, None, None)
    finally:
        orch.close(); runner.close()


def test_CAN008_non_passed_account_is_not_eligible(conn):
    s = seed_case(conn, status="submitted")
    runner = S2Runner(DB); orch = Orchestrator(runner)
    try:
        c = TestClient(create_app(orch, start_watcher=False)); c.__enter__()
        c.post("/api/test/login", json={"application_id": s.aid})
        assert c.get(f"/api/interview/{s.aid}/guide-info").json()["eligible"] is False   # 화면이 지원 현황으로 돌려보낸다
        c.__exit__(None, None, None)
    finally:
        orch.close(); runner.close()


@pytest.fixture()
def face_bytes():
    if not FACE.exists():
        from skimage import data
        cv2.imwrite(str(FACE), cv2.cvtColor(data.astronaut(), cv2.COLOR_RGB2BGR))
    ok, buf = cv2.imencode(".jpg", cv2.imread(str(FACE)))
    return buf.tobytes()


def jpg(img):
    return cv2.imencode(".jpg", img)[1].tobytes()


def test_CAN009_frame_check_counts_faces_in_memory(env, face_bytes):
    r = lambda b: env.c.post(f"/api/interview/{env.aid}/frame-check", files={"file": ("f.jpg", b, "image/jpeg")})
    assert r(face_bytes).json() == {"faces": 1}
    assert r(jpg(np.full((240, 320, 3), 127, np.uint8))).json() == {"faces": 0}
    two = np.hstack([cv2.imread(str(FACE)), cv2.imread(str(FACE))])
    assert r(jpg(two)).json() == {"faces": 2}
    assert r(b"not an image").status_code == 422


def test_FR01_identity_test_applicant_skipped_and_recorded(env, face_bytes):
    r = env.c.post(f"/api/interview/{env.aid}/identity", files={"file": ("f.jpg", face_bytes, "image/jpeg")}).json()
    assert r["status"] == "skipped_no_reference"                                    # 시험 지원자: 기준 사진 없음(결정 11-15)


def test_FR01_FR02_FR03_identity_with_reference_photo_consent_and_fallback(conn, face_bytes):
    s = seed_case(conn)
    conn.execute("UPDATE applications SET is_test=false WHERE application_id=%s", (s.aid,))        # 실제 지원자처럼
    conn.execute("UPDATE candidate_pii SET photo_path=%s WHERE candidate_id=(SELECT candidate_id FROM applications WHERE application_id=%s)",
                 (str(FACE), s.aid))
    runner = S2Runner(DB); orch = Orchestrator(runner)
    try:
        app = create_app(orch, start_watcher=False)
        auth_cookie = auth.issue("applicant", s.aid)
        c = TestClient(app); c.__enter__(); c.cookies.set(auth.APPLICANT_COOKIE, auth_cookie)
        post = lambda: c.post(f"/api/interview/{s.aid}/identity", files={"file": ("f.jpg", face_bytes, "image/jpeg")}).json()
        assert post()["status"] == "human_review"                                   # 동의 없이는 인증을 호출하지 않는다 → 사람 확인(FR-02·03)
        conn.execute("INSERT INTO applicant_consents(application_id,kind,agreed) VALUES(%s,'biometric',true)", (s.aid,))
        r = post()
        assert r["status"] == "verified" and r["model"] == "ArcFace" and r["distance"] < r["threshold"]   # 증명사진과 같은 사람
        stored = json.loads(orch.rd.get(f"identity:{s.aid}"))
        assert stored["status"] == "verified"
        c.__exit__(None, None, None)
    finally:
        orch.close(); runner.close()


def test_FR08_device_detail_identity_comes_from_the_server_not_the_screen(env):
    env.orch.rd.set(f"identity:{env.aid}", json.dumps({"status": "skipped_no_reference"}), ex=600)
    env.c.post(f"/api/interview/{env.aid}/consent", json={"external_ai": True})
    env.c.post(f"/api/interview/{env.aid}/prepare")
    t0 = time.time()
    while time.time() - t0 < 60 and env.c.get(f"/api/interview/{env.aid}/state").json()["stage"] != "device_check":
        time.sleep(0.4)
    env.c.post(f"/api/interview/{env.aid}/device", json={"ok": True, "detail": {"identity": {"status": "verified"}}})   # 화면이 거짓 값을 보내도
    t0 = time.time()
    while time.time() - t0 < 90 and env.c.get(f"/api/interview/{env.aid}/state").json()["stage"] != "ready":
        time.sleep(0.5)
    d = env.db.execute("SELECT detail->'identity'->>'status' FROM device_check WHERE application_id=%s AND ok", (env.aid,)).fetchone()[0]
    assert d == "skipped_no_reference"                                              # 서버가 잰 값만 기록된다
    st = env.db.execute("SELECT settings->'identity'->>'status' FROM interview_session WHERE application_id=%s", (env.aid,)).fetchone()[0]
    assert st == "skipped_no_reference"


# ----------------------------------------------------------------------------- 관리자 화면
@pytest.fixture()
def admin(env):
    env.db.execute("INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES('test.hr',%s,'시험담당') ON CONFLICT(login_id) DO NOTHING",
                   (auth.hash_password("pw-1234"),))
    a = TestClient(create_app(env.orch, start_watcher=False)); a.__enter__()
    try:
        assert a.post("/api/admin/login", json={"login_id": "test.hr", "password": "pw-1234"}).status_code == 200
        yield a, env
    finally:
        a.__exit__(None, None, None)
        env.db.execute("DELETE FROM admin_accounts WHERE login_id='test.hr'")


def test_ADM001_login_errors_and_session_separation(env):
    env.db.execute("INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES('test.hr',%s,'시험담당') ON CONFLICT(login_id) DO NOTHING", (auth.hash_password("pw-1234"),))
    try:
        anon = TestClient(create_app(env.orch, start_watcher=False))
        assert anon.get("/api/admin/me").status_code == 401
        assert anon.post("/api/admin/login", json={"login_id": "test.hr", "password": "틀림"}).status_code == 401
        assert env.c.get("/api/admin/me").status_code == 401                         # 지원자 세션으로는 관리자 API 불가(관리자 로그인으로 보냄)
        assert anon.post("/api/admin/login", json={"login_id": "test.hr", "password": "pw-1234"}).status_code == 200
        me = anon.get("/api/admin/me").json()
        assert me["name"] == "시험담당" and me["test_mode"] is True                # 시험 모드 띠
        assert anon.post("/api/admin/test-login").status_code == 200               # 시험 계정으로 바로 로그인
        anon.post("/api/admin/logout")
        assert anon.get("/api/admin/me").status_code == 401
    finally:
        env.db.execute("DELETE FROM admin_accounts WHERE login_id='test.hr'")


def test_ADM025_interview_setting_is_read_only_and_matches_config(admin):
    a, env = admin
    s = a.get("/api/admin/postings/JP-T-01/interview-setting").json()
    from app.settings import settings
    cfg = settings()["s2"]
    assert s["locked"] is True and s["questions"]["total"] == cfg["total_items"] == 10 and s["branch"]["pass"] == cfg["pass_score"] == 70
    assert s["branch"]["fail"] == 40 and s["branch"]["ce_min"] == cfg["ce_min"] and s["time"]["silent_nontech"] == 6   # 값은 설정에서 읽는다(R8)
    assert a.put("/api/admin/postings/JP-T-01/interview-setting", json={}).status_code in (404, 405)                   # 바꿀 수 없다


def test_ADM030_applicant_list_and_resume_detail(admin):
    a, env = admin
    other = add_application(env.db)
    lst = a.get("/api/admin/applications").json()
    ids = [i["application_id"] for i in lst["items"]]
    assert env.aid in ids and other in ids and lst["count"] >= 2
    me = next(i for i in lst["items"] if i["application_id"] == env.aid)
    assert me["is_test"] is True and me["name"] == "홍길동" and me["ai_first"] is None
    only = a.get("/api/admin/applications", params={"status": "interview"}).json()["items"]
    assert all(i["status"] == "interview" for i in only)
    d = a.get(f"/api/admin/applications/{env.aid}").json()
    assert d["pii"]["name"] == "홍길동" and d["pii"]["email"] == "hong@example.com"                                    # 관리자는 인적사항을 본다
    assert d["resume"]["careers"] and "pii" not in d["resume"] and d["revisions"]
    assert a.get("/api/admin/applications/999999999").status_code == 404
    anon = TestClient(create_app(env.orch, start_watcher=False))
    assert anon.get("/api/admin/applications").status_code == 401


def test_ADM033_034_035_tabs_data_and_no_total_score(admin):
    a, env = admin
    from test_summary_and_ops import run_full
    run_full(env.db)
    h = a.get(f"/api/admin/results/{env.aid}/header").json()
    assert h["application_id"] == env.aid and h["is_test"] is True and h["posting_code"] == "JP-T-01"
    assert any(i["application_id"] == env.aid for i in a.get("/api/admin/results").json()["items"])
    iv = a.get(f"/api/admin/interviews/{env.aid}").json()
    assert iv["started"] and iv["cards"]["tech_score"] is not None
    cod = a.get(f"/api/admin/results/{env.aid}/coding").json()
    assert cod["recorded"] is False and cod["handoff_to_interview"]["band"] == "중"                                     # 코딩이 없음을 숨기지 않는다
    sm = a.get(f"/api/admin/results/{env.aid}/summary").json()
    assert "total" not in sm and "total_score" not in sm and "합치거나 가중하지" in sm["no_total_note"]                 # 종합 점수 없음(R3)
    assert sm["ai_recommendation"] is None and sm["interview"]["threshold"] == 70                                        # AI 추천은 S3 전이라 비어 있다
    assert sm["interview"]["tech_score"] == iv["cards"]["tech_score"] and sm["coding"]["q3_scaled"] is None
    assert sm["decision"] is None                                                        # 담당자 결정이 아직 없다(S3 이후 값은 {decision, reason, at})
    for p in ("/api/admin/results", f"/api/admin/results/{env.aid}/summary", f"/api/admin/results/{env.aid}/coding", f"/api/admin/results/{env.aid}/header"):
        assert TestClient(create_app(env.orch, start_watcher=False)).get(p).status_code == 401

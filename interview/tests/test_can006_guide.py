"""CAN-006 1차 서류 결과(UI-133)와 CAN-008 안내 화면의 코딩 시작 연결."""
import json

import pytest
from fastapi.testclient import TestClient

from app.api import auth
from app.graph.runner import S2Runner
from app.main import create_app
from app.service.orchestrator import Orchestrator
from conftest import DB

SECRET_WORDS = ("score", "q3", "reason", "evaluation", "similarity", "llm", "점수", "근거")


@pytest.fixture()
def client(seeded):
    runner = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    orch = Orchestrator(runner)
    c = TestClient(create_app(orch, start_watcher=False))
    c.__enter__()
    seeded.execute("UPDATE job_postings SET public_id='pub-t-01' WHERE posting_code='JP-T-01'")
    yield c, seeded
    c.__exit__(None, None, None)
    orch.close()
    runner.close()


def set_status(db, status, due="-1 day", **cols):
    db.execute("ALTER TABLE applications DISABLE TRIGGER USER")
    db.execute("UPDATE applications SET status=%s WHERE application_id=%s", (status, db.aid))
    db.execute("ALTER TABLE applications ENABLE TRIGGER USER")
    db.execute(f"UPDATE job_postings SET screen_due_at=now()+interval '{due}', exam_from=now()-interval '1 hour', close_at=now()+interval '10 days', announce_at=now()+interval '17 days' WHERE posting_code='JP-T-01'")


def get(c, db, pid="pub-t-01"):
    c.cookies.set(auth.APPLICANT_COOKIE, auth.issue("applicant", db.aid))
    return c.get(f"/api/me/results/{pid}/document")


def test_CAN006_pending_before_due_and_never_shows_scores(client):
    c, db = client
    set_status(db, "submitted", due="+3 days")
    r = get(c, db)
    assert r.status_code == 200 and r.json()["state"] == "pending" and r.json()["result_at"]            # 확정일 전: 서류 심사 중 + 안내일
    set_status(db, "screen_passed", due="+3 days")                                                       # 상태가 합격이어도 확정일 전에는 보이지 않는다
    assert get(c, db).json()["state"] == "pending"


def test_CAN006_pass_shows_period_and_prep_and_fail_shows_delete_date_without_reason(client):
    c, db = client
    set_status(db, "coding_waiting")
    p = get(c, db).json()
    assert p["state"] == "pass" and p["exam_from"] and p["close_at"] and p["announce_at"] and "카메라" in p["prep"] and p["ready_now"] is True
    assert p["application_id"] == db.aid
    set_status(db, "screen_rejected")
    db.execute("UPDATE applications SET retain_until=now()+interval '3 days' WHERE application_id=%s", (db.aid,))
    f = get(c, db).json()
    assert f["state"] == "fail" and f["delete_on"]
    for body in (p, f):
        text = json.dumps(body, ensure_ascii=False).lower()
        assert not any(w in text for w in SECRET_WORDS)                                                  # 점수·AI 근거·불합격 사유 0건


def test_CAN006_auth_and_ownership_and_page(client):
    c, db = client
    set_status(db, "coding_waiting")
    anon = TestClient(c.app)
    assert anon.get("/api/me/results/pub-t-01/document").status_code == 401
    assert get(c, db, "no-such-posting").status_code == 404
    c.cookies.set(auth.APPLICANT_COOKIE, auth.issue("applicant", db.aid + 999999))                                    # 남의 지원 건
    assert c.get("/api/me/results/pub-t-01/document").status_code == 404
    page = c.get("/me/results/pub-t-01")
    assert page.status_code == 200 and "서류 전형에 합격하셨습니다" in page.text and "응시하기" in page.text


def test_CAN007_card_links_to_result_and_hides_posting_code(client):
    c, db = client
    set_status(db, "coding_waiting")
    c.cookies.set(auth.APPLICANT_COOKIE, auth.issue("applicant", db.aid))
    card = c.get("/api/me/applications").json()["items"][0]
    assert card["result_url"] == "/me/results/pub-t-01" and "JP-T-01" not in json.dumps(card)           # N64: 공고 코드는 지원자에게 보이지 않는다
    assert card["next"]["button"]["href"] == f"/interview/{db.aid}/guide"                                # "응시하기" → CAN-008


def test_CAN008_guide_info_phase_and_coding_started(client):
    c, db = client
    set_status(db, "coding_waiting")
    c.cookies.set(auth.APPLICANT_COOKIE, auth.issue("applicant", db.aid))
    g = c.get(f"/api/interview/{db.aid}/guide-info").json()
    assert g["phase"] == "coding" and g["coding_started"] is False and g["can_start"] is True
    assert c.post(f"/api/coding/{db.aid}/start").status_code == 200
    g2 = c.get(f"/api/interview/{db.aid}/guide-info").json()
    assert g2["coding_started"] is True                                                                  # "이어서 응시하기"
    set_status(db, "coding")
    assert c.get(f"/api/interview/{db.aid}/guide-info").json()["phase"] == "interview"                    # 코딩을 마치면 장치 점검 → 화상
    html = c.get(f"/interview/{db.aid}/guide").text
    assert "코딩 테스트 시작" in html and "구현되지 않아" not in html

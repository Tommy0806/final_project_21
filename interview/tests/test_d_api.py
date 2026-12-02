"""D 관리자 API·화면(ADM-020·021·022): 올리기 → 확인 → 인력 요청 확정 → 공고 게시. 지원자 응답에 공고 코드 없음(N64·DOC-98)."""
import time

import pytest
from fastapi.testclient import TestClient

from app.api import auth
from app.graph.runner import S2Runner
from app.main import create_app
from app.service.orchestrator import Orchestrator
from conftest import DB
from test_d_agent import denv, make_pdf  # noqa: F401


@pytest.fixture()
def api(denv):
    e = denv
    e.c.execute("UPDATE admin_accounts SET password_hash=%s WHERE login_id='d.test'", (auth.hash_password("pw-1234"),))
    runner = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    orch = Orchestrator(runner)
    c = TestClient(create_app(orch, start_watcher=False))
    c.__enter__()
    assert c.post("/api/admin/login", json={"login_id": "d.test", "password": "pw-1234"}).status_code == 200
    yield type("A", (), {"c": c, "e": e, "orch": orch})
    c.__exit__(None, None, None)
    orch.close()
    runner.close()


def wait_stage(c, run_id, stage, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        it = next((x for x in c.get("/api/admin/doc-runs").json()["items"] if x["run_id"] == run_id), None)
        if it and it["stage"] == stage:
            return it
        time.sleep(0.6)
    raise AssertionError(f"단계 {stage} 에 닿지 못했다: {it}")


def upload(c, raw=None):
    r = c.post("/api/admin/doc-runs", files={"file": ("skylog.pdf", raw or make_pdf(), "application/pdf")})
    assert r.status_code == 202, r.text
    return r.json()["run_id"]


def test_ADM022_021_020_upload_confirm_staffing_publish_through_the_api(api):
    c, e = api.c, api.e
    rid = upload(c)
    it = wait_stage(c, rid, "확인 대기")                                                                              # 읽는 중 → 분류 → 문서 생성 → 확인 대기
    d = c.get(f"/api/admin/doc-runs/{rid}").json()
    assert "PRJ-SKYL-2" in [x["doc_id"] for x in d["docs"] if x["tier"] == 2] and len(d["tool_calls"]) == 12
    # 금지어·공개 구분 수정 → 확인
    assert c.put("/api/admin/docs/PRJ-SKYL-2", json={"forbid": ["스카이로그", "하늘병원"], "visibility": {"s1": "hidden"}}).status_code == 200
    assert c.post(f"/api/admin/doc-runs/{rid}/confirm").status_code == 200
    wait_stage(c, rid, "인력 요청 대기")
    sv = c.get(f"/api/admin/staffing/{rid}").json()
    assert sv["status"] == "pending" and sv["llm_proposal"]["requests"][0]["dept"] == "BE"
    final = {**sv["llm_proposal"], "apply_until": "2030-02-01T23:59:00", "coding_langs": ["python"], "coding_minutes": 90}
    for r in final["requests"]:
        r["split"] = "split"
    bad = c.post(f"/api/admin/staffing/{rid}/confirm", json={"final": {**final, "requests": [dict(final["requests"][0], headcount={"신입": 1, "주니어": 0, "시니어": 0})]}})
    assert bad.status_code == 422 and any("2~10" in x for x in bad.json()["detail"]["errors"])                      # 서버도 범위 밖을 거절한다(DOC-75)
    ok = c.post(f"/api/admin/staffing/{rid}/confirm", json={"final": final})
    assert ok.status_code == 201 and ok.json()["count"] == 2                                                        # "공고 2개가 만들어집니다"
    codes = ok.json()["postings"]
    lst = c.get("/api/admin/job-postings").json()["items"]
    mine = [x for x in lst if x["code"] in codes]
    assert len(mine) == 2 and all(x["status"] == "게시 대기" and x["ai"] and not x["edited"] and x["source"] == "skylog.pdf" for x in mine)   # 상태·AI 작성·출처(DOC-104)
    det = c.get(f"/api/admin/job-postings/{codes[0]}").json()
    assert det["check"]["status"] == "ok" and 500 <= len(det["body"]) <= 1800 and det["status"] == "pending_publish" and "접수 마감만" in det["dates_note"]
    # 본문을 고쳐 검사
    r = c.put(f"/api/admin/job-postings/{codes[0]}/body", json={"body": det["body"] + " 만 30세 이하만 지원 가능합니다."})
    assert r.status_code == 200 and r.json()["status"] == "blocked"
    blocked = c.post(f"/api/admin/job-postings/{codes[0]}/publish")
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "POSTING_BODY_BLOCKED" and "차별 표현" in blocked.json()["detail"]["message"]
    assert c.put(f"/api/admin/job-postings/{codes[0]}/body", json={"body": det["body"]}).json()["status"] == "ok"
    pub = c.post(f"/api/admin/job-postings/{codes[0]}/publish")
    assert pub.status_code == 200 and pub.json()["status"] == "open"
    again = c.post(f"/api/admin/job-postings/{codes[0]}/publish")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "POSTING_PUBLISHED"                     # 이미 게시: D 그래프의 게시 노드가 거절(R2)
    assert c.put(f"/api/admin/job-postings/{codes[0]}/body", json={"body": det["body"]}).status_code == 409         # 게시한 공고는 고칠 수 없다
    # 지원자용 공고 목록: 제목·레벨만, 공고 코드는 없다
    site = TestClient(create_app(api.orch, start_watcher=False)).get("/api/site/postings")
    items = site.json()["items"]
    mine_site = [x for x in items if x["title"].startswith("백엔드 개발")]
    assert mine_site and all("code" not in x and x["id"] and "JP-" not in str(x) for x in mine_site)               # 지원자 API 응답에 공고 코드 0건
    assert not any(code in site.text for code in codes)
    pid = e.c.execute("SELECT public_id FROM job_postings WHERE posting_code=%s", (codes[0],)).fetchone()[0]
    assert TestClient(create_app(api.orch, start_watcher=False)).get(f"/jobs/{pid}/apply").status_code == 200


def test_ADM_endpoints_require_admin_session_and_pages_are_served(api):
    c = api.c
    anon = TestClient(create_app(api.orch, start_watcher=False))
    for m, p in (("get", "/api/admin/doc-runs"), ("get", "/api/admin/staffing"), ("get", "/api/admin/job-postings"), ("post", "/api/admin/doc-runs/1/confirm"), ("put", "/api/admin/docs/x")):
        assert getattr(anon, m)(p).status_code == 401, p
    anon.post("/api/auth/signup", json={"name": "한가람", "email": "g@example.com", "phone": "010-1234-5678", "password": "pass1234", "agree": True})
    assert anon.get("/api/admin/doc-runs").status_code == 401                                                       # 지원자 세션으로 닿을 수 없다
    for path in ("/admin/docs", "/admin/staffing", "/admin/staffing/1", "/admin/job-postings", "/admin/job-postings/JP-BE-01"):
        r = c.get(path)
        assert r.status_code == 200 and "정돌테크" in r.text or "채용" in r.text, path
    html = c.get("/admin/job-postings").text
    assert "새 공고" not in html and "공고 작성" not in html                                                          # 공고 입력 양식·새 공고 버튼은 없다(DOC-03)
    bad = c.post("/api/admin/doc-runs", files={"file": ("x.txt", b"not a pdf", "text/plain")})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "NOT_PDF"


def test_DOC64_tracing_notice_follows_the_setting(api, monkeypatch):
    from app import settings as S
    c = api.c
    assert c.get("/api/admin/doc-runs").json()["tracing_notice"] is True and "LangSmith" in c.get("/api/admin/doc-runs").json()["tracing_text"]
    monkeypatch.setitem(S.settings()["tracing"], "langsmith_full", False)
    assert c.get("/api/admin/doc-runs").json()["tracing_notice"] is False                                           # 설정을 끄면 문구가 사라진다


def test_DOC24_duplicate_upload_is_flagged_in_the_response(api):
    c = api.c
    raw = make_pdf("재투입 확인용 문서 내용입니다 " * 40)
    a = upload(c, raw)
    r = c.post("/api/admin/doc-runs", files={"file": ("again.pdf", raw, "application/pdf")})
    assert r.status_code == 202 and r.json()["duplicate_of"] == a and "이미 올린 파일" in r.json()["message"]


def test_R2_publish_without_waiting_graph_is_rejected_not_done_directly(api):
    """11-24: D 그래프가 게시 대기가 아니면(그래프 없이 만든 공고 등) API 가 직접 게시하지 않고 거절한다(R2, 그래프 밖 대체 경로 없음)."""
    c, e = api.c, api.e
    code = "JP-T-NW"
    e.c.execute("DELETE FROM job_postings WHERE posting_code=%s", (code,))           # 앞 실행이 남긴 행(시험 DB 공용)
    e.c.execute("""INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,status,career_levels,corpus_version)
                   VALUES(%s,'백엔드 개발자','백엔드 개발 신입 모집','BE','TKT','pending_publish','{신입}','1110c')""", (code,))
    try:
        r = c.post(f"/api/admin/job-postings/{code}/publish")
        assert r.status_code == 409 and r.json()["detail"]["code"] == "PUBLISH_NOT_WAITING"
        assert e.c.execute("SELECT status FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0] == "pending_publish"
    finally:
        e.c.execute("DELETE FROM job_postings WHERE posting_code=%s", (code,))

"""S3 화면 API(ADM-042·ADM-035): 열리기 전 안내, 결정 저장, 오래된 보고서·발표일 뒤 거절, 종합 결과 탭의 S3 칸, 감정 칸 없음."""
import json

import pytest
from fastapi.testclient import TestClient

from app.api import auth
from app.graph.runner import S2Runner
from app.main import create_app
from app.s3 import rank
from app.service.orchestrator import Orchestrator
from conftest import DB
from test_s3_decide import dates, report_of
from test_s3_rank import mk, respond_with


@pytest.fixture()
def adm(seeded, monkeypatch):
    respond_with(monkeypatch)
    seeded.execute("INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES('test.hr',%s,'시험담당') ON CONFLICT(login_id) DO NOTHING", (auth.hash_password("pw-1234"),))
    runner = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    orch = Orchestrator(runner)
    c = TestClient(create_app(orch, start_watcher=False)); c.__enter__()
    assert c.post("/api/admin/login", json={"login_id": "test.hr", "password": "pw-1234"}).status_code == 200
    yield c, seeded
    c.__exit__(None, None, None)
    seeded.execute("ALTER TABLE final_decisions DISABLE TRIGGER final_decisions_append")
    seeded.execute("DELETE FROM final_decisions WHERE decided_by IN (SELECT account_id FROM admin_accounts WHERE login_id='test.hr')")
    seeded.execute("ALTER TABLE final_decisions ENABLE TRIGGER final_decisions_append")
    seeded.execute("DELETE FROM admin_accounts WHERE login_id='test.hr'")
    orch.close(); runner.close()


def test_ADM042_closed_state_then_open_decide_change_and_errors(adm):
    c, db = adm
    dates(db, close=+3)
    a, b = mk(db, 90, 80), mk(db, 80, 80, conclusion="not_recommend")
    r = c.get("/api/admin/final").json()
    assert r["board"]["status"]["open"] is False and r["board"]["status"]["target"] == 2                         # "열리기 전" 안내용 값
    body = {"application_id": a, "report_id": report_of(db, a), "decision": "pass"}
    e = c.post("/api/admin/final/decide", json=body)
    assert e.status_code == 409 and e.json()["detail"]["code"] == "POSTING_EVAL_INCOMPLETE"
    dates(db, close=-1)
    rank.run_pending(db, "JP-T-01"); rank.finalize(db, "JP-T-01")
    ok = c.post("/api/admin/final/decide", json=body)
    assert ok.status_code == 201 and ok.json()["board"]["counts"]["pass"] == 1
    c.post("/api/admin/final/decide", json={**body, "decision": "hold", "reason": "더 보고 싶다"})
    b2 = c.get("/api/admin/final?posting=JP-T-01").json()["board"]
    assert b2["counts"] == {"pass": 0, "hold": 1, "undecided": 1}
    row = next(i for i in b2["items"] if i["application_id"] == a)
    assert row["decision"] == "hold" and row["decision_reason"] == "더 보고 싶다" and row["preliminary"] is True
    assert db.execute("SELECT count(*) FROM final_decisions WHERE application_id=%s AND decided_by IS NOT NULL", (a,)).fetchone()[0] == 2     # 변경마다 새 행(누가 했는지만 기록, S3-79)
    # 순위 이유
    rr = c.get(f"/api/admin/final/{a}/rank-reason").json()
    assert isinstance(rr["reasons"], list)
    # 오래된 보고서
    old = body["report_id"]
    db.execute("""INSERT INTO final_report(application_id,interview_session_id,version,graph_version,corpus_version,status,judge,conclusion,judge_calls)
                  SELECT application_id,interview_session_id,2,graph_version,corpus_version,'ok',judge,conclusion,1 FROM final_report WHERE report_id=%s""", (old,))
    st = c.post("/api/admin/final/decide", json={**body, "report_id": old})
    assert st.status_code == 409 and st.json()["detail"]["code"] == "DECISION_STALE_REPORT" and "새로고침" in st.json()["detail"]["message"]
    # 발표일 뒤
    dates(db, close=-8, announce=-1)
    late = c.post("/api/admin/final/decide", json={**body, "report_id": report_of(db, a)})
    assert late.status_code == 409 and late.json()["detail"]["code"] == "DECISION_WINDOW_CLOSED"
    assert c.get("/api/admin/final").json()["board"]["status"]["read_only"] is True
    # 단계·판이 다르면 무시
    assert c.post("/api/admin/final/decide", json={**body, "phase": "S2", "report_id": report_of(db, a)}).status_code == 422


def test_ADM042_requires_login_and_page_is_served(adm):
    c, db = adm
    anon = TestClient(create_app(Orchestrator(S2Runner(DB, ce_fn=lambda q, a: 0.9)), start_watcher=False))
    assert anon.get("/api/admin/final").status_code == 401 and anon.post("/api/admin/final/decide", json={"application_id": 1, "report_id": 1, "decision": "pass"}).status_code == 401
    r = c.get("/admin/final")
    assert r.status_code == 200 and "최종 합격 결정" in r.text and "정돌테크" in r.text


def test_ADM035_summary_shows_s3_report_without_emotion_or_total_score(adm, sig_runner):
    c, db = adm
    from test_s3_report import prep
    from app.s3 import judge as jd
    prep(db)
    jd.make_report(db, db.aid, sig_runner.s3)
    s = c.get(f"/api/admin/results/{db.aid}/summary").json()
    assert s["ai_recommendation"]["value"] == "recommend" and s["s3"]["status"] == "ok" and s["s3"]["gate_pass"] is True
    assert s["s3"]["judge"]["tech_strengths"] and any("3번" in x or "코딩" in x for x in s["need_check"]) is not None
    flat = json.dumps(s, ensure_ascii=False)
    assert not [k for k in s if "total" in k and k != "no_total_note"] and "affect" not in json.dumps(s["s3"], ensure_ascii=False)             # 종합 점수 없음, S3 칸에 감정 없음
    assert s["no_total_note"].startswith("종합 점수는 없습니다")
    html = c.get(f"/admin/results/{db.aid}/summary").text
    assert "담당자 결정" in html and "AI 추천" in html

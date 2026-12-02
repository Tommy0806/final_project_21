"""S0 화면 API(ADM-040)·날짜 신호(T+7·T+14)·S3 연결."""
import json
import re

import pytest
from fastapi.testclient import TestClient

from app.api import auth
from app.graph.runner import S2Runner
from app.jobs import signals
from app.main import create_app
from app.s0 import common
from app.service.orchestrator import Orchestrator
from conftest import DB
from test_s0 import REAL, admin, respond_with, set_dates, submitted


@pytest.fixture()
def adm(seeded, monkeypatch):
    respond_with(monkeypatch)
    seeded.execute("INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES('test.hr',%s,'시험담당') ON CONFLICT(login_id) DO NOTHING", (auth.hash_password("pw-1234"),))
    runner = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    orch = Orchestrator(runner)
    c = TestClient(create_app(orch, start_watcher=False))
    c.__enter__()
    assert c.post("/api/admin/login", json={"login_id": "test.hr", "password": "pw-1234"}).status_code == 200
    yield c, seeded, runner
    c.__exit__(None, None, None)
    seeded.execute("ALTER TABLE screening_decisions DISABLE TRIGGER screening_decisions_immutable")
    seeded.execute("DELETE FROM screening_decisions WHERE decided_by IN (SELECT account_id FROM admin_accounts WHERE login_id='test.hr')")
    seeded.execute("ALTER TABLE screening_decisions ENABLE TRIGGER screening_decisions_immutable")
    seeded.execute("DELETE FROM admin_accounts WHERE login_id='test.hr'")
    orch.close()
    runner.close()


def test_ADM040_board_states_decide_change_window_and_no_ids_in_default_view(adm):
    c, db, runner = adm
    a, _ = submitted(db, start=+3, due=+10)                                                                   # 평가 시작 전
    b = c.get("/api/admin/postings/JP-T-01/document").json()
    assert b["state"] == "before" and b["start_at"]
    set_dates(db, start=-1, due=+6)
    runner.s0.start(a)                                                                                        # 평가 중: 끝난 지원자부터 채워진다
    b = c.get("/api/admin/postings/JP-T-01/document").json()
    row = next(i for i in b["items"] if i["application_id"] == a)
    assert b["state"] == "open" and row["ai_label"] in ("추천", "빈칸") and row["decision"] is None
    flat = json.dumps({k: v for k, v in row.items() if k != "detail"}, ensure_ascii=False)
    assert not re.search(r"HRQ-[A-Z]+-[A-Z]+-R\d|JDC-|PRJ-|chunk_id|project#", flat)                         # 기본 화면에 ID 0건(S0-40)
    assert row["detail"] and "재정렬" not in json.dumps(row["detail"]["labels"], ensure_ascii=False) and "베끼면" in row["detail"]["rerank_warning"]   # 상세에만 ID·순위·주의 문구(S0-41)
    assert any(x["emphasis"] for x in b["criteria"]) and any(not x["emphasis"] for x in b["criteria"])        # 레벨 강조(S0-45)
    # 누를 때마다 저장
    r = c.post("/api/admin/postings/JP-T-01/screen", json={"application_id": a, "decision": "hold", "reason": "더 보자"})
    assert r.status_code == 201 and r.json()["board"]["counts"]["hold"] == 1
    r = c.post("/api/admin/postings/JP-T-01/screen", json={"application_id": a, "decision": "pass"})
    assert r.json()["board"]["counts"] == {"pass": 1, "fail": 0, "hold": 0, "undecided": 0}                   # 새 결정이 쌓이고 합계가 바뀐다
    assert db.execute("SELECT count(*) FROM screening_decisions WHERE application_id=%s", (a,)).fetchone()[0] == 2
    assert c.post("/api/admin/postings/JP-T-01/screen", json={"application_id": a, "decision": "pass", "phase": "S3"}).status_code == 422
    assert c.post("/api/admin/postings/JP-T-01/screen", json={"application_id": a, "decision": "승인"}).status_code == 422
    set_dates(db, start=-8, due=-1)                                                                           # 기한 뒤
    late = c.post("/api/admin/postings/JP-T-01/screen", json={"application_id": a, "decision": "fail"})
    assert late.status_code == 409 and late.json()["detail"]["code"] == "DECISION_WINDOW_CLOSED" and "끝났습니다" in late.json()["detail"]["message"]
    assert c.get("/api/admin/postings/JP-T-01/document").json()["read_only"] is True


def test_ADM040_failed_and_sparse_rows_and_auth_and_page(adm, monkeypatch):
    c, db, runner = adm
    a, _ = submitted(db)

    def boom(p, prompt, m):
        if p == "s0_score":
            raise TimeoutError("x")
        return REAL(p, prompt, m)
    monkeypatch.setattr("app.llm.router.fake.respond", boom)
    runner.s0.start(a)
    row = next(i for i in c.get("/api/admin/postings/JP-T-01/document").json()["items"] if i["application_id"] == a)
    assert row["failed"] is True and row["ai_label"] == "자동 정리 실패" and row["evidence"] == []              # 결론 빈칸 + 자동 정리 실패. 목록에서 사라지지 않는다
    anon = TestClient(create_app(Orchestrator(S2Runner(DB, ce_fn=lambda q, a: 0.9)), start_watcher=False))
    assert anon.get("/api/admin/postings/JP-T-01/document").status_code == 401
    page = c.get("/admin/documents")
    assert page.status_code == 200 and "1차 서류 결정" in page.text and "정돌테크" in page.text
    assert c.get("/api/admin/postings/NOPE/document").status_code == 404


def test_S0_signals_start_at_T7_finalize_at_T14_and_are_idempotent(seeded, monkeypatch, sig_runner):
    respond_with(monkeypatch)
    who = admin(seeded)
    a, _ = submitted(seeded, "N15", start=+2, due=+9)
    b, _ = submitted(seeded, "N14", start=+2, due=+9)
    assert signals.screen_start(seeded) == 0 and seeded.execute("SELECT count(*) FROM screening_evaluations").fetchone()[0] == 0   # T+7 전에는 시작하지 않는다
    set_dates(seeded, start=-1, due=+6)
    assert signals.screen_start(seeded) == 2
    assert seeded.execute("SELECT count(*) FROM screening_evaluations").fetchone()[0] == 2
    assert signals.screen_start(seeded) == 0                                                                  # 여러 번 돌아도 한 번만(이미 평가한 건은 대상이 아니다)
    # 결정은 메모리 그래프를 통해 넣기 어려우므로 DB 에 직접(담당자 결정 행)
    seeded.execute("INSERT INTO screening_decisions(application_id,decision,decided_by) VALUES(%s,'pass',%s)", (a, who))
    set_dates(seeded, start=-8, due=-1)
    out = signals.daily(seeded, graphs=sig_runner.s3, notice=sig_runner.notice_g)
    assert out["screen_due"] == 2
    st = {x: seeded.execute("SELECT status FROM applications WHERE application_id=%s", (x,)).fetchone()[0] for x in (a, b)}
    assert st == {a: "coding_waiting", b: "screen_rejected"}                                                  # 합격 → 코딩 대기, 미결정 → 불합격
    assert signals.daily(seeded, graphs=sig_runner.s3, notice=sig_runner.notice_g)["screen_due"] == 0


def test_S0_signal_without_any_evaluation_finalizes_undecided_as_rejected_never_silently(seeded):
    a, _ = submitted(seeded, "N15", start=-8, due=-1)                                                         # 평가를 못 돌렸는데 기한이 지났다
    assert signals.screen_due(seeded) == 1
    assert seeded.execute("SELECT status FROM applications WHERE application_id=%s", (a,)).fetchone()[0] == "screen_rejected"
    r = seeded.execute("SELECT actor, reason FROM screening_decisions WHERE application_id=%s", (a,)).fetchone()
    assert r[0] == "system:screen_expired" and "미결정" in r[1]                                               # 이유가 기록된다


def test_S3_reads_S0_and_masked_resume_tech(seeded, monkeypatch):
    """S3 judge 입력에 1차 서류 결과(가린 뒤)가 들어가고, 이력서 입력은 resume_tech_for_judge 가 돌려준 가린 글이다(S0-53)."""
    respond_with(monkeypatch)
    from langgraph.checkpoint.memory import MemorySaver
    from app.graph.s0_graph import S0Graphs
    from app.s3 import load as s3load
    a, d = submitted(seeded)
    S0Graphs(DB, MemorySaver()).start(a)
    t = common.resume_tech_for_judge(seeded, a)
    assert d["pii"]["name"] not in json.dumps(t, ensure_ascii=False) and t["보유기술"] and t["기술수행경험"]
    # S3 load 는 화상 세션이 필요하다: 기본 시험 지원자(S2 완료)에 S0 결과를 붙여 읽어 본다
    from test_s3_report import prep
    prep(seeded)
    seeded.execute("""INSERT INTO screening_evaluations(application_id,corpus_version,status,prompt_version,conclusion,dept_opinion)
                      VALUES(%s,'1110c','ok','screening_hr_v6','recommend','구체적인 서술이 확인됩니다.')""", (seeded.aid,))
    ctx = s3load.load(seeded, seeded.aid)
    assert ctx["screening"]["결론"] == "추천" and "screening_missing" not in ctx["flags"]
    facts = s3load.judge_facts(ctx)
    assert facts["1차 서류"]["종합 의견"] == "구체적인 서술이 확인됩니다."

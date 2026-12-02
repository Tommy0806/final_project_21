"""S3 그래프(LG-03·07·34·35·44·45): PostgresSaver 체크포인트, hr_decide ⏸, 재개 값 하나로 결정, 재시작 뒤 이어짐, 순위 그래프."""
import pytest
from fastapi.testclient import TestClient

from app.graph.runner import S2Runner
from app.llm import fake
from app.main import create_app
from app.s3 import decide
from app.service.orchestrator import Orchestrator
from app.tts import provider as tts
from conftest import DB
from test_api import to_ready, wait
from test_s2_rule import scripted
from test_s3_decide import dates, hr, report_of
from test_s3_rank import mk, respond_with
from test_s3_report import prep


@pytest.fixture()
def runner():
    r = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    yield r
    r.close()


def threads(conn, aid):
    return [r[0] for r in conn.execute("SELECT DISTINCT thread_id FROM checkpoints WHERE thread_id LIKE %s", (f"s3:{aid}:%",)).fetchall()]


def test_LG_S3_graph_runs_nodes_in_order_and_pauses_at_hr_decide(seeded, runner):
    prep(seeded)
    st = runner.s3.start(seeded.aid)
    assert st["report_id"] and st["calls"] == 1 and st["verify"]["retry"] == []
    cfg = runner.s3._cfg(f"s3:{seeded.aid}:1")
    snap = runner.s3.s3.get_state(cfg)
    assert snap.next == ("hr_decide",)                                                                     # 사람 결정에서 멈춘다(⏸)
    assert threads(seeded, seeded.aid) == [f"s3:{seeded.aid}:1"]                                           # 체크포인트는 PostgresSaver 에(LG-03)
    assert snap.values["report_id"] == seeded.execute("SELECT max(report_id) FROM final_report WHERE application_id=%s", (seeded.aid,)).fetchone()[0]
    assert seeded.execute("SELECT status FROM applications WHERE application_id=%s", (seeded.aid,)).fetchone()[0] == "report_ready"


def test_LG34_35_decision_resume_survives_restart_and_expire_finalizes(seeded, monkeypatch):
    respond_with(monkeypatch)
    prep(seeded)
    r1 = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    try:
        r1.s3.start(seeded.aid)
        dates(seeded, close=-1, announce=+5)                                                               # 보고서가 생긴 뒤 전형 마감이 지났다
        r1.s3.rank("JP-T-01")
        r1.s3.rank("JP-T-01", "final")
    finally:
        r1.close()                                                                                         # 서버를 껐다 켠 것처럼
    r2 = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    try:
        who = hr(seeded)
        rid = report_of(seeded, seeded.aid)
        base = {"phase": "S3", "graph_version": decide.GRAPH_VERSION, "decided_by": who, "report_id": rid}
        res = r2.s3.decide(seeded.aid, {**base, "decision": "pass", "reason": "ok"})
        assert "decision_id" in res                                                                        # 같은 thread 로 이어졌다
        res2 = r2.s3.decide(seeded.aid, {**base, "decision": "hold"})
        assert res2["decision_id"] > res["decision_id"]                                                    # 여러 번 바꿀 수 있고 새 행이 쌓인다
        assert r2.s3.decide(seeded.aid, {**base, "phase": "S2", "decision": "pass"}) == {"error": "PHASE_OR_VERSION_MISMATCH"}   # 단계가 다르면 무시(S3-75)
        stale = r2.s3.decide(seeded.aid, {**base, "report_id": rid + 999, "decision": "pass"})
        assert stale["error"] == "DECISION_STALE_REPORT"
        assert seeded.execute("SELECT count(*) FROM final_decisions WHERE application_id=%s", (seeded.aid,)).fetchone()[0] == 2
        assert r2.s3.expire(seeded.aid) is False                                                           # 발표일 전에는 확정하지 않는다
        dates(seeded, close=-8, announce=-1)
        assert r2.s3.expire(seeded.aid) is True                                                            # 발표일 신호 → 마지막 결정(보류) → 최종 불합격
        assert seeded.execute("SELECT status FROM applications WHERE application_id=%s", (seeded.aid,)).fetchone()[0] == "final_fail"
        assert r2.s3.s3.get_state(r2.s3._cfg(f"s3:{seeded.aid}:1")).next == ()                             # 그래프가 끝났다
    finally:
        r2.close()


def test_LG07_recursion_limit_is_explicit_and_s3_is_twenty(seeded, runner):
    from app.settings import settings
    assert settings()["s3"]["recursion_limit"] == 20
    assert runner.s3._cfg("s3:1:1")["recursion_limit"] == 20 and runner.s3._cfg("rank:x", 200)["recursion_limit"] == 200   # 한도 없는 그래프 0개


def test_LG44_purge_removes_s3_thread_checkpoints(seeded, runner):
    from app.service import retention
    prep(seeded)
    runner.s3.start(seeded.aid)
    assert threads(seeded, seeded.aid)
    seeded.execute("ALTER TABLE applications DISABLE TRIGGER applications_status_guard")
    seeded.execute("UPDATE applications SET status='final_fail', retain_until='2000-01-01' WHERE application_id=%s", (seeded.aid,))
    seeded.execute("ALTER TABLE applications ENABLE TRIGGER applications_status_guard")
    retention.run(seeded)
    assert threads(seeded, seeded.aid) == []                                                               # 파기 뒤 S3 체크포인트 0건


def test_LG45_rank_graph_processes_pending_one_by_one_and_final_pass(seeded, runner, monkeypatch):
    respond_with(monkeypatch)
    ids = [mk(seeded, t, 80) for t in (95, 90, 85, 80)]
    out = runner.s3.rank("JP-T-01")
    assert out["inserted"] == 4 and seeded.execute("SELECT count(*) FROM rank_request WHERE status='done'").fetchone()[0] == 4
    assert [r[0] for r in seeded.execute("SELECT application_id FROM llm_ranking WHERE posting_code='JP-T-01' AND version=(SELECT max(version) FROM llm_ranking_run) ORDER BY position").fetchall()] == ids
    out = runner.s3.rank("JP-T-01", "final")
    assert out["final"]["comparisons"] == 3 and seeded.execute("SELECT rank_final FROM v_posting_eval_status WHERE posting_code='JP-T-01'").fetchone()[0] is True


def test_S2_finish_starts_the_s3_graph_and_ranking_automatically(seeded, monkeypatch):
    """S2 가 끝나면 S3 그래프가 자동으로 시작되어 보고서·순위 요청이 만들어진다(자동 연산)."""
    monkeypatch.setattr(fake, "AGENT_MODE", "normal")
    tts.set_backend(lambda text: b"ID3")
    seeded.execute("UPDATE coding_result SET q3_scaled=90, q3_grade='L2' WHERE session_id IN (SELECT session_id FROM coding_session WHERE application_id=%s)", (seeded.aid,))
    runner = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    orch = Orchestrator(runner)
    orch.rd.flushdb()
    client = TestClient(create_app(orch, start_watcher=False))
    client.__enter__()
    try:
        client.post("/api/test/login", json={"application_id": seeded.aid})
        env = type("E", (), {"c": client, "aid": seeded.aid})
        to_ready(env)
        client.post(f"/api/interview/{seeded.aid}/start")
        for _ in range(14):
            st = wait(env, lambda s: s["stage"] in ("done", "live") and not s["busy"], timeout=240)
            if st["stage"] == "done":
                break
            r = scripted(default=85)({"item": st["item"]})
            client.post(f"/api/interview/{seeded.aid}/answer", json={"item": st["item"], "text": r["text"], "status": "ok"})
        wait(env, lambda s: s["stage"] == "done", timeout=240)
        rid = seeded.execute("SELECT report_id, status FROM final_report WHERE application_id=%s", (seeded.aid,)).fetchone()
        assert rid and rid[1] == "ok"                                                                      # 보고서가 자동으로 만들어졌다
        assert seeded.execute("SELECT status FROM applications WHERE application_id=%s", (seeded.aid,)).fetchone()[0] == "report_ready"
        assert threads(seeded, seeded.aid) == [f"s3:{seeded.aid}:1"]
        assert seeded.execute("SELECT count(*) FROM llm_ranking WHERE application_id=%s", (seeded.aid,)).fetchone()[0] == 1   # 추천이면 순위도 자동
    finally:
        client.__exit__(None, None, None)
        orch.close()
        runner.close()
        tts.set_backend(None)

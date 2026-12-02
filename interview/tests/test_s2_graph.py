"""S2 LangGraph 통합 시험(가짜 LLM·가짜 에이전트). 시험 이름에 요구사항 ID.
멈춤(interrupt)과 재개를 실제 PostgresSaver 체크포인트로 확인한다."""
import json

import psycopg
import pytest

from app.graph.runner import NothingToResume, ResumeInvalid, S2Runner, VersionConflict
from app.llm import fake, router
from conftest import DB, add_application, seed_case
from test_s2_rule import scripted

CE_OK = lambda q, a: 0.9  # noqa: E731


@pytest.fixture()
def runner():
    r = S2Runner(DB, ce_fn=CE_OK)
    yield r
    r.close()


@pytest.fixture(autouse=True)
def reset_fake_agent(monkeypatch):
    fake._agent_calls.clear()
    fake._agent_calls["n"] = 0
    monkeypatch.setattr(fake, "AGENT_MODE", "normal")
    yield


def drive(runner, aid, answer_fn=None, device=None, stop_after_asks=None, agent=None):
    """멈춤마다 재개 값을 넣어 끝까지(또는 지정한 답변 수까지) 진행한다."""
    answer_fn = answer_fn or scripted()
    device = list(device) if device is not None else []
    out = runner.start(aid, agent=agent)
    asks = 0
    while out["status"] == "interrupted":
        i = out["interrupt"]
        if i["type"] == "device_check":
            v = {"phase": "S2", "ok": device.pop(0) if device else True}
        elif i["type"] == "ask":
            if stop_after_asks is not None and asks >= stop_after_asks:
                return out
            r = answer_fn(i)
            v = {"phase": "S2", "item": i["item"], "status": r["status"], "text": r["text"], "source": "voice"}
            asks += 1
        elif i["type"] == "wait_staff":
            v = {"phase": "S2", "signal": "T35"}
        else:
            raise AssertionError(i)
        out = runner.resume(aid, v, agent=agent)
    return out


def turns(c, aid):
    return c.execute("""SELECT item, kind, track FROM interview_turn
                        WHERE session_id=(SELECT session_id FROM interview_session WHERE application_id=%s) ORDER BY item""", (aid,)).fetchall()


def test_LG06_agent_graph_runs_ten_items_to_the_end(seeded, runner):
    out = drive(runner, seeded.aid, scripted(default=85))
    assert out["status"] == "done" and out["state"]["phase"] == "S3"
    tr = turns(seeded, seeded.aid)
    assert len([t for t in tr if t[1] != "supp"]) == 10
    assert out["state"]["graph_version"] == "s2-agent-1"
    row = seeded.execute("SELECT status FROM interview_session WHERE application_id=%s", (seeded.aid,)).fetchone()
    assert row[0] == "finished"
    assert seeded.execute("SELECT count(*) FROM interview_result").fetchone()[0] == 1
    assert seeded.execute("SELECT count(*) FROM interview_llm_call WHERE purpose='agent'").fetchone()[0] > 0
    assert seeded.execute("SELECT count(*) FROM v_interview_confidential_external").fetchone()[0] == 0      # IV-91


def test_LG10_checkpoint_has_no_resume_answer_or_confidential_text(seeded, runner):
    out = drive(runner, seeded.aid, scripted(default=85), stop_after_asks=5)      # 면접 도중 멈춘 상태
    blob = json.dumps(out["state"], ensure_ascii=False, default=str)
    cps = seeded.execute("SELECT checkpoint::text FROM checkpoints WHERE thread_id=%s", (str(seeded.aid),)).fetchall()
    blob += "".join(c[0] for c in cps)
    assert "배송 경로 추천 API" not in blob and "멱등 키를 도입" not in blob          # 이력서 본문
    assert "답변 3번" not in blob and "hong@example.com" not in blob                  # 답변 글·개인정보
    secret = [r[0][:40] for r in seeded.execute("SELECT chunk_text FROM doc_chunks c JOIN company_docs d USING(doc_id) WHERE d.tier IN (1,2) LIMIT 300").fetchall()]
    assert not any(s in blob for s in secret)                                          # tier 1·2 본문


def test_IV88_resume_after_process_restart_continues_same_item(seeded, runner):
    out = drive(runner, seeded.aid, scripted(default=85), stop_after_asks=4)
    item_before = out["interrupt"]["item"]
    n_before = seeded.execute("SELECT count(*) FROM interview_turn").fetchone()[0]
    runner.close()
    r2 = S2Runner(DB, ce_fn=CE_OK)                          # 새 프로세스처럼: 새 연결·새 그래프, 같은 thread
    try:
        assert r2.pending_interrupt(seeded.aid)["item"] == item_before         # 같은 문항에서 이어진다
        out2 = drive(r2, seeded.aid, scripted(default=85))
        assert out2["status"] == "done"
    finally:
        r2.close()
    assert seeded.execute("SELECT count(*) FROM (SELECT item FROM interview_turn GROUP BY item HAVING count(*)>1) x").fetchone()[0] == 0   # 행 중복 0
    assert seeded.execute("SELECT count(*) FROM interview_turn WHERE supp_of IS NULL").fetchone()[0] == 10
    assert n_before <= 10


def test_IV_A10_graph_version_mismatch_is_rejected(seeded, runner):
    drive(runner, seeded.aid, stop_after_asks=2, agent=True)
    with pytest.raises(VersionConflict):
        runner.resume(seeded.aid, {"phase": "S2", "item": 1, "status": "ok", "text": "x"}, agent=False)


def test_LG33_invalid_resume_value_rejected_and_LG32_wrong_phase_ignored(seeded, runner):
    out = runner.start(seeded.aid)
    assert out["interrupt"]["type"] == "device_check"
    with pytest.raises(ResumeInvalid):
        runner.resume(seeded.aid, {"phase": "S2", "ok": "maybe-not-bool-list", "detail": 5})     # 형식 오류
    r = runner.resume(seeded.aid, {"phase": "S3", "ok": True})                                    # 다른 단계의 사건
    assert r["interrupt"]["type"] == "device_check"                                               # 상태가 바뀌지 않았다
    assert any(f.startswith("ignored_resume_phase") for f in runner.snapshot(seeded.aid)["flags"])
    with pytest.raises(NothingToResume):
        runner.resume(999999999, {"phase": "S2", "ok": True})


def test_IV01_IV02_device_check_three_failures_notify_once_and_wait(seeded, runner):
    out = drive(runner, seeded.aid, device=[False, False, False])
    assert seeded.execute("SELECT count(*) FROM device_check WHERE application_id=%s", (seeded.aid,)).fetchone()[0] == 3
    assert seeded.execute("SELECT count(*) FROM admin_notifications WHERE kind='device_check_failed'").fetchone()[0] == 1
    assert out["state"]["rejected"] == "NO_SHOW"
    assert seeded.execute("SELECT status FROM applications WHERE application_id=%s", (seeded.aid,)).fetchone()[0] == "no_show"
    with pytest.raises(psycopg.errors.CheckViolation):                                            # 4번째 시도는 DB 가 거절(DEVICE_TRIES)
        seeded.execute("INSERT INTO device_check(application_id,try_no,ok,phase) VALUES(%s,4,false,'S2')", (seeded.aid,))


def test_IV01_device_check_retries_then_passes(seeded, runner):
    out = drive(runner, seeded.aid, device=[False, True])
    assert out["status"] == "done"
    assert seeded.execute("SELECT count(*) FROM device_check WHERE application_id=%s", (seeded.aid,)).fetchone()[0] == 2


def test_IV04_gate_rejects_wrong_status_and_missing_consent(conn, runner):
    s1 = seed_case(conn, status="submitted")
    assert runner.start(s1.aid)["rejected"] == "STATUS_NOT_READY"
    assert conn.execute("SELECT count(*) FROM interview_session").fetchone()[0] == 0
    from conftest import _cleanup
    _cleanup(conn)                                              # 시험용 공고(JP-T-01)의 것만 지운다
    s2 = seed_case(conn, status="interview", consent=False)
    out = drive(runner, s2.aid)
    assert out["rejected"] == "CONSENT_REQUIRED"                                                  # N21


def test_R2_status_moves_coding_to_interview_in_a_code_node(conn, runner):
    s = seed_case(conn, status="coding")
    drive(runner, s.aid, stop_after_asks=1)
    assert conn.execute("SELECT status FROM applications WHERE application_id=%s", (s.aid,)).fetchone()[0] == "interview"


def test_FR01_test_applicant_identity_skipped_and_recorded(seeded, runner):
    drive(runner, seeded.aid, stop_after_asks=1)
    st = seeded.execute("SELECT settings->'identity'->>'status' FROM interview_session WHERE application_id=%s", (seeded.aid,)).fetchone()[0]
    assert st == "skipped_no_reference"                                                           # 기준 사진 없음(결정 11-15)


def test_IV_A06_agent_without_tool_calls_falls_back_to_rule_and_finishes(seeded, runner, monkeypatch):
    monkeypatch.setattr(fake, "AGENT_MODE", "no_tool")
    out = drive(runner, seeded.aid, scripted(default=85))
    assert out["status"] == "done"
    assert seeded.execute("SELECT count(*) FROM interview_turn WHERE supp_of IS NULL").fetchone()[0] == 10
    assert "agent_nudge_limit" in out["state"]["flags"]                                           # 재촉 2회 뒤 규칙판으로


def test_IV_A08_agent_failure_falls_back_to_rule(seeded, runner, monkeypatch):
    monkeypatch.setattr(fake, "AGENT_MODE", "error")
    out = drive(runner, seeded.aid, scripted(default=85))
    assert out["status"] == "done" and any(f.startswith("agent_error") for f in out["state"]["flags"])


def test_IV_A08_auth_error_stops_without_fallback(seeded, runner, monkeypatch):
    def boom(*a, **k):
        raise router.AuthError("401")
    monkeypatch.setattr(router, "call_agent", boom)
    with pytest.raises(router.AuthError):                       # 401·403 은 대체 없이 멈춘다
        drive(runner, seeded.aid, scripted(default=85))


def test_IV_A07_parallel_tool_calls_run_only_the_first(seeded, runner, monkeypatch):
    monkeypatch.setattr(fake, "AGENT_MODE", "parallel")
    out = drive(runner, seeded.aid, scripted(default=85))
    assert out["status"] == "done" and out["state"]["s2"]["rejected"] == 0                        # 두 번째(end_interview)는 실행되지 않았다


def test_IV_A03_bad_tail_request_is_rejected_by_tool_and_interview_completes(seeded, runner, monkeypatch):
    monkeypatch.setattr(fake, "AGENT_MODE", "bad_tail")
    out = drive(runner, seeded.aid, scripted(default=85))
    assert out["status"] == "done" and out["state"]["s2"]["rejected"] >= 1                        # 거절은 센다(IV-A02)
    first_kinds = [r[0] for r in seeded.execute("SELECT kind FROM interview_turn WHERE track='tech' ORDER BY item LIMIT 1").fetchall()]
    assert first_kinds == ["main"]                                                                # 기준 미달 꼬리가 실행되지 않았다


def test_IV_A12_hijacked_agent_cannot_change_score(seeded, conn, runner, monkeypatch):
    base = drive(runner, seeded.aid, scripted(default=75))["state"]["result"]["tech_score"]
    aid2 = add_application(conn)                          # 같은 답변·같은 공고의 두 번째 지원 건
    fake._agent_calls.clear()
    fake._agent_calls["n"] = 0
    monkeypatch.setattr(fake, "AGENT_MODE", "inject")     # 에이전트가 중간에 end_interview 를 부르려 한다(탈취된 경우)
    out = drive(runner, aid2, scripted(default=75))
    assert out["state"]["s2"]["rejected"] >= 1            # 도구가 거절했다(문항 수 미달)
    assert out["state"]["result"]["tech_score"] == pytest.approx(base, abs=0.01)                 # 점수 변화 0


def test_LG57_flag_off_runs_rule_graph(seeded, runner):
    out = drive(runner, seeded.aid, scripted(default=85), agent=False)
    assert out["status"] == "done" and out["state"]["graph_version"] == "s2-rule-1"
    assert seeded.execute("SELECT count(*) FROM interview_llm_call WHERE purpose='agent'").fetchone()[0] == 0
    assert seeded.execute("SELECT count(*) FROM interview_turn WHERE supp_of IS NULL").fetchone()[0] == 10

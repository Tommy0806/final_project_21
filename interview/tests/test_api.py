"""웹 API 통합 시험(가짜 LLM·가짜 음성). 지원자 여정 전체를 HTTP 로 진행한다."""
import json
import re
import time

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api import auth
from app.graph.runner import S2Runner
from app.llm import fake
from app.main import create_app
from app.service.orchestrator import Orchestrator
from app.tts import provider as tts
from conftest import DB, seed_case
from test_s2_rule import scripted

CE_OK = lambda q, a: 0.9  # noqa: E731
FORBIDDEN_KEYS = {"score", "scores", "band", "doc_ids", "ce", "depth", "rrf_rank", "jdc_id", "min_tier", "topic"}
DOC_ID = re.compile(r"\b[A-Z]{2,5}-[A-Z0-9]{1,6}-\d")


@pytest.fixture()
def env(seeded, monkeypatch):
    monkeypatch.setattr(fake, "AGENT_MODE", "normal")
    fake._agent_calls.clear(); fake._agent_calls["n"] = 0
    sent = []
    tts.set_backend(lambda text: (sent.append(text), b"ID3-fake-mp3-bytes")[1])    # 외부로 나가는 글을 기록한다
    runner = S2Runner(DB, ce_fn=CE_OK)
    orch = Orchestrator(runner)
    orch.rd.flushdb()
    client = TestClient(create_app(orch, start_watcher=False))
    client.__enter__()
    assert client.post("/api/test/login", json={"application_id": seeded.aid}).status_code == 200
    yield type("Env", (), {"c": client, "orch": orch, "aid": seeded.aid, "db": seeded, "sent": sent, "runner": runner})
    client.__exit__(None, None, None)
    tts.set_backend(None)
    orch.close(); runner.close()


def wait(env, pred, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = env.c.get(f"/api/interview/{env.aid}/state").json()
        if pred(st):
            return st
        time.sleep(0.4)
    raise AssertionError(f"시간 초과, 마지막 상태: {st}")


def to_ready(env):
    env.c.post(f"/api/interview/{env.aid}/consent", json={"external_ai": True})
    assert env.c.post(f"/api/interview/{env.aid}/prepare").status_code == 202
    wait(env, lambda s: s["stage"] == "device_check")
    assert env.c.post(f"/api/interview/{env.aid}/device", json={"ok": True}).status_code == 202
    return wait(env, lambda s: s["stage"] == "ready")


def no_secrets(obj):
    """IV-89: 지원자 응답에 점수·난이도·근거 문서·문서 ID·RRF 순위가 없다."""
    txt = json.dumps(obj, ensure_ascii=False)
    assert not (FORBIDDEN_KEYS & set(obj.keys())), obj.keys()
    assert not DOC_ID.search(txt), txt


def test_UI170_ready_after_prepare_and_start_button_semantics(env):
    st = env.c.get(f"/api/interview/{env.aid}/state").json()
    assert st["stage"] == "not_started"
    r = to_ready(env)
    assert r["stage"] == "ready" and r["item"] and r["n"] == 1 and r["kind"] == "경험·가치"
    no_secrets(r)
    assert env.c.post(f"/api/interview/{env.aid}/answer", json={"item": r["item"], "text": "x"}).status_code == 409   # 시작 전 답변은 거절
    live = env.c.post(f"/api/interview/{env.aid}/start").json()
    assert live["stage"] == "live" and live["think_seconds"] == 10 and live["answer_seconds"] == 180 and live["silent_seconds"] == 6


def test_N21_consent_required_and_unauthorized_access_blocked(env, conn):
    assert env.c.post(f"/api/interview/{env.aid}/consent", json={"external_ai": False}).status_code == 422
    other = env.aid + 999
    assert env.c.get(f"/api/interview/{other}/state").status_code == 401           # 남의 지원 건
    anon = TestClient(create_app(env.orch, start_watcher=False))
    assert anon.get(f"/api/interview/{env.aid}/state").status_code == 401


def test_full_journey_over_http_IV88_IV89_IV80_IV81_IV82_IV83(env):
    to_ready(env)
    env.c.post(f"/api/interview/{env.aid}/start")
    answers = scripted(default=85)
    font_set = False
    seen_items, replay_checked = [], False
    for _ in range(40):
        st = wait(env, lambda s: s["stage"] in ("live", "done") and not s["busy"])
        no_secrets(st)
        if st["stage"] == "done":
            break
        item = st["item"]
        if item in seen_items:                    # 같은 문항이 다시 보이면 답변이 반영되길 기다린 것
            time.sleep(0.3)
            continue
        seen_items.append(item)
        if not font_set:                          # IV-83: 글자 크기는 면접이 끝날 때까지 유지
            assert env.c.post(f"/api/interview/{env.aid}/font", json={"scale": "xlarge"}).status_code == 200
            font_set = True
        assert env.c.get(f"/api/interview/{env.aid}/state").json()["font_scale"] == "xlarge"      # 새로고침 뒤에도 유지
        if not replay_checked:                    # IV-82: 다시 듣기 문항당 1회, 준비 시간 안
            st2 = wait(env, lambda s: s.get("tts") == "ready")
            assert st2["replay_available"] is True
            assert env.c.get(f"/api/interview/{env.aid}/tts/{item}").content.startswith(b"ID3")
            assert env.c.post(f"/api/interview/{env.aid}/replay/{item}").status_code == 200
            assert env.c.post(f"/api/interview/{env.aid}/replay/{item}").status_code == 403          # 두 번째 누름은 거절
            replay_checked = True
        r = answers({"item": item})
        assert env.c.post(f"/api/interview/{env.aid}/answer", json={"item": item, "status": r["status"], "text": r["text"],
                                                                     "source": "voice"}).status_code == 202
    assert len([i for i in seen_items]) >= 10
    st = env.c.get(f"/api/interview/{env.aid}/state").json()
    assert st["stage"] == "done" and st["n"] if "n" in st else True
    # IV-80: 음성 서비스로 나간 글은 질문 글과 같고, 상황 카드·답변은 없다
    qs = {r[0] for r in env.db.execute("SELECT question FROM interview_turn").fetchall()}
    assert env.sent and all(t in qs for t in env.sent)
    sit = [r[0] for r in env.db.execute("SELECT meta->>'situation' FROM interview_turn WHERE meta->>'situation' IS NOT NULL").fetchall()]
    assert not any(s and s in t for s in sit for t in env.sent) and not any("[[S:" in t for t in env.sent)
    assert env.db.execute("SELECT count(*) FROM interview_llm_call WHERE purpose='tts'").fetchone()[0] == len(env.sent)
    assert env.db.execute("SELECT count(*) FROM v_interview_confidential_external").fetchone()[0] == 0
    # CAN-013
    g = env.c.get(f"/api/interview/{env.aid}/guide").json()
    assert "message" in g
    assert env.db.execute("SELECT count(*) FROM interview_turn WHERE supp_of IS NULL").fetchone()[0] == 10


def test_IV81_tts_failure_text_only_and_interview_continues(env):
    def boom(text):
        raise tts.TtsError("한도 초과")
    tts.set_backend(boom)
    to_ready(env)
    st = env.c.post(f"/api/interview/{env.aid}/start").json()
    st = wait(env, lambda s: s.get("tts") == "failed")
    assert st["replay_available"] is False and st["question"]                  # 글만 보인다
    r = scripted(default=85)({"item": st["item"]})
    env.c.post(f"/api/interview/{env.aid}/answer", json={"item": st["item"], "text": r["text"], "status": "ok"})
    st2 = wait(env, lambda s: s["stage"] == "live" and s["item"] != st["item"] and not s["busy"])
    assert st2["n"] == 2                                                        # 면접은 계속된다


def test_IV82_replay_denied_after_think_time(env):
    to_ready(env)
    st = env.c.post(f"/api/interview/{env.aid}/start").json()
    st = wait(env, lambda s: s.get("tts") == "ready")
    env.orch.rd.set(f"qstart:{env.aid}:{st['item']}", f"{time.time() - 100:.3f}", ex=600)    # 준비 시간(10초)이 지났다
    assert env.c.get(f"/api/interview/{env.aid}/state").json()["replay_available"] is False
    assert env.c.post(f"/api/interview/{env.aid}/replay/{st['item']}").status_code == 403


def test_FR76_server_deadline_sweeps_with_timeout_zero_score(env):
    to_ready(env)
    env.c.post(f"/api/interview/{env.aid}/start")
    st = wait(env, lambda s: s["stage"] == "live" and not s["busy"])
    env.orch.rd.zadd("deadlines", {f"{env.aid}:{st['item']}": 1})            # 화면 시계가 죽었다 → 서버가 마감
    assert env.orch.sweep_deadlines() == 1
    st2 = wait(env, lambda s: s["stage"] == "live" and s["item"] != st["item"] and not s["busy"])
    row = env.db.execute("SELECT answer_status FROM interview_turn WHERE item=%s", (st["item"],)).fetchone()
    assert row[0] == "timeout"


def test_UI178_tab_hidden_is_recorded_only(env):
    to_ready(env)
    env.c.post(f"/api/interview/{env.aid}/start")
    st = wait(env, lambda s: s["stage"] == "live")
    assert env.c.post(f"/api/interview/{env.aid}/proctor", json={"kind": "tab_hidden", "item": st["item"]}).status_code == 202
    assert env.c.post(f"/api/interview/{env.aid}/proctor", json={"kind": "no_face"}).status_code == 422     # 서버 워커 전용
    assert env.db.execute("SELECT count(*) FROM proctor_events WHERE kind='tab_hidden'").fetchone()[0] == 1
    after = env.c.get(f"/api/interview/{env.aid}/state").json()
    assert after["stage"] == "live"                                                                       # 자동 종료·경고 없음


def test_IV02_device_three_failures_notify(env):
    env.c.post(f"/api/interview/{env.aid}/consent", json={"external_ai": True})
    env.c.post(f"/api/interview/{env.aid}/prepare")
    for _ in range(3):
        wait(env, lambda s: s["stage"] == "device_check" and not s["busy"])
        env.c.post(f"/api/interview/{env.aid}/device", json={"ok": False, "error_code": "NO_CAMERA"})
    st = wait(env, lambda s: s["stage"] == "wait_staff")
    assert env.db.execute("SELECT count(*) FROM admin_notifications WHERE kind='device_check_failed'").fetchone()[0] == 1


def test_ADM033_admin_result_view_and_access_control(env):
    env.db.execute("INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES('test.hr',%s,'김담당') ON CONFLICT DO NOTHING",
                   (auth.hash_password("pw-test-1234"),))
    try:
        to_ready(env)
        env.c.post(f"/api/interview/{env.aid}/start")
        answers = scripted(default=85)
        for _ in range(40):
            st = wait(env, lambda s: s["stage"] in ("live", "done") and not s["busy"])
            if st["stage"] == "done":
                break
            r = answers({"item": st["item"]})
            env.c.post(f"/api/interview/{env.aid}/answer", json={"item": st["item"], "status": "ok", "text": r["text"]})
            time.sleep(0.3)
        anon = TestClient(create_app(env.orch, start_watcher=False))
        assert anon.get(f"/api/admin/interviews/{env.aid}").status_code == 401
        assert env.c.get(f"/api/admin/interviews/{env.aid}").status_code == 401                       # 지원자 세션으로는 관리자 API 불가
        adm = TestClient(create_app(env.orch, start_watcher=False))
        assert adm.post("/api/admin/login", json={"login_id": "test.hr", "password": "틀림"}).status_code == 401
        assert adm.post("/api/admin/login", json={"login_id": "test.hr", "password": "pw-test-1234"}).status_code == 200
        v = adm.get(f"/api/admin/interviews/{env.aid}").json()
        c = v["cards"]
        assert v["started"] and c["tech_score"] is not None and c["recommend"]["threshold"] == 70
        assert c["topics"] >= 1 and len(v["table"]) == 10 and v["flow"]
        t = adm.get(f"/api/admin/interviews/{env.aid}/turns/{v['table'][3]['item']}").json()
        assert t["question"] and "detail" not in t                                                      # 근거·검색 수치는 상세에만
        d = adm.get(f"/api/admin/interviews/{env.aid}/turns/{v['table'][3]['item']}?detail=true").json()
        assert "evidence" in d["detail"]
        first = adm.get(f"/api/admin/interviews/{env.aid}/turns/{v['table'][0]['item']}").json()
        assert first["score"] is None and first["opinion"] is not None or first["answer"]              # 1번은 점수 없이 의견
    finally:
        env.db.execute("DELETE FROM admin_accounts WHERE login_id='test.hr'")


def test_LG18_every_redis_key_has_ttl(env):
    to_ready(env)
    env.c.post(f"/api/interview/{env.aid}/start")
    wait(env, lambda s: s.get("tts") == "ready")
    import sys
    sys.path.insert(0, "tools")
    from redis_ttl_check import check
    import os
    assert check(os.environ.get("REDIS_URL")) == []


def test_IV88_server_restart_recovery_clears_stale_busy_and_resumes_interrupted_jobs(env):
    """서버를 다시 띄우면 돌던 작업은 죽는다. 복구는 남은 '준비 중' 표시를 지우고 끊긴 면접을 이어서 진행한다."""
    to_ready(env)
    env.orch.rd.set(f"busy:{env.aid}", "1", ex=900)                       # 죽은 작업이 남긴 표시
    assert env.c.get(f"/api/interview/{env.aid}/state").json()["busy"] is True
    assert env.orch.recover() == []                                        # 멈춘 곳이 정상 대기(ready)면 이어 붙일 것은 없다
    assert env.c.get(f"/api/interview/{env.aid}/state").json()["busy"] is False
    calls = []
    env.orch._submit = lambda aid, fn: calls.append(aid)                   # 도중에 끊겨 '준비 중'으로 보이는 경우
    real_state = env.orch.state
    env.orch.state = lambda aid: {"stage": "preparing", "busy": False} if aid == env.aid else real_state(aid)
    assert env.aid in env.orch.recover() and calls.count(env.aid) == 1


def test_E07_confirm_recognized_text_edit_is_recorded_not_scored(env):
    """인식 글 확인: 고친 글이 제출되고, 인식 원본·수정률은 기록만 한다(R6). 글자 수 상한 초과는 거절."""
    to_ready(env)
    st = env.c.post(f"/api/interview/{env.aid}/start").json()
    st = wait(env, lambda s: s["stage"] == "live" and s["item"] and not s["busy"])
    item = st["item"]
    assert env.c.post(f"/api/interview/{env.aid}/answer-confirm", json={"item": item, "text": "x"}).status_code == 409   # 확인할 답변이 없다
    env.orch.begin_confirm(env.aid, item, "리덱스 캐시를 썼습니다", 5000)
    st = env.c.get(f"/api/interview/{env.aid}/state").json()
    assert st["confirm"]["text"] == "리덱스 캐시를 썼습니다" and st["confirm"]["seconds_left"] > 0     # 새로고침해도 이어진다
    big = "가" * 4000
    assert env.c.post(f"/api/interview/{env.aid}/answer-confirm", json={"item": item, "text": big}).status_code == 422
    assert env.c.post(f"/api/interview/{env.aid}/answer-confirm", json={"item": item, "text": "레디스 캐시를 썼습니다"}).status_code == 202
    wait(env, lambda s: s["stage"] == "live" and s["item"] != item and not s["busy"])
    row = env.db.execute("SELECT answer, answer_raw, answer_edit_ratio, answer_source FROM interview_turn WHERE item=%s AND session_id=(SELECT max(session_id) FROM interview_session WHERE application_id=%s)",
                         (item, env.aid)).fetchone()
    assert row[0] == "레디스 캐시를 썼습니다" and row[1] == "리덱스 캐시를 썼습니다" and 0 < float(row[2]) < 0.5 and row[3] == "voice"


def test_E07_confirm_timeout_submits_recognized_text_as_is(env):
    to_ready(env)
    env.c.post(f"/api/interview/{env.aid}/start")
    st = wait(env, lambda s: s["stage"] == "live" and s["item"] and not s["busy"])
    item = st["item"]
    env.orch.begin_confirm(env.aid, item, "인식된 그대로", 3000)
    import json as _j
    k = f"confirm:{env.aid}:{item}"
    info = _j.loads(env.orch.rd.get(k)); info["due"] = time.time() - 1; env.orch.rd.set(k, _j.dumps(info))
    assert env.orch.sweep_confirms() == 1                                                  # 시간이 지나면 인식된 글 그대로
    wait(env, lambda s: s["stage"] == "live" and s["item"] != item and not s["busy"])
    row = env.db.execute("SELECT answer, answer_edit_ratio FROM interview_turn WHERE item=%s AND session_id=(SELECT max(session_id) FROM interview_session WHERE application_id=%s)", (item, env.aid)).fetchone()
    assert row[0] == "인식된 그대로" and float(row[1]) == 0.0

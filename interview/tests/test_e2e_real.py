"""11단계 E2E — 실제 LLM 판(REAL_LLM=1 일 때만 돈다). 외부 LLM 은 Anthropic, 음성(TTS)은 가짜로 둔다(무료 요금제 한도 보호).
가짜 판과 같은 흐름을 지원자 3명으로 줄여 돈다: alice·bob 은 1차 합격 → 코딩 → 화상 → 최종(합격·보류), eve 는 1차 불합격.
결과가 나빠도 프롬프트를 고쳐 다시 재지 않는다. 지표(호출 수·실패·대체 경로·단계별 시간)는 data/real_e2e_report.json 에 남긴다."""
import json
import os
import time

import pytest

import test_e2e as E
from app.api import auth
from app.graph.runner import S2Runner
from app.service.orchestrator import Orchestrator
from app.settings import ROOT
from app.tts import provider as tts
from conftest import DB
from test_accounts_apps import purge_accounts
from test_d_agent import cleanup as d_cleanup

pytestmark = pytest.mark.skipif(os.environ.get("REAL_LLM") != "1", reason="REAL_LLM=1 일 때만 돈다(실제 Anthropic 호출·비용)")
REPORT = ROOT / "data" / "real_e2e_report.json"
PEOPLE = ["alice", "bob", "eve"]

STRONG = ("말씀하신 부분은 제가 배송 경로 추천 API를 만들 때 직접 겪은 문제와 닿아 있습니다. 주문이 몰리는 시간에 응답이 2초 넘게 늦어졌는데, "
          "먼저 지연이 어디서 생기는지 구간별 p95 지표를 찍어 확인했습니다. 원인은 경로 계산을 요청 스레드에서 바로 돌린 것이었고, 계산 요청을 Redis 대기열로 넘기고 "
          "작업자가 꺼내 처리하도록 바꿨습니다. 같은 요청이 재시도로 두 번 들어오면 결과가 두 번 저장되는 문제가 생겨서 요청마다 멱등 키를 두고, 이미 처리한 키는 저장된 결과를 "
          "돌려주게 했습니다. 바꾼 뒤에는 p95가 400ms 안으로 내려왔고, 대기열 길이와 재시도 횟수를 대시보드에 올려 다시 늘어나면 바로 보이게 했습니다. "
          "확신이 없을 때는 바로 배포하지 않고 작은 비율로 먼저 내보내 지표를 본 뒤 넓혔습니다.")
WEAK = ("그 부분은 잘 기억나지 않지만 아마 캐시를 쓰면 빨라질 것 같습니다. 팀에서 정해 준 방식대로 했고 특별히 문제는 없었습니다.")


def strong_answer(view):
    return {"status": "ok", "text": STRONG}


def weak_answer(view):
    return {"status": "ok", "text": WEAK}


@pytest.fixture()
def real_world(conn, tmp_path, monkeypatch):
    """test_d_agent.denv 와 같지만 가짜 LLM 을 강제하지 않는다. 운영 코퍼스 폴더만 임시 폴더로 바꾼다."""
    from app import settings as S
    from app.service import notices
    monkeypatch.setitem(S.settings()["corpus"], "runtime_dir", str(tmp_path / "corpus"))
    monkeypatch.setenv("NOTICE_TEST_TO", "inbox@test.local")
    monkeypatch.setitem(E.TO, "stage", 1200)
    for k in ("prep", "grade", "after_coding", "after_iv", "report"):
        monkeypatch.setitem(E.TO, k, 1500)
    monkeypatch.setitem(E.TO, "iv", 600)
    monkeypatch.setattr(E, "PUBLISH_REGEN", 2)
    d_cleanup(conn)
    sent, mails = [], []
    tts.set_backend(lambda text: (sent.append(text), b"ID3-fake-mp3-bytes")[1])
    notices.set_sender(lambda to, subject, body: mails.append((to, subject, body)))
    runner = S2Runner(DB)                                                                                  # 교차 인코더도 실제 모델
    orch = Orchestrator(runner)
    orch.rd.flushdb()
    purge_accounts(conn)
    conn.execute("INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES(%s,%s,'E2E담당') ON CONFLICT(login_id) DO UPDATE SET password_hash=excluded.password_hash",
                 (E.ADMIN[0], auth.hash_password(E.ADMIN[1])))
    w = E.World(conn, orch, runner)
    w.mails, w.sent = mails, sent
    assert w.admin.post("/api/admin/login", json={"login_id": E.ADMIN[0], "password": E.ADMIN[1]}).status_code == 200
    yield w
    try:
        for c in [w.admin] + [p["c"] for p in w.people.values()]:
            c.__exit__(None, None, None)
    finally:
        notices.set_sender(None)
        tts.set_backend(None)
        orch.close()
        runner.close()
        E.wipe(conn, w.codes)
        conn.execute("DELETE FROM admin_accounts WHERE login_id=%s", (E.ADMIN[0],))


def q(db, sql, args=()):
    try:
        return db.execute(sql, args).fetchall()
    except Exception as e:  # noqa: BLE001  보고서는 시험이 실패해도 남긴다
        return [("query_failed", str(e)[:120])]


def metrics(w, times: dict, reached: str, error: str | None) -> dict:
    db = w.db
    aid = {k: v["aid"] for k, v in w.people.items()}
    ids = list(aid.values())
    sess = [r[0] for r in q(db, "SELECT session_id FROM interview_session WHERE application_id = ANY(%s)", (ids,)) if isinstance(r[0], int)]
    calls = {
        "screening": q(db, "SELECT node, count(*), count(fail_reason), coalesce(sum(latency_ms),0) FROM screening_llm_call WHERE application_id = ANY(%s) GROUP BY node ORDER BY node", (ids,)),
        "coding": q(db, "SELECT node, count(*), count(fail_reason), coalesce(sum(latency_ms),0) FROM coding_llm_call WHERE application_id = ANY(%s) GROUP BY node ORDER BY node", (ids,)),
        "interview": q(db, "SELECT purpose, count(*), count(fail_reason), coalesce(sum(latency_ms),0) FROM interview_llm_call WHERE session_id = ANY(%s) GROUP BY purpose ORDER BY purpose", (sess,)),
        "final_report": q(db, "SELECT node, count(*), count(fail_reason), coalesce(sum(latency_ms),0) FROM final_report_llm_call WHERE application_id = ANY(%s) GROUP BY node ORDER BY node", (ids,)),
        "doc_tools": q(db, "SELECT tool, count(*) FROM doc_tool_calls GROUP BY tool ORDER BY tool"),
        "ranking_runs": q(db, "SELECT count(*) FROM llm_ranking_run WHERE posting_code = ANY(%s)", (w.codes,)),
    }
    per = {}
    for who, a in aid.items():
        per[who] = {
            "status": q(db, "SELECT status, end_status, purged_at IS NOT NULL FROM applications WHERE application_id=%s", (a,)),                 # 삭제된 건은 평가·호출 기록이 지워진다(보관 규칙)
            "turns": q(db, """SELECT t.item, t.kind, t.band, e.total, t.answer_status FROM interview_turn t JOIN interview_session s USING(session_id)
                              LEFT JOIN interview_eval e ON e.session_id=t.session_id AND e.item=t.item WHERE s.application_id=%s ORDER BY t.item""", (a,)),
            "screening": q(db, "SELECT count(*) FROM screening_evaluations WHERE application_id=%s", (a,)),
            "coding": q(db, """SELECT r.q3_scaled, r.q3_grade, r.interview_band, r.band_source, r.fallback_flags, r.s1_trace->>'path', r.s1_llm_calls
                               FROM coding_result r JOIN coding_session s USING(session_id) WHERE s.application_id=%s AND s.deadline_at IS NOT NULL""", (a,)),
            "interview": q(db, "SELECT r.tech_score FROM interview_result r JOIN interview_session s USING(session_id) WHERE s.application_id=%s", (a,)),
            "report": q(db, "SELECT status, conclusion, judge_calls FROM final_report WHERE application_id=%s ORDER BY report_id", (a,)),
        }
    out = {"reached": reached, "error": error, "seconds": times, "publish_log": getattr(w, "publish_log", []), "calls": calls, "per_applicant": per}
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return out


def test_E2E_REAL_document_to_final_with_real_llm(real_world):
    w = real_world
    times, reached, err = {}, "start", None
    t = time.time

    def mark(name, t0):
        times[name] = round(t() - t0, 1)

    try:
        t0 = t(); w.codes = E.publish_postings(w); mark("1_document_to_postings", t0); reached = "postings"
        w.target = next(c for c in w.codes if w.db.execute("SELECT career_levels FROM job_postings WHERE posting_code=%s AND job_family='BE'", (c,)).fetchone() == (["신입"],))
        t0 = t()
        saved, E.FATES = E.FATES, PEOPLE                                                                          # 지원 3명(apply_all 은 모듈의 FATES 를 읽는다)
        try:
            E.apply_all(w, w.target)
        finally:
            E.FATES = saved
        mark("2_apply", t0); reached = "applied"
        aid = {k: v["aid"] for k, v in w.people.items()}
        w.at(7.1)
        t0 = t(); r = w.tick(); mark("3_screening_T7", t0)
        assert r["screen_start"] == 3, r
        times["screening_snapshot"] = {who: q(w.db, """SELECT count(*), (SELECT count(*) FROM screening_llm_call c WHERE c.application_id=%s)
                                                      FROM screening_evaluations WHERE application_id=%s""", (a, a)) for who, a in aid.items()}       # 평가 건수·호출 수(삭제 전)
        reached = "screened"
        for who, d in (("alice", "pass"), ("bob", "pass"), ("eve", "fail")):
            x = w.admin.post(f"/api/admin/postings/{w.target}/screen", json={"application_id": aid[who], "decision": d})
            assert x.status_code == 201, x.text
        w.at(14.1)
        r = w.tick()
        assert r["screen_due"] == 3, r
        reached = "first_round_confirmed"
        t0 = t(); E.take_coding(w, "alice"); mark("6a_coding_alice", t0)
        t0 = t(); E.take_coding(w, "bob", wrong_slot1=True); mark("6b_coding_bob", t0); reached = "coded"
        t0 = t(); E.take_interview(w, "alice", answer_fn=strong_answer); mark("6c_interview_alice", t0)
        t0 = t(); E.take_interview(w, "bob", answer_fn=weak_answer); mark("6d_interview_bob", t0); reached = "interviewed"
        w.at(35.1)
        t0 = t()
        w.tick()
        E.wait_for(lambda: w.db.execute("SELECT count(*) FROM final_report WHERE application_id = ANY(%s)", ([aid["alice"], aid["bob"]],)).fetchone()[0] >= 2, E.TO["report"], 5, "보고서")
        for _ in range(3):
            w.tick()
        mark("8_reports_and_rank_T35", t0)
        ranked = {x[0] for x in w.db.execute("SELECT application_id FROM v_final_ranking WHERE posting_code=%s", (w.target,)).fetchall()}
        assert {aid["alice"], aid["bob"]} <= ranked
        reached = "ranked"
        board = w.admin.get("/api/admin/final", params={"posting": w.target}).json()["board"]
        assert board["status"]["open"] is True, board["status"]
        rep = {i["application_id"]: i for i in board["items"]}
        for who, d in (("alice", "pass"), ("bob", "hold")):
            x = w.admin.post("/api/admin/final/decide", json={"application_id": aid[who], "report_id": rep[aid[who]]["report_id"], "decision": d})
            assert x.status_code == 201, x.text
        w.at(42.1)
        assert w.tick()["final_announced"] == 2
        w.at(43.1)
        w.tick()
        st = dict(w.db.execute("SELECT application_id, status FROM applications WHERE application_id = ANY(%s)", (list(aid.values()),)).fetchall())
        assert (st[aid["alice"]], st[aid["bob"]], st[aid["eve"]]) == ("final_pass", "final_fail", "screen_rejected")
        reached = "final_announced"
        for who in PEOPLE:                                                                                         # 지원자 화면에 점수·판정·공고 코드 없음
            txt = E.my_apps_text(w, who)
            assert not any(x in txt for x in E.SCORE_WORDS), txt
        assert w.db.execute("SELECT count(*) FROM v_interview_confidential_external").fetchone()[0] == 0           # 기밀(tier 1·2) 원문이 외부 LLM 으로 간 기록 0건(R4)
        assert w.db.execute("SELECT count(*) FROM v_screening_confidential_external").fetchone()[0] == 0
    except BaseException as e:
        err = f"{type(e).__name__}: {str(e)[:500]}"
        raise
    finally:
        metrics(w, times, reached, err)

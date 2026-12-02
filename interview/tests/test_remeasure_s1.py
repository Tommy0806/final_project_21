"""13단계 재측정 — S1 3번 준비(REMEASURE=1 일 때만, 실제 LLM). 에이전트판(AGENT_LEAD_S1 기본)과 규칙판(AGENT_LEAD_S1=0)을 같은 조건으로.
시나리오: normal(1·2번 정답 → 높은 등급), low(1번 정답·2번 오답 → 약점 있음). 회차마다 data/remeasure/s1_<시나리오>_<판>_<회차>.json.
설정·프롬프트를 바꾸지 않는다. 결과가 나빠도 그대로 기록한다."""
import json
import os
import pathlib
import time

import pytest

from app.s1 import grade as G
from app.s1 import prepare as PR
from app.s1 import session as S
from test_s1_session import answer, slot_problem, waiting

pytestmark = pytest.mark.skipif(os.environ.get("REMEASURE") != "1", reason="REMEASURE=1 일 때만(실제 LLM·긴 시간)")
OUT = pathlib.Path(__file__).resolve().parent.parent / "data" / "remeasure"
RUNS = int(os.environ.get("REMEASURE_S1_RUNS", "5"))
CASES = [(sc, v, r) for sc in ("normal", "low") for v in ("agent", "rule") for r in range(1, RUNS + 1)]


@pytest.mark.parametrize("scenario,version,run", CASES, ids=[f"{s}-{v}-{r}" for s, v, r in CASES])
def test_remeasure_s1(seeded, monkeypatch, scenario, version, run):
    OUT.mkdir(parents=True, exist_ok=True)
    dest = OUT / f"s1_{scenario}_{version}_{run}.json"
    if dest.exists() and os.environ.get("REMEASURE_FORCE") != "1":
        pytest.skip("이미 측정함")
    monkeypatch.delenv("LLM_FAKE", raising=False)
    if version == "rule":
        monkeypatch.setenv("AGENT_LEAD_S1", "0")
    else:
        monkeypatch.delenv("AGENT_LEAD_S1", raising=False)
    db = seeded
    aid = waiting(db)
    sid = S.start(db, aid)["session_id"]
    S.submit(db, aid, 1, "python", answer(db, slot_problem(db, aid, 1)))
    S.submit(db, aid, 2, "python", answer(db, slot_problem(db, aid, 2)) if scenario == "normal" else "import sys\nprint(0)\n")
    S.finish_slot(db, aid, 1)
    S.finish_slot(db, aid, 2)
    assert S.wait_grading(db, sid, 300)
    parts = {r[0]: float(r[1] or 0) for r in db.execute("""SELECT a.slot, (SELECT partial_score FROM coding_submission s WHERE s.attempt_id=a.attempt_id ORDER BY submission_id DESC LIMIT 1)
                                                            FROM coding_attempt a WHERE a.session_id=%s""", (sid,)).fetchall()}
    dec = G.decide(parts[1], parts[2])
    t0 = time.time()
    res, err = None, None
    try:
        res = PR.Prep(db, aid, sid, dec).run()
    except Exception as e:  # noqa: BLE001  실패도 결과로 남긴다
        err = f"{type(e).__name__}: {str(e)[:300]}"
    secs = time.time() - t0
    tr = (res or {}).get("trace") or {}
    steps = tr.get("steps") or []
    calls = db.execute("SELECT node, provider, count(*), count(fail_reason), coalesce(sum(latency_ms),0) FROM coding_llm_call WHERE application_id=%s GROUP BY 1,2 ORDER BY 1",
                       (aid,)).fetchall()
    grading = [r[0] for r in db.execute("""SELECT j.elapsed_ms FROM coding_grading_jobs j JOIN coding_submission s USING(submission_id) JOIN coding_attempt a USING(attempt_id)
                                           WHERE a.session_id=%s AND j.elapsed_ms IS NOT NULL""", (sid,)).fetchall()]
    verifies = [s for s in steps if "verify" in str(s.get("step") or s.get("tool") or "")]
    rec = {"scenario": scenario, "version": version, "run": run, "seconds": round(secs, 1), "error": err,
           "grade": dec.get("grade"), "avg": dec.get("avg"), "path": tr.get("path"), "fallback": (res or {}).get("fallback"), "flags": (res or {}).get("flags"),
           "problem_id": (res or {}).get("problem_id"), "llm_calls_work": (res or {}).get("llm_calls"), "llm_by_node": tr.get("llm_by_node"),
           "elapsed_s": tr.get("elapsed_s"), "critic_ran": tr.get("critic_ran"), "rewrites": tr.get("rewrites"),
           "first_verify_ok": (bool(verifies) and bool(verifies[0].get("ok"))) if verifies else None,
           "rejected": [s for s in steps if s.get("step") == "rejected"], "agent": tr.get("agent"),
           "calls": [list(c) for c in calls], "agent_calls": sum(c[2] for c in calls if c[0] == "agent"),
           "grading_ms": grading, "steps": steps[:40]}
    dest.write_text(json.dumps(rec, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    assert err is None, err
    assert res["problem_id"]                                                                 # 어떤 경우에도 3번 문제는 정해진다

"""실제 Anthropic 으로 S1 3번 준비를 한 번 돌려 본다(REAL_LLM=1 일 때만). 1·2번 리뷰, HyDE, 검색, 출제, 검증(Python·Java 실행)이 전부 실제 호출이다.
1번은 정답, 2번은 일부러 틀린 코드를 내서 약점이 있는 경로(검색 유형 선택·critic 조건)를 탄다.
결과가 기준보다 나빠도 프롬프트를 계속 고쳐 맞추지 않는다. 그대로 보고한다(CLAUDE.md)."""
import os

import pytest

from app.s1 import grade as G
from app.s1 import prepare as PR
from app.s1 import session as S
from conftest import DB  # noqa: F401
from test_s1_session import answer, slot_problem, waiting

pytestmark = pytest.mark.skipif(os.environ.get("REAL_LLM") != "1", reason="REAL_LLM=1 일 때만 실제 LLM 을 부른다")


def test_real_S1_prepare_slot3_with_weakness(seeded, monkeypatch):
    monkeypatch.delenv("LLM_FAKE", raising=False)
    monkeypatch.delenv("AGENT_LEAD_S1", raising=False)                                   # 기본: 에이전트판
    db = seeded
    aid = waiting(db)
    sid = S.start(db, aid)["session_id"]
    S.submit(db, aid, 1, "python", answer(db, slot_problem(db, aid, 1)))
    S.submit(db, aid, 2, "python", "import sys\nprint(0)\n")                             # 2번은 오답
    S.finish_slot(db, aid, 1)
    S.finish_slot(db, aid, 2)
    assert S.wait_grading(db, sid, 300)
    parts = {r[0]: float(r[1] or 0) for r in db.execute("""SELECT a.slot, (SELECT partial_score FROM coding_submission s WHERE s.attempt_id=a.attempt_id ORDER BY submission_id DESC LIMIT 1)
                                                            FROM coding_attempt a WHERE a.session_id=%s""", (sid,)).fetchall()}
    dec = G.decide(parts[1], parts[2])
    res = PR.Prep(db, aid, sid, dec).run()
    print("\nGRADE", dec["avg"], dec["base"], dec["grade"])
    print("PATH", res["trace"]["path"], "FALLBACK", res["fallback"], "FLAGS", res["flags"], "LLM", res["llm_calls"], res["trace"].get("llm_by_node"), "ELAPSED", res["trace"].get("elapsed_s"))
    for st in res["trace"]["steps"]:
        print("STEP", st)
    print("TYPE", (res["trace"].get("type_choice") or {}).get("type"), (res["trace"].get("type_choice") or {}).get("reason"))
    print("DOCS", res["trace"].get("related_doc_ids"))
    calls = db.execute("SELECT node, provider, model, latency_ms, fail_reason FROM coding_llm_call WHERE application_id=%s ORDER BY call_id", (aid,)).fetchall()
    for c in calls:
        print("CALL", c)
    if res["problem_id"] and not res["fallback"]:
        title, st = db.execute("SELECT title, statement FROM coding_problem WHERE problem_id=%s", (res["problem_id"],)).fetchone()
        print("PROBLEM", title, "|", st[:300])
    assert res["problem_id"]                                                              # 어떤 경우에도 3번 문제는 정해진다(생성 또는 대체)
    assert res["llm_calls"] <= 6                                                          # 작업 호출 상한
    assert not [c for c in calls if c[4] and "Auth" in c[4]]

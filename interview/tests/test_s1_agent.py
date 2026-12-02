"""7-2단계 S1 에이전트판·규칙판(CT-A01~A05, T-CT-06·24·30): 도구가 순서 위반을 거절하고, 상한과 시간을 넘으면 대체 문제로 가며, 에이전트 장애는 규칙판이 이어받는다."""
import pytest

from app.llm import fake
from app.s1 import generate as GEN
from app.s1 import prepare as PR
from app.s1 import review as RV
from app.s1 import session as S
from app.s1.tools import Rejected, S1Tools
from conftest import DB  # noqa: F401
from test_s1_session import answer, slot_problem, waiting


@pytest.fixture()
def ready(seeded):
    """1·2번을 만점으로 끝낸 지원 건(3번 준비 직전). 돌려주는 값: (conn, aid, sid, decision)."""
    db = seeded
    aid = waiting(db)
    sid = S.start(db, aid)["session_id"]
    for slot in (1, 2):
        S.submit(db, aid, slot, "python", answer(db, slot_problem(db, aid, slot)))
        S.finish_slot(db, aid, slot)
    assert S.wait_grading(db, sid, 120)
    from app.s1 import grade as G
    return db, aid, sid, G.decide(100.0, 100.0)


@pytest.fixture(autouse=True)
def reset_mode():
    fake.S1_AGENT_MODE = "normal"
    yield
    fake.S1_AGENT_MODE = "normal"


def calls(db, aid):
    return [r[0] for r in db.execute("SELECT node FROM coding_llm_call WHERE application_id=%s ORDER BY call_id", (aid,)).fetchall()]


# ---------------------------------------------------------------- CT-A03: 순서 위반 5가지
def test_CTA03_tools_reject_out_of_order_calls(ready):
    db, aid, sid, dec = ready
    t = S1Tools(db, aid, sid, dec)
    with pytest.raises(Rejected) as e:
        t.make_hyde()
    assert e.value.code == "REVIEW_FIRST"                                            # 리뷰 전에 HyDE 불가
    with pytest.raises(Rejected) as e:
        t.search_units()
    assert e.value.code == "HYDE_REQUIRED"                                           # HyDE 없이 검색 ✗ (N38)
    with pytest.raises(Rejected) as e:
        t.write_problem()
    assert e.value.code == "SEARCH_REQUIRED"                                         # 검색 없이 출제 ✗
    with pytest.raises(Rejected) as e:
        t.verify_problem()
    assert e.value.code == "WRITE_REQUIRED"                                          # 출제 없이 검증(=검증 없이 배정) ✗
    with pytest.raises(Rejected) as e:
        t.fix_problem()
    assert e.value.code == "NOTHING_TO_FIX"
    assert calls(db, aid) == []                                                      # 거절된 호출은 LLM 을 부르지 않는다


def test_CTA03_critic_twice_editor_twice_and_search_cap_rejected(ready, monkeypatch):
    db, aid, sid, dec = ready
    t = S1Tools(db, aid, sid, dec)
    t.review_code(1)
    t.review_code(2)
    with pytest.raises(Rejected) as e:
        t.review_code(1)
    assert e.value.code == "ALREADY_REVIEWED"
    t.make_hyde()
    t.search_units()
    t.search_units("추가 질의")
    with pytest.raises(Rejected) as e:
        t.search_units()
    assert e.value.code == "SEARCH_CAP"                                              # 검색 최대 2번
    with pytest.raises(Rejected) as e:
        t.run_critic()
    assert e.value.code == "CRITIC_NOT_NEEDED"                                       # 1·2번 모두 100점: critic 은 규칙이 필요하다고 할 때만(N91)
    t.critic_ran = True
    with pytest.raises(Rejected) as e:
        t.run_critic()
    assert e.value.code == "CRITIC_TWICE"                                            # critic 2회 ✗
    t.critic_ran = False
    t.fixes = 1
    t.ver = {"ok": False, "errors": ["X"]}
    with pytest.raises(Rejected) as e:
        t.fix_problem()
    assert e.value.code == "EDITOR_TWICE"                                            # 에디터 2회 ✗
    t.fixes = 0
    t.ver = None
    with pytest.raises(Rejected) as e:
        t.write_problem("heap")                                                     # 허용표 밖(또는 1·2번과 같은) 유형 ✗
    assert e.value.code == "TYPE_NOT_ALLOWED" and "고를 수 있는 유형" in e.value.msg


def test_CTA03_critic_is_mandatory_when_rule_requires_it(ready, monkeypatch):
    db, aid, sid, dec = ready
    t = S1Tools(db, aid, sid, dec)
    t.review_code(1)
    t.review_code(2)
    t.make_hyde()
    t.search_units()
    monkeypatch.setattr(t, "critic_state", lambda: (True, "겹치지 않음"))
    with pytest.raises(Rejected) as e:
        t.write_problem()
    assert e.value.code == "CRITIC_REQUIRED"                                         # 필요하다고 한 critic 을 건너뛴 출제 ✗


def test_CTA04_time_over_600_allows_only_fallback(ready):
    db, aid, sid, dec = ready
    t = S1Tools(db, aid, sid, dec, started=0.0)                                      # 아주 오래 전에 시작
    with pytest.raises(Rejected) as e:
        t.review_code(1)
    assert e.value.code == "TIMEOUT_600"
    r = PR.Prep.__new__(PR.Prep)
    r.conn, r.t = db, t
    res = r.run()
    assert res["fallback"] is True and res["problem_id"] == "q3-L5" and "timeout_600" in res["flags"] and any(f.startswith("fallback:") for f in res["flags"])


def test_CTA04_llm_cap_6_falls_back_without_stopping(ready, monkeypatch):
    db, aid, sid, dec = ready
    from app.s1 import tools as TL
    monkeypatch.setitem(TL.cfg(), "s1_llm_cap", 3)                                   # 리뷰 2 + HyDE 1 에서 닿는다
    res = PR.Prep(db, aid, sid, dec).run()
    assert res["fallback"] is True and res["problem_id"] == "q3-L5"
    assert res["llm_calls"] == 3 and len([c for c in calls(db, aid) if c != "agent"]) == 3        # 상한 초과 호출 0건
    assert any("LLM_CAP" in f or f.startswith("fallback:") for f in res["flags"])


# ---------------------------------------------------------------- CT-A01·A05: 두 경로
def test_CTA01_A05_agent_and_rule_paths_write_the_same_columns(ready, monkeypatch):
    db, aid, sid, dec = ready
    monkeypatch.setenv("AGENT_LEAD_S1", "0")
    rule = PR.Prep(db, aid, sid, dec).run()
    assert rule["trace"]["path"] == "rule" and rule["fallback"] is False and rule["problem_id"].startswith("g3-")
    assert rule["trace"]["llm_by_node"] == {"review": 2, "hyde": 1, "generate": 1}
    assert not [c for c in calls(db, aid) if c == "agent"]                           # 규칙판은 에이전트 호출 0건
    monkeypatch.setenv("AGENT_LEAD_S1", "1")
    agent = PR.Prep(db, aid, sid, dec).run()
    assert agent["trace"]["path"] == "agent" and agent["fallback"] is False
    assert set(rule) == set(agent) and set(rule["trace"]) <= set(agent["trace"]) | {"agent"}      # 같은 모양으로 기록한다


def test_CTA01_agent_failure_continues_with_rule_path_from_current_state(ready):
    db, aid, sid, dec = ready
    fake.S1_AGENT_MODE = "error"
    res = PR.Prep(db, aid, sid, dec).run()
    assert res["trace"]["path"] == "agent→rule" and "agent_failed:RuntimeError" in res["flags"]
    assert res["fallback"] is False and res["problem_id"].startswith("g3-")           # 규칙판이 이어받아 출제까지 마쳤다
    fake.S1_AGENT_MODE = "no_tool"
    res2 = PR.Prep(db, aid, sid, dec).run()
    assert res2["trace"]["path"] == "agent→rule" and res2["trace"]["agent"]["ended"] == "no_tool"


def test_CTA03_agent_rejection_is_returned_to_agent_and_logged(ready):
    db, aid, sid, dec = ready
    fake.S1_AGENT_MODE = "search_first"                                              # 첫 도구가 HyDE 없는 검색
    res = PR.Prep(db, aid, sid, dec).run()
    rej = [s for s in res["trace"]["steps"] if s["step"] == "rejected"]
    assert rej and rej[0]["code"] == "HYDE_REQUIRED"                                # 거절이 기록되고 에이전트는 이어서 올바른 순서로 간다
    assert res["fallback"] is False


def test_CTA02_agent_cannot_change_grade_or_score(ready):
    """등급·점수는 코드가 계산한다: 도구 입력 어디에도 등급·점수 칸이 없고, 결과의 등급은 입력 decision 그대로다."""
    from app.s1 import agent as AG
    for name, (_, props, _) in AG.TOOLS.items():
        assert not ({"grade", "score", "level", "q3_scaled"} & set(props))
    db, aid, sid, dec = ready
    res = PR.Prep(db, aid, sid, dec).run()
    assert res["trace"]["grade"]["grade"] == dec["grade"] == "L5"


def test_agent_loop_call_cap(ready):
    db, aid, sid, dec = ready
    fake.S1_AGENT_MODE = "loop"                                                      # 같은 도구만 반복한다
    res = PR.Prep(db, aid, sid, dec).run()
    assert res["trace"]["agent"]["turns"] == 14 and res["trace"]["agent"]["ended"] == "cap"      # 에이전트 호출 상한 14
    assert calls(db, aid).count("agent") == 14
    assert res["fallback"] is False                                                  # 상한에 닿아도 규칙판이 이어받아 끝낸다


def test_CT14b_trace_records_reason_for_the_problem(ready):
    db, aid, sid, dec = ready
    res = PR.Prep(db, aid, sid, dec).run()
    tr = res["trace"]
    assert tr["grade"]["avg"] == 100.0 and tr["type_choice"]["reason"].startswith("약점 없음")       # CT-14a: 약점 없음 → 허용표
    assert tr["type_choice"]["docs_used_for_type"] is False and tr["critic_ran"] is False and tr["related_doc_ids"]
    assert all(d["doc_id"] for d in tr["docs_in_prompt"]) and tr["llm_calls"] == 4

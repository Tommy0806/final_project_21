"""AI 문제 작성기(CT-09·09a, T-CT-27): 검증을 통과해야만 풀에 들어가고, 실패하면 이유를 되먹여 최대 2회 다시 쓴 뒤 버린다."""
import json

import psycopg
import pytest

from app.grading import author as AU
from app.llm import fake
from app.s1 import generate as GEN
from app.s1 import session as S
from conftest import DB


@pytest.fixture()
def pool(monkeypatch, tmp_path):
    monkeypatch.setattr(AU, "LOG", tmp_path / "author_log.jsonl")
    with psycopg.connect(DB, autocommit=True) as c:
        yield c
        c.execute("SELECT set_config('app.purging','on',false)")                          # 시험이 만든 풀 문제만 지운다
        ids = [r[0] for r in c.execute("SELECT problem_id FROM coding_problem WHERE problem_id LIKE 'ai-%'").fetchall()]
        if ids:
            c.execute("DELETE FROM coding_case WHERE problem_id = ANY(%s)", (ids,))
            c.execute("DELETE FROM coding_wrong_code WHERE problem_id = ANY(%s)", (ids,))
            c.execute("DELETE FROM coding_problem WHERE problem_id = ANY(%s)", (ids,))
        c.execute("SELECT set_config('app.purging','off',false)")


def test_CT09_author_makes_pool_problem_that_passes_same_verification(pool):
    r = AU.author_one(pool, 1, "shortest", "L3")
    assert r["ok"] and r["attempts"] == 1 and r["problem_id"].startswith("ai-s1-shortest-")
    p = pool.execute("SELECT slot, grade, type, origin, approved_by, status, meta ? 'generated_for' FROM coding_problem WHERE problem_id=%s", (r["problem_id"],)).fetchone()
    assert p == (1, "L3", "shortest", "ai_written", "system:auto", "approved", False)    # 풀에 들어간다(지원 건 전용이 아니다)
    assert pool.execute("SELECT count(*), count(*) FILTER (WHERE size_group=1) FROM coding_case WHERE problem_id=%s", (r["problem_id"],)).fetchone() == (100, 20)
    assert pool.execute("SELECT count(*) FROM coding_wrong_code WHERE problem_id=%s", (r["problem_id"],)).fetchone()[0] >= 2
    assert r["problem_id"] in {x[0] for x in pool.execute("SELECT problem_id FROM coding_problem WHERE slot=1 AND grade='L3' AND status='approved'").fetchall()}


def test_T_CT27_first_draft_fails_error_is_fed_back_and_rewrite_passes(pool, monkeypatch):
    real, n = fake.s1_problem, {"calls": 0}

    def flaky(bad=None):
        n["calls"] += 1
        return real("java_disagree" if n["calls"] == 1 else None)                      # 첫 초안만 두 번째 정답을 틀리게 돌려준다

    monkeypatch.setattr(fake, "s1_problem", flaky)
    seen = {}
    from app.llm import router
    orig = router.call

    def spy(*a, **k):
        if k.get("node") == "author_fix":
            seen["prompt"] = a[4]
        return orig(*a, **k)

    monkeypatch.setattr(router, "call", spy)
    r = AU.author_one(pool, 2, "dp", "L3")
    assert r["ok"] and r["attempts"] == 2 and r["errors"][0][0].startswith("REFS_DISAGREE")
    assert "REFS_DISAGREE" in seen["prompt"]                                          # 검증 실패 이유가 에디터에게 간다
    assert pool.execute("SELECT rewrite_count FROM coding_problem WHERE problem_id=%s", (r["problem_id"],)).fetchone()[0] == 1


def test_CT09_failed_problems_never_enter_the_pool_and_are_logged(pool, monkeypatch, tmp_path):
    before = pool.execute("SELECT count(*) FROM coding_problem").fetchone()[0]
    monkeypatch.setattr(GEN, "verify_problem", lambda d: GEN.VerifyResult(ok=False, errors=["WRONG_PASSES:0"], cases=[], stats={}))
    r = AU.author_one(pool, 1, "dp", "L3")
    assert r["ok"] is False and r["attempts"] == 3 and len(r["errors"]) == 3           # 최초 + 재작성 2회, 그 뒤 버린다
    assert pool.execute("SELECT count(*) FROM coding_problem").fetchone()[0] == before  # 풀 진입 0건
    AU.log({"slot": 1, "type": "dp", **r})
    rec = json.loads((tmp_path / "author_log.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert rec["ok"] is False and rec["errors"][0] == ["WRONG_PASSES:0"]                # 무엇이 왜 버려졌는지 남는다


def test_CT01_type_outside_allowed_table_is_refused(pool):
    r = AU.author_one(pool, 1, "string", "L3")                                        # string 은 L3 허용표에 없다
    assert r == {"ok": False, "errors": ["TYPE_NOT_ALLOWED"], "attempts": 0}


def test_CT09a_fill_plan_reaches_targets_within_per_type_limit(pool):
    plan = AU.plan_fill(pool)
    tgt = S.cfg()["pool_target"]
    by = {1: [], 2: [], 3: []}
    for slot, t, g in plan:
        by[slot].append((t, g))
    seed1 = pool.execute("SELECT count(*) FROM coding_problem WHERE slot=1 AND approved_by='seed'").fetchone()[0]
    seed2 = pool.execute("SELECT count(*) FROM coding_problem WHERE slot=2 AND approved_by='seed'").fetchone()[0]
    assert len(by[1]) + seed1 <= tgt["slot1"] and len(by[2]) + seed2 <= tgt["slot2"]
    assert len(by[3]) == 5 * (tgt["slot3_per_grade"] - 1)                              # 3번 대체: 등급마다 씨앗 1개 + 3개
    for slot in (1, 2):                                                               # 한 슬롯에서 같은 유형 3개 이하
        have = {r[0]: r[1] for r in pool.execute("SELECT type, count(*) FROM coding_problem WHERE slot=%s AND approved_by='seed' GROUP BY type", (slot,)).fetchall()}
        for t, _ in by[slot]:
            have[t] = have.get(t, 0) + 1
        assert max(have.values()) <= AU.MAX_TYPE_PER_SLOT
    assert all(t in S.allowed_types(pool, g) for slot in by for t, g in by[slot])      # 허용표 밖 0건
    t1, t2 = {t for t, _ in by[1]}, {t for t, _ in by[2]}
    assert not (t1 & t2)                                                              # 1번과 2번의 유형이 겹치지 않는 조합이 충분하다(ATTEMPT_SAME_TYPE)


def test_CT09b_duplicate_of_existing_problem_is_fed_back_then_passes(pool, monkeypatch):
    calls = {"n": 0}

    def judge(conn, draft, items):
        calls["n"] += 1
        return [items[0][0]] if calls["n"] == 1 else []                               # 첫 초안만 기존 문제와 같다고 판정한다

    monkeypatch.setattr(AU, "duplicate_of", judge)
    from app.llm import router
    seen, orig = {}, router.call

    def spy(*a, **k):
        if k.get("node") == "author_fix":
            seen["prompt"] = a[4]
        if k.get("node") == "author":
            seen["gen"] = a[4]
        return orig(*a, **k)

    monkeypatch.setattr(router, "call", spy)
    r = AU.author_one(pool, 1, "dp", "L3")
    assert r["ok"] and r["attempts"] == 2 and r["errors"][0][0].startswith("DUPLICATE_CONCEPT")
    assert "DUPLICATE_CONCEPT" in seen["prompt"]                                      # 같은 문제라는 이유가 에디터에게 간다
    assert "[이미 있는 문제" in seen["gen"] and "q3-" in seen["gen"] or "m1" in seen["gen"]          # 출제 프롬프트에 기존 문제 목록이 있다


def test_CT09b_always_duplicate_is_discarded_and_never_enters_pool(pool, monkeypatch):
    before = pool.execute("SELECT count(*) FROM coding_problem").fetchone()[0]
    monkeypatch.setattr(AU, "duplicate_of", lambda conn, draft, items: [items[0][0]])
    r = AU.author_one(pool, 1, "dp", "L3")
    assert r["ok"] is False and r["attempts"] == 3 and all(e[0].startswith("DUPLICATE_CONCEPT") for e in r["errors"])
    assert pool.execute("SELECT count(*) FROM coding_problem").fetchone()[0] == before


def test_CT09b_judge_ids_outside_the_list_are_ignored(pool, monkeypatch):
    from app.llm import router
    monkeypatch.setattr(router, "call", lambda *a, **k: {"duplicate_of": ["없는ID", AU.existing_list(pool)[0][0]], "reason": "x"})
    items = AU.existing_list(pool)
    assert AU.duplicate_of(pool, {"title": "t", "statement": "s"}, items) == [items[0][0]]


def test_CT09_next_id_counts_retired_and_uses_slot3_prefix(pool):
    a = AU.author_one(pool, 3, "greedy", "L2")
    assert a["ok"] and a["problem_id"] == "ai-q3-L2-greedy-01"
    pool.execute("UPDATE coding_problem SET status='retired' WHERE problem_id=%s", (a["problem_id"],))
    b = AU.author_one(pool, 3, "greedy", "L2")                                         # 폐기한 ID 와 겹치지 않는다
    assert b["ok"] and b["problem_id"] == "ai-q3-L2-greedy-02"

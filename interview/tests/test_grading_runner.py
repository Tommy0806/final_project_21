"""7-1단계 서버 채점기: 씨앗 문제의 정답 코드(Python·Java)가 케이스 100개를 모두 통과한다(T-CT-21·26)."""
import os
import time

import psycopg
import pytest

from app.grading import runner

URL = os.environ["DATABASE_URL"]


def problems():
    with psycopg.connect(URL, autocommit=True) as c:
        return c.execute("SELECT problem_id, mode, answer_python, answer_java, java_call, (time_limit_ms->>'python')::int FROM coding_problem WHERE approved_by='seed' ORDER BY problem_id").fetchall()


def cases(pid):
    with psycopg.connect(URL, autocommit=True) as c:
        rows = c.execute("SELECT case_no,size_group,input,expected FROM coding_case WHERE problem_id=%s AND version=1", (pid,)).fetchall()
    return [{"case_no": r[0], "size_group": r[1], "input": r[2], "expected": r[3]} for r in rows]


@pytest.mark.parametrize("lang", ["python", "java"])
def test_CT21_reference_answers_pass_all(lang):
    bad = []
    for pid, mode, py, jv, call, lim in problems():
        r = runner.grade(lang, mode, py if lang == "python" else jv, cases(pid), limit_ms=lim, java_call=call)
        if r["partial_score"] != 100.0:
            bad.append((pid, r["partial_score"], [v for v in r["case_verdicts"] if v["verdict"] != "pass"][:2], r["compile_error"]))
    assert not bad, bad


def test_CT26_infinite_loop_and_errors():
    cs = cases("m1")
    t0 = time.time()
    r = runner.grade("python", "stdin", "while True: pass\n", cs, limit_ms=300)
    assert r["partial_score"] == 0.0 and time.time() - t0 < 180
    assert r["cases_skipped"] > 0 and any(v["verdict"] == "timeout" for v in r["case_verdicts"])        # 조기 중단: 건너뜀과 시간 초과를 구분
    r2 = runner.grade("python", "stdin", "while True: pass\n", cs, limit_ms=300, early_stop=False)
    assert r2["cases_skipped"] == 0                                                                    # 끄면 전부 실행
    r3 = runner.grade("python", "stdin", "raise SystemExit(3)\n", cs[:5], limit_ms=1000)
    assert all(v["verdict"] == "error" for v in r3["case_verdicts"])
    r4 = runner.grade("java", "stdin", "class Main { broken", cs[:5], limit_ms=1000)
    assert r4["compile_error"] and r4["partial_score"] == 0.0


def test_CT_determinism_5x():
    cs = cases("m2")
    py = [p for p in problems() if p[0] == "m2"][0]
    out = {tuple(v["verdict"] for v in runner.grade("python", "func", py[2], cs, limit_ms=py[5])["case_verdicts"]) for _ in range(5)}
    assert len(out) == 1

"""서버 채점 실행기(7-1단계). 지원자 코드를 서버에서 그대로 실행한다.
**시험 판 경고: 격리 컨테이너를 쓰지 않는다(NFR-CT-01 은 판매용으로 미룸). 믿을 수 있는 사람만 응시한다.** 실행하는 부분은 이 파일 한 곳에 모아 두어 나중에 컨테이너로 바꿔 끼울 수 있다.
- Python·Java, 입출력형(stdin)과 함수형(func) 두 문제 형식. 케이스마다 제한 시간. 출력 비교: 줄 끝 공백·마지막 빈 줄을 뗀 뒤 같으면 맞다(함수형은 반환값 JSON).
- 그룹 안에서 시간 초과가 나면 그 그룹의 남은 케이스는 실행하지 않고 skipped 로 기록한다(N70, 설정으로 끄고 켠다). 다른 그룹은 계속 채점한다.
- 숫자(제한 시간·표본 수·재귀 한도)는 설정에서 읽는다(R8)."""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import signal
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from app.settings import settings

JAVA_J = r"""
import java.util.*;
class J {
    static Object parse(String s) { int[] p = {0}; return val(s, p); }
    static void ws(String s, int[] p) { while (p[0] < s.length() && Character.isWhitespace(s.charAt(p[0]))) p[0]++; }
    static Object val(String s, int[] p) {
        ws(s, p); char c = s.charAt(p[0]);
        if (c == '[') { p[0]++; List<Object> l = new ArrayList<>(); ws(s, p);
            if (s.charAt(p[0]) == ']') { p[0]++; return l; }
            while (true) { l.add(val(s, p)); ws(s, p); char d = s.charAt(p[0]++); if (d == ']') return l; }
        }
        int st = p[0]; while (p[0] < s.length() && "-+0123456789.eE".indexOf(s.charAt(p[0])) >= 0) p[0]++;
        return Long.parseLong(s.substring(st, p[0]));
    }
    @SuppressWarnings("unchecked") static int i(Object[] a, int k) { return (int) (long) (Long) a[k]; }
    @SuppressWarnings("unchecked") static int[] ia(Object[] a, int k) { List<Object> l = (List<Object>) a[k]; int[] r = new int[l.size()]; for (int x = 0; x < r.length; x++) r[x] = (int) (long) (Long) l.get(x); return r; }
    @SuppressWarnings("unchecked") static int[][] iaa(Object[] a, int k) { List<Object> l = (List<Object>) a[k]; int[][] r = new int[l.size()][]; for (int x = 0; x < r.length; x++) { List<Object> m = (List<Object>) l.get(x); r[x] = new int[m.size()]; for (int y = 0; y < r[x].length; y++) r[x][y] = (int) (long) (Long) m.get(y); } return r; }
}
"""

JAVA_MAIN = r"""
import java.io.*;
import java.util.*;
public class Main {
    public static void main(String[] x) throws Exception {
        String line = new String(System.in.readAllBytes());
        Object[] a = ((List<Object>) J.parse(line)).toArray();
        Solution s = new Solution();
        System.out.print(String.valueOf(%CALL%));
    }
}
"""

PY_FUNC = r"""
import json, sys
src = open(sys.argv[1], encoding="utf-8").read()
ns = {"__name__": "solution_module"}
exec(compile(src, "solution.py", "exec"), ns)
args = json.loads(sys.stdin.read())
print(json.dumps(ns["solution"](*args)))
"""


def cfg() -> dict:
    return settings()["coding"]


PYTHON = getattr(sys, "_base_executable", None) or sys.executable      # Windows venv 의 python.exe 는 실제 파이썬을 자식으로 띄우는 껍데기라 시간 초과 때 자식이 남는다


def _kill_tree(proc: subprocess.Popen) -> None:
    """시간 초과한 실행을 자식까지 모두 끝낸다."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass


def normalize(out: str) -> str:
    """줄 끝 공백과 마지막 빈 줄을 뗀다."""
    lines = [ln.rstrip() for ln in (out or "").replace("\r\n", "\n").split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def same(expected: str, got: str, mode: str) -> bool:
    if mode == "func":
        try:
            return json.loads(got.strip()) == json.loads(expected.strip())
        except ValueError:
            return normalize(got) == normalize(expected)
    return normalize(got) == normalize(expected)


class Prepared:
    """언어·형식별로 한 제출에 한 번 만드는 실행 준비(Java 는 컴파일). 케이스마다 run() 으로 돈다."""

    def __init__(self, language: str, mode: str, code: str, java_call: str | None = None):
        self.language, self.mode, self.code, self.java_call = language, mode, code, java_call
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="grade-"))
        self.compile_error: str | None = None
        try:
            if language == "python":
                (self.dir / "sol.py").write_text(code, encoding="utf-8")
                if mode == "func":
                    (self.dir / "harness.py").write_text(PY_FUNC, encoding="utf-8")
            else:
                src = self.dir / "src"
                src.mkdir()
                if mode == "func":
                    (src / "Solution.java").write_text(code, encoding="utf-8")
                    (src / "J.java").write_text(JAVA_J, encoding="utf-8")
                    (src / "Main.java").write_text(JAVA_MAIN.replace("%CALL%", java_call or "null"), encoding="utf-8")
                else:
                    (src / "Main.java").write_text(code, encoding="utf-8")
                (self.dir / "out").mkdir()
                r = subprocess.run(["javac", "-encoding", "UTF-8", "-d", str(self.dir / "out"), *[str(p) for p in src.glob("*.java")]], capture_output=True, text=True,
                                   timeout=cfg()["compile_timeout_seconds"])
                if r.returncode != 0:
                    self.compile_error = (r.stderr or r.stdout)[:500]
        except subprocess.TimeoutExpired:
            self.compile_error = "컴파일 시간 초과"

    def close(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)               # 입력 파일도 함께 지운다

    def _cmd(self) -> list[str]:
        rec = cfg()["recursion_limit"]
        if self.language == "python":
            if self.mode == "func":
                return [PYTHON, "-I", "-c", f"import sys; sys.setrecursionlimit({rec}); sys.argv=['h', {str(self.dir / 'sol.py')!r}]; exec(open({str(self.dir / 'harness.py')!r}).read())"]
            return [PYTHON, "-I", "-c", f"import sys, runpy; sys.setrecursionlimit({rec}); runpy.run_path({str(self.dir / 'sol.py')!r}, run_name='__main__')"]
        return ["java", f"-Xss{cfg()['java_stack_mb']}m", f"-Xmx{cfg()['java_heap_mb']}m", "-cp", str(self.dir / "out"), "Main"]

    def run(self, stdin: str, timeout_s: float) -> tuple[str, str, int]:
        """(판정, 출력, 걸린 ms). 판정: ok|timeout|error. 정답 비교는 호출한 쪽이 한다."""
        t0 = time.time()
        # 입력은 파일로 넘긴다: 입력을 읽지 않는 코드에 큰 입력을 파이프로 쓰면 쓰는 쪽이 시간 제한 없이 막힌다
        inp = self.dir / f"in-{threading.get_ident()}-{time.time_ns()}.txt"
        inp.write_text(stdin, encoding="utf-8", newline="")
        with open(inp, "rb") as fin:
            proc = subprocess.Popen(self._cmd(), stdin=fin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(self.dir), encoding="utf-8", errors="replace",
                                    start_new_session=(os.name != "nt"))
            try:
                out, err = proc.communicate(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                _kill_tree(proc)
                try:
                    proc.communicate(timeout=5)
                except Exception:  # noqa: BLE001
                    pass
                return "timeout", "", int((time.time() - t0) * 1000)
        ms = int((time.time() - t0) * 1000)
        if proc.returncode != 0:
            return "error", (err or "")[:300], ms
        return "ok", out, ms


def grade(language: str, mode: str, code: str, cases: list[dict], *, limit_ms: int, java_call: str | None = None, early_stop: bool | None = None, workers: int | None = None,
          on_case=None) -> dict:
    """cases: [{case_no, size_group, input, expected}]. 돌려주는 값: {case_verdicts, group_scores, partial_score, cases_run, cases_skipped, compile_error, elapsed_ms}.
    case_verdicts 에는 입력·기대 출력이 없다(지원자에게 가는 응답에 비공개 케이스가 없어야 한다, CT-34).
    on_case: 케이스 하나가 끝날 때마다 그 판정({case_no, group, verdict, ms})으로 불린다(화면의 진행 게이지, 11-23 계정주 화면 수정). 여러 스레드에서 불린다."""
    early = cfg()["early_stop_per_group"] if early_stop is None else early_stop
    t0 = time.time()
    prep = Prepared(language, mode, code, java_call)
    try:
        if prep.compile_error:
            return {"case_verdicts": [{"case_no": c["case_no"], "group": c["size_group"], "verdict": "compile_error", "ms": 0} for c in cases], "group_scores": _scores(cases, {}),
                    "partial_score": 0.0, "cases_run": 0, "cases_skipped": 0, "compile_error": prep.compile_error, "elapsed_ms": int((time.time() - t0) * 1000)}
        timeout_s = limit_ms / 1000.0
        if language == "java":
            timeout_s += cfg()["java_startup_allowance_seconds"]                      # JVM 시작 시간은 풀이 시간이 아니다
        by_group: dict[int, list[dict]] = {}
        for c in cases:
            by_group.setdefault(c["size_group"], []).append(c)

        def run_group(items: list[dict]) -> list[dict]:
            out, stopped = [], False
            for c in sorted(items, key=lambda x: x["case_no"]):
                if stopped:
                    out.append({"case_no": c["case_no"], "group": c["size_group"], "verdict": "skipped", "ms": 0})           # 실행하지 않음: 시간 초과와 구분한다
                    if on_case:
                        on_case(out[-1])
                    continue
                v, o, ms = prep.run(c["input"], timeout_s)
                if v == "ok":
                    v = "pass" if same(c["expected"], o, mode) else "wrong"
                out.append({"case_no": c["case_no"], "group": c["size_group"], "verdict": v, "ms": ms})
                if on_case:
                    on_case(out[-1])
                if v == "timeout" and early:
                    stopped = True
            return out

        with ThreadPoolExecutor(max_workers=workers or cfg()["grading_workers"]) as ex:
            parts = list(ex.map(run_group, [by_group[g] for g in sorted(by_group)]))
        verdicts = [v for part in parts for v in part]
        gs = _scores(cases, {v["case_no"]: v["verdict"] for v in verdicts})
        return {"case_verdicts": verdicts, "group_scores": gs, "partial_score": round(sum(g["score"] for g in gs), 2), "cases_run": sum(1 for v in verdicts if v["verdict"] != "skipped"),
                "cases_skipped": sum(1 for v in verdicts if v["verdict"] == "skipped"), "compile_error": None, "elapsed_ms": int((time.time() - t0) * 1000)}
    finally:
        prep.close()


def _scores(cases: list[dict], verdict_of: dict) -> list[dict]:
    """부분 점수 = 그룹 5개 × (그룹 통과 비율 × 20점)(4.2절)."""
    n_groups = cfg()["groups"]
    per_group = 100.0 / n_groups
    by: dict[int, list[int]] = {}
    for c in cases:
        by.setdefault(c["size_group"], []).append(c["case_no"])
    out = []
    for g in sorted(by):
        total = len(by[g])
        passed = sum(1 for n in by[g] if verdict_of.get(n) == "pass")
        out.append({"group": g, "passed": passed, "total": total, "score": round(passed / total * per_group, 2) if total else 0.0})
    return out

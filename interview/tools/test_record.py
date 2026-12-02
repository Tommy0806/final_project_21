"""시험을 돌리고 기록을 남긴다(계정주 11-20: 단위 시험 기록도 남긴다).
    python tools/test_record.py <이름> [pytest 인자...]
예) python tools/test_record.py full
    python tools/test_record.py tracing tests/test_tracing.py
- 출력은 data/test_runs/<시각>_<이름>.out, JUnit 결과는 같은 이름의 .xml 에 남는다.
- data/test_records.md 의 '자동 기록' 표에 한 줄을 더한다(고치지 않고 쌓기만 한다).
- 환경변수(REAL_LLM, TRACE_TESTS 등)는 부른 쪽 것을 그대로 쓴다. 이 도구가 켜거나 끄지 않는다."""
import datetime as dt
import os
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
RUNS = ROOT / "data" / "test_runs"
BOOK = ROOT / "data" / "test_records.md"


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    name, args = argv[0], argv[1:]
    RUNS.mkdir(parents=True, exist_ok=True)
    start = dt.datetime.now()
    stem = RUNS / f"{start:%Y%m%d_%H%M%S}_{re.sub(r'[^A-Za-z0-9_-]', '_', name)}"
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short", f"--junitxml={stem}.xml", *args]
    with open(f"{stem}.out", "w", encoding="utf-8") as out:
        code = subprocess.call(cmd, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT, env=env)
    end = dt.datetime.now()
    text = pathlib.Path(f"{stem}.out").read_text(encoding="utf-8", errors="replace")
    last = next((l.strip("= ").strip() for l in reversed(text.splitlines()) if re.search(r"\b(passed|failed|skipped|error|no tests ran)\b", l)), f"종료 코드 {code}")
    flags = " ".join(f"{k}=1" for k in ("REAL_LLM", "TRACE_TESTS", "REMEASURE", "PAPER_DRY") if os.environ.get(k) == "1")
    shown = " ".join(x for x in (flags, "pytest", *args) if x)
    row = f"| {start:%m-%d %H:%M} | {end:%H:%M} | {name} | `{shown}` | {last} | {stem.relative_to(ROOT).as_posix()}.out |\n"
    with open(BOOK, "a", encoding="utf-8") as f:
        f.write(row)
    print(row, end="")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

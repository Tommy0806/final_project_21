"""화면 점검(데모 서버): 모든 화면을 헤드리스 브라우저(Edge/Chrome)로 열어 자바스크립트 오류가 나는지 본다.
pytest 는 서버 API 만 보고 화면 스크립트를 실행하지 않는다. 시작 전 상태처럼 데이터 모양이 다를 때 화면이 오류로 멈추는 결함은 브라우저에서만 드러난다.
사용: python tools/page_smoke.py [--base http://127.0.0.1:8000] [--aid 1] [--admin kim.hr:admin-1234]
- 시험 모드 서버가 필요하다(/api/test/login, /api/auth/test-start). 데모 DB 에 시험 계정이 하나 생긴다.
- 로그인은 같은 출처의 임시 페이지(static/_smoke.html)로 한다. 끝나면 지운다."""
import argparse
import os
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
TMP = ROOT / "app" / "web" / "static" / "_smoke.html"
BROWSERS = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Google\Chrome\Application\chrome.exe", "/usr/bin/google-chrome", "/usr/bin/chromium"]
HELPER = """<!doctype html><meta charset="utf-8"><script>
(async () => { const q = new URLSearchParams(location.search), H = { "Content-Type": "application/json" };
  const m = q.get("mode");
  if (m === "acct") await fetch("/api/auth/test-start", { method: "POST", credentials: "same-origin", headers: H, body: JSON.stringify({ kind: "new" }) });
  if (m === "app") await fetch("/api/test/login", { method: "POST", credentials: "same-origin", headers: H, body: JSON.stringify({ application_id: Number(q.get("aid")) }) });
  if (m === "admin") await fetch("/api/admin/login", { method: "POST", credentials: "same-origin", headers: H, body: JSON.stringify({ login_id: q.get("u"), password: q.get("p") }) });
  location.href = q.get("to"); })();
</script>"""
ERR = re.compile(r"Uncaught|TypeError|ReferenceError|SyntaxError", re.I)


def browser() -> str:
    for b in BROWSERS:
        if os.path.exists(b):
            return b
    sys.exit("Edge 또는 Chrome 을 찾지 못했습니다")


def visit(exe: str, base: str, mode: str, to: str, extra: str = "") -> tuple[list[str], int]:
    url = f"{base}/static/_smoke.html?mode={mode}&to={to}{extra}"
    try:
        r = subprocess.run([exe, "--headless=new", "--disable-gpu", "--enable-logging=stderr", "--v=0", "--virtual-time-budget=8000",
                            "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--dump-dom", url],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    except subprocess.TimeoutExpired as e:                               # 실시간 연결을 계속 여는 화면(화상 면접)은 브라우저가 끝나지 않는다
        out = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        return [l.strip()[:220] for l in out.splitlines() if "CONSOLE" in l and ERR.search(l)], -1
    errs = [l.strip()[:220] for l in r.stderr.splitlines() if "CONSOLE" in l and ERR.search(l)]
    return errs, len(r.stdout)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--aid", default="1")
    ap.add_argument("--admin", default="kim.hr:admin-1234")
    a = ap.parse_args()
    u, p = a.admin.split(":", 1)
    exe = browser()
    pages = [("none", "/"), ("none", "/login"), ("none", "/signup"), ("acct", "/me"), ("acct", "/me/applications"),
             ("app", "/me/applications"), ("app", f"/interview/{a.aid}/guide"), ("app", f"/interview/{a.aid}/coding"), ("app", f"/interview/{a.aid}/precheck"),
             ("app", f"/interview/{a.aid}/ready"), ("app", f"/interview/{a.aid}/live"), ("app", f"/interview/{a.aid}/done"),
             ("admin", "/admin/applicants"), ("admin", "/admin/docs"), ("admin", "/admin/staffing"), ("admin", "/admin/job-postings"), ("admin", "/admin/documents"),
             ("admin", "/admin/final"), ("admin", f"/admin/results/{a.aid}/coding"), ("admin", f"/admin/results/{a.aid}/interview"), ("admin", f"/admin/results/{a.aid}/summary")]
    TMP.write_text(HELPER, encoding="utf-8")
    bad = 0
    try:
        for mode, to in pages:
            errs, n = visit(exe, a.base, mode, to, f"&aid={a.aid}&u={u}&p={p}")
            if n == -1 and not errs:                                     # 시간 안에 끝나지 않았지만 그때까지 오류는 없었다
                print(f"--- [{mode:5}] {to}  끝나지 않음(연결이 계속 열려 있음) · 그때까지 오류 0건")
                continue
            ok = not errs and n > 500
            bad += 0 if ok else 1
            print(f"{'OK ' if ok else 'ERR'} [{mode:5}] {to}  (DOM {n}자)" + ("".join("\n      " + e for e in errs) if errs else ""))
    finally:
        TMP.unlink(missing_ok=True)
    print(f"\n점검 {len(pages)}화면 · 오류 {bad}화면")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()

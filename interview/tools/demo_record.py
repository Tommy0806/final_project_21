"""정돌테크 채용 자동화 시연 영상 녹화 도구(Playwright).

관리자와 지원자 화면을 오가며 D(문서 → 공고) → 지원 → S0 → S1 → S2 → S3 를 실제 화면 클릭으로 진행하고,
단계마다 webm 한 개와 timeline.json(긴 대기 구간)을 남긴다. 자세한 사용법은 tools/demo_record_README.md.

    ../.venv/Scripts/python tools/demo_record.py --dry-check            # LLM 호출 없는 점검(화면·선택자·가짜 카메라, /dev 10초 영상)
    ../.venv/Scripts/python tools/demo_record.py                         # 1~7단계 전부(실제 LLM 호출, 오래 걸림)
    ../.venv/Scripts/python tools/demo_record.py --from-stage 5 --state data/demo_video/<폴더>/state.json   # 5단계부터 이어서

규칙: 사람 결정(공고 게시·1차 합격·최종 선발)은 이 도구가 관리자로서 화면에서 누른다(R1). 날짜는 공고 상세의 시험 모드
"다음 날짜로 넘기기" 버튼으로만 넘긴다. DB 에는 쓰지 않는다(읽기 전용 조회만: 보고서 생성 대기, LLM 호출 수 집계).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import sys
import time
import traceback

ROOT = pathlib.Path(__file__).resolve().parents[1]                     # interview/
FINAL = ROOT.parent                                                    # finalproject/
DEFAULT_PDF = FINAL / "2611.26503v1.pdf"
DEFAULT_FIXTURE = "N24"
FACE_PNG = ROOT / "data" / "face_a.png"
OUT_ROOT = ROOT / "data" / "demo_video"
DEMO_DB = "postgresql://postgres:1234@localhost:5434/interview"

STAGES = {1: "01_D_upload_confirm", 2: "02_D_staffing_publish", 3: "03_apply", 4: "04_S0_screening_admin_select",
          5: "05_S1_coding", 6: "06_S2_interview", 7: "07_S3_report_final"}

# 기다리는 시간(초). 실제 LLM 기준으로 넉넉하게 잡는다(사내 qwen3:8b 꼬리 질문 1~4분, 3번 준비 최대 10분).
TO = {"doc_stage": 3600, "publish": 900, "advance": 1800, "s0": 1800, "demo_fill": 600, "grade": 900, "prep3": 1200,
      "after_coding": 1200, "device": 300, "iv_ready": 1800, "iv_next": 900, "sample": 600, "iv_done": 1800, "report": 2400, "final_open": 900}
WAIT_MARK = 8.0                                                        # 이보다 긴 대기는 timeline 에 trim=true 로 적는다

LANG_LABEL = {"python": "Python", "java": "Java"}


class StageError(RuntimeError):
    pass


# ---------------------------------------------------------------------------------------------- 시간표(timeline.json)
class Timeline:
    def __init__(self, stage: str):
        self.stage, self.t0, self.events, self.waits = stage, time.time(), [], []
        self.started = dt.datetime.now().isoformat(timespec="seconds")

    def now(self) -> float:
        return round(time.time() - self.t0, 1)

    def mark(self, label: str) -> None:
        self.events.append({"t": self.now(), "label": label})
        print(f"  [{self.now():7.1f}s] {label}", flush=True)

    def wait(self, reason: str):
        tl = self

        class _W:
            def __enter__(self):
                self.s = tl.now()
                print(f"  [{self.s:7.1f}s] 대기 시작: {reason}", flush=True)
                return self

            def __exit__(self, et, ev, tb):
                e = tl.now()
                tl.waits.append({"start": self.s, "end": e, "seconds": round(e - self.s, 1), "reason": reason,
                                 "trim": (e - self.s) >= WAIT_MARK, "ok": et is None})
                print(f"  [{e:7.1f}s] 대기 끝({e - self.s:.0f}초): {reason}", flush=True)
                return False
        return _W()

    def dump(self, path: pathlib.Path, video: str | None, error: str | None) -> None:
        path.write_text(json.dumps({"stage": self.stage, "video": video, "started_at": self.started, "duration_s": self.now(),
                                    "events": self.events, "waits": self.waits, "error": error,
                                    "note": "start/end 는 영상 시작(페이지 열림)부터의 초. trim=true 인 구간이 잘라 낼 후보다"},
                                   ensure_ascii=False, indent=2), encoding="utf-8")


def poll(fn, timeout: float, every: float = 2.0, what: str = ""):
    t0, last = time.time(), None
    while time.time() - t0 < timeout:
        try:
            last = fn()
        except Exception as e:  # noqa: BLE001  일시적인 연결 끊김(ECONNRESET 등)은 다음 번에 다시 본다
            last = f"(일시 오류: {type(e).__name__})"
            time.sleep(every)
            continue
        if last:
            return last
        time.sleep(every)
    raise StageError(f"시간 초과({timeout:.0f}초): {what} · 마지막 값: {str(last)[:300]}")


# ---------------------------------------------------------------------------------------------- 화면 도우미
CAPTION_JS = """() => {
  const draw = () => { const t = sessionStorage.getItem('__demo_cap'); if (!t) return; let d = document.getElementById('__demo_cap');
    if (!d) { d = document.createElement('div'); d.id = '__demo_cap'; d.style.cssText = 'position:fixed;left:16px;bottom:16px;z-index:2147483647;color:#fff;font:600 15px/1.45 "Malgun Gothic",sans-serif;padding:8px 14px;border-radius:10px;pointer-events:none;max-width:72vw;box-shadow:0 4px 14px #0005'; document.documentElement.appendChild(d); }
    const role = sessionStorage.getItem('__demo_role') || ''; d.style.background = role === '지원자' ? 'rgba(21,128,61,.92)' : role === '관리자' ? 'rgba(30,64,175,.92)' : 'rgba(17,24,39,.9)';
    d.textContent = (role ? '[' + role + '] ' : '') + t; };
  window.__demoCap = draw; if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', draw); else draw();
}"""
BRAND_SHIM = """() => { try { const u = navigator.userAgentData; if (u && !u.brands.some((b) => b.brand === 'Google Chrome')) {
  const brands = u.brands.concat([{ brand: 'Google Chrome', version: (u.brands[0] || {}).version || '0' }]);
  Object.defineProperty(Object.getPrototypeOf(u), 'brands', { get: () => brands, configurable: true }); } } catch (e) {} }"""


class UI:
    """한 단계(페이지 하나 = 영상 하나)에서 쓰는 화면 동작."""

    def __init__(self, page, base: str, tl: Timeline, slow: float):
        self.p, self.base, self.tl, self.slow = page, base.rstrip("/"), tl, slow
        page.on("dialog", lambda d: d.accept())                       # confirm()·prompt() 는 모두 확인(사유 입력은 빈 값)

    def url(self, path: str) -> str:
        return self.base + path

    def pause(self, s: float = 1.2) -> None:
        self.p.wait_for_timeout(int(s * 1000 * self.slow))

    def caption(self, role: str, text: str) -> None:
        self.tl.mark(f"{role}: {text}")
        try:
            self.p.evaluate("([r, t]) => { sessionStorage.setItem('__demo_role', r); sessionStorage.setItem('__demo_cap', t); window.__demoCap && window.__demoCap(); }", [role, text])
        except Exception:  # noqa: BLE001  페이지가 바뀌는 중이면 다음 화면에서 그린다
            pass

    def goto(self, path: str, role: str | None = None, text: str | None = None) -> None:
        self.p.goto(self.url(path), wait_until="domcontentloaded")
        try:
            self.p.wait_for_load_state("networkidle", timeout=8000)
        except Exception:  # noqa: BLE001  SSE·주기 조회가 있는 화면은 networkidle 이 오지 않는다
            pass
        if role:
            self.caption(role, text or path)
        self.pause(1.0)

    def click(self, target, pause: float = 0.7) -> None:
        loc = self.p.locator(target) if isinstance(target, str) else target
        loc.first.scroll_into_view_if_needed(timeout=30000)
        try:
            loc.first.evaluate("(e) => { const o = e.style.outline; e.style.outline = '3px solid #f97316'; e.style.outlineOffset = '2px'; setTimeout(() => { e.style.outline = o; }, 900); }")
        except Exception:  # noqa: BLE001
            pass
        self.pause(pause)
        loc.first.click(timeout=30000)

    def js(self, expr: str, arg=None):
        return self.p.evaluate(expr, arg) if arg is not None else self.p.evaluate(expr)

    def api(self, path: str, method: str = "GET", body=None) -> tuple[int, dict]:
        """같은 브라우저 문맥(관리자·지원자 쿠키)으로 읽기 전용 상태 API 를 부른다."""
        rq = self.p.context.request
        r = rq.get(self.url(path)) if method == "GET" else rq.post(self.url(path), data=json.dumps(body or {}), headers={"Content-Type": "application/json"})
        try:
            return r.status, r.json()
        except Exception:  # noqa: BLE001
            return r.status, {}

    def wait_js(self, expr: str, timeout: float, reason: str | None, every: float = 1.0):
        def probe():
            try:
                return self.p.evaluate(expr)
            except Exception:  # noqa: BLE001  화면이 바뀌는 중
                return None
        if reason:
            with self.tl.wait(reason):
                return poll(probe, timeout, every, reason)
        return poll(probe, timeout, every, expr[:80])

    def scroll_tour(self, steps: int = 3, dy: int = 500) -> None:
        for _ in range(steps):
            self.p.mouse.wheel(0, dy)
            self.pause(0.8)
        self.p.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
        self.pause(0.6)


# ---------------------------------------------------------------------------------------------- 로그인
def ensure_admin(ui: UI, login_id: str, password: str) -> None:
    st, _ = ui.api("/api/admin/me")
    if st == 200:
        return
    ui.goto("/admin/login", "관리자", "관리자 로그인")
    ui.p.fill("#lid", login_id)
    ui.p.fill("#pw", password)
    ui.click("#f button[type=submit], #f .btn.pri, #f button")
    poll(lambda: ui.api("/api/admin/me")[0] == 200, 30, 1, "관리자 로그인")


def ensure_applicant(ui: UI, state: dict) -> None:
    st, me = ui.api("/api/me")
    if st == 200:
        return
    aid = state.get("application_id")
    if not aid:
        raise StageError("지원자 로그인이 풀렸고 지원 번호도 없습니다(3단계부터 다시 하세요)")
    st, _ = ui.api("/api/test/login", "POST", {"application_id": aid})          # 시험 모드 지원 건 로그인(쿠키가 사라졌을 때만)
    if st != 200:
        raise StageError(f"지원자 다시 로그인 실패({st})")


# ---------------------------------------------------------------------------------------------- 공통: 날짜 넘기기(시험 모드 버튼)
def advance(ui: UI, code: str, want_step: str, reason: str) -> dict:
    """공고 상세의 '다음 날짜로 넘기기'를 want_step 에 닿을 때까지 누른다. 앞 작업이 끝나지 않아 거절되면 기다렸다 다시 누른다."""
    last = None
    for _ in range(12):
        st, d = ui.api(f"/api/admin/job-postings/{code}")
        if st != 200:
            raise StageError(f"공고 상세를 읽지 못함({st})")
        nxt = d.get("advance")
        if not nxt:
            raise StageError(f"넘길 날짜가 없습니다(원하는 단계 {want_step})")
        ui.goto(f"/admin/job-postings/{code}", "관리자", f"시험 모드 '다음 날짜로 넘기기' → {nxt['label']}")
        ui.p.locator("#adv").scroll_into_view_if_needed()
        ui.wait_js("!document.getElementById('advbtn').disabled && !document.getElementById('adv').classList.contains('hidden')", 60, None)
        ui.pause(1.0)
        ui.js("() => { document.getElementById('advout').textContent = ''; document.getElementById('advout').className = ''; }")
        ui.click("#advbtn")
        why = reason if nxt["step"] == want_step else f"날짜 작업({nxt['label']})"
        out = ui.wait_js("""() => { const o = document.getElementById('advout'); const t = o.textContent || '';
            if (o.className === 'err') return {err: t}; if (t.includes('넘겼습니다')) return {ok: t}; return null; }""", TO["advance"], why)
        if out.get("err"):
            last = out["err"]
            if any(w in last for w in ("끝난 뒤에", "만들어진 뒤에", "진행 중")):
                with ui.tl.wait(f"앞 단계 작업이 끝나기를 기다림: {last}"):
                    time.sleep(15)
                continue
            raise StageError(f"날짜 넘기기 거절: {last}")
        ui.p.locator("#advout").scroll_into_view_if_needed()
        ui.pause(2.5)
        if nxt["step"] == want_step:
            return nxt
    raise StageError(f"{want_step} 에 닿지 못했습니다: {last}")


# ---------------------------------------------------------------------------------------------- 1단계: 문서 올리기 · 확인
def doc_run(ui: UI, rid: int) -> dict | None:
    st, d = ui.api("/api/admin/doc-runs")
    return next((x for x in d.get("items", []) if x["run_id"] == rid), None) if st == 200 else None


def confirm_doc(ui: UI, rid: int) -> None:
    ui.caption("관리자", "문서 확인: 등급·섹션 공개 구분·금지어를 보고 '확인'")
    ui.click(f"#tb a[onclick*='show({rid})']")
    ui.p.wait_for_selector("#detail:not(.hidden) #ok", timeout=60000)
    ui.p.locator("#detail").scroll_into_view_if_needed()
    ui.pause(1.5)
    ui.scroll_tour(2, 400)
    ui.p.locator("#detail #ok").scroll_into_view_if_needed()
    ui.click("#detail #ok")
    ui.pause(1.5)


def stage1(ui: UI, state: dict, args) -> None:
    pdf = pathlib.Path(args.pdf)
    if not pdf.exists():
        raise StageError(f"PDF 가 없습니다: {pdf}")
    ensure_admin(ui, args.admin, args.password)
    if state.get("run_id"):                                   # 이어서 하기: 이미 올린 문서 작업을 이어 본다(다시 올리지 않는다)
        rid = state["run_id"]
        ui.goto("/admin/docs", "관리자", f"D · 문서 편입 #{rid} 이어서 보기")
    else:
        ui.goto("/admin/docs", "관리자", "D · 프로젝트 문서 올리기")
        ui.p.set_input_files("#file", str(pdf))
        ui.pause(1.0)
        with ui.p.expect_response(lambda r: r.url.endswith("/api/admin/doc-runs") and r.request.method == "POST", timeout=120000) as resp:
            ui.click("#go")
        j = resp.value.json()
        rid = j.get("run_id")
        if not rid:
            raise StageError(f"올리기 실패: {j}")
        state["run_id"] = rid
        save_state(state)
    ui.caption("관리자", f"문서 편입 #{rid}: AI 가 읽고 분류하는 중(외부 LLM)")
    with ui.tl.wait("문서 편입: 읽기·분류·문서 생성(외부 LLM)"):
        it = poll(lambda: (lambda x: x if x and x["stage"] in ("확인 대기", "승인 대기", "인력 요청 대기", "공고", "실패", "거부", "보류") else None)(doc_run(ui, rid)),
                  TO["doc_stage"], 5, "확인 대기")
    ui.p.reload()
    ui.pause(1.5)
    for _ in range(6):
        it = doc_run(ui, rid)
        if it["stage"] in ("실패", "거부", "보류"):
            raise StageError(f"문서 작업이 {it['stage']}: {it.get('hold_reason') or it.get('reject_reason')}")
        if it["stage"] == "확인 대기":
            confirm_doc(ui, rid)
        elif it["stage"] == "승인 대기":
            ui.caption("관리자", "후보 승인(코퍼스에 반영)")
            ui.click(f"#tb a[onclick*='show({rid})']")
            ui.click("#detail #ap")
        elif it["stage"] in ("인력 요청 대기", "공고"):
            break
        with ui.tl.wait("코퍼스 반영 · 인력 요청 만들기(외부 LLM)"):
            poll(lambda: (lambda x: x if x and x["stage"] not in ("코퍼스 반영", "읽는 중", "분류", "문서 생성") and x["stage"] != it["stage"] else None)(doc_run(ui, rid)),
                 TO["doc_stage"], 5, "인력 요청 대기")
        ui.p.reload()
        ui.pause(1.5)
    it = doc_run(ui, rid)
    if it["stage"] != "인력 요청 대기":
        raise StageError(f"인력 요청 대기에 닿지 못함: {it['stage']}")
    ui.caption("관리자", "문서 편입 완료 → 인력 요청 대기")
    ui.pause(3)


# ---------------------------------------------------------------------------------------------- 2단계: 인력 요청 검토 · 공고 게시
def _run_postings(ui: UI, rid: int) -> list[str]:
    """이 문서 작업에서 나온 게시 대기 공고 코드(읽기 전용 API). 확정 응답을 못 읽었거나 이어서 할 때 쓴다."""
    st, d = ui.api("/api/admin/job-postings")
    if st != 200:
        return []
    return [x["code"] for x in d.get("items", []) if x.get("run_id") == rid and x.get("raw_status") == "pending_publish"]


def stage2(ui: UI, state: dict, args) -> None:
    rid = state["run_id"]
    ensure_admin(ui, args.admin, args.password)
    if not state.get("posting_code"):
        done = _run_postings(ui, rid)
        if len(done) == 1:                                            # 이어서 하기: 인력 요청은 이미 확정됐다
            state["posting_code"] = done[0]
            save_state(state)
    if state.get("posting_code"):
        code = state["posting_code"]
        ui.goto("/admin/job-postings", "관리자", f"인력 요청 확정으로 만들어진 공고 {code}")
        _publish_part(ui, state, code)
        return
    ui.goto("/admin/docs", "관리자", "인력 요청 검토로 이동")
    ui.click(f"a[href='/admin/staffing/{rid}']")
    ui.p.wait_for_url(f"**/admin/staffing/{rid}")
    ui.wait_js("window.F && window.F.requests ? true : (typeof F !== 'undefined' && F && F.requests ? true : null)", 60, None)
    ui.caption("관리자", "인력 요청 검토: AI 가 제안한 직무·인원 확인")
    ui.pause(1.5)
    ui.scroll_tour(3, 450)
    depts = ui.js("() => F.requests.map((r) => r.dept)")
    print("  제안된 직무:", depts)
    if "AI" not in depts:
        raise StageError(f"AI 직무가 제안되지 않았습니다(제안: {depts}). 화면에서 직무를 바꿀 수 없어 멈춥니다")
    while True:                                                                   # AI 하나만 남긴다
        i = ui.js("() => F.requests.findIndex((r) => r.dept !== 'AI')")
        if i < 0:
            break
        ui.caption("관리자", f"AI 공고 하나만 남기기: {ui.js('(i) => F.requests[i].dept', i)} 직무 삭제")
        ui.click(f"[data-del='{i}']")
        ui.pause(0.8)
    req = ui.js("() => F.requests[0].requirements")
    must = {lv for q in req if q.get("kind") == "필수" for lv in (q.get("levels") or [])}
    plan = {"신입": 1, "주니어": 1, "시니어": 0} if {"신입", "주니어"} <= must else ({"신입": 2, "주니어": 0, "시니어": 0} if "신입" in must else ({"신입": 0, "주니어": 2, "시니어": 0} if "주니어" in must else None))
    if plan is None:
        raise StageError(f"신입·주니어 필수 요건이 없어 인원을 정할 수 없습니다: {req}")
    state["headcount"] = plan
    ui.caption("관리자", "AI 직무 · 인원 " + " · ".join(f"{k} {v}명" for k, v in plan.items() if v) + " (총 2명)")
    for lv, n in plan.items():
        loc = ui.p.locator(f"input[data-i='0'][data-hc='{lv}']")
        loc.scroll_into_view_if_needed()
        loc.fill(str(n))
        loc.dispatch_event("change")
        ui.pause(0.6)
    if sum(1 for v in plan.values() if v) > 1:
        ui.p.select_option("select[data-split='0']", "bundle")
        ui.pause(0.8)
    lang_opt = ui.js("""() => { const s = document.querySelector("select[data-req='0']"); const o = [...s.options].find((x) => x.value.toLowerCase() === 'python'); return o ? o.value : null; }""")
    if not lang_opt:
        raise StageError("필수 언어 선택지에 Python 이 없습니다")
    ui.caption("관리자", "필수 언어 Python · 코딩 언어 확인")
    ui.p.select_option("select[data-req='0']", lang_opt)
    ui.pause(0.8)
    for cb in ui.p.locator(".clang").all():
        if cb.get_attribute("value") == "python" and not cb.is_checked():
            cb.check()
    ui.p.locator("#ok").scroll_into_view_if_needed()
    ui.pause(1.5)
    got: dict = {}

    def _grab(r):                                                     # 화면이 공고 목록으로 넘어가기 전에 본문을 읽어 둔다
        if f"/api/admin/staffing/{rid}/confirm" in r.url:
            try:
                got["status"], got["json"] = r.status, r.json()
            except Exception:  # noqa: BLE001
                got["status"] = r.status
    ui.p.on("response", _grab)
    with ui.p.expect_response(lambda r: f"/api/admin/staffing/{rid}/confirm" in r.url, timeout=TO["publish"] * 1000):
        ui.click("#ok")
    ui.p.remove_listener("response", _grab)
    if got.get("status") not in (None, 201):
        raise StageError(f"인력 요청 확정 실패: {got}")
    codes = (got.get("json") or {}).get("postings") or _run_postings(ui, rid)
    if len(codes) != 1:
        raise StageError(f"공고가 {len(codes)}개 만들어졌습니다: {codes}")
    code = codes[0]
    state["posting_code"] = code
    save_state(state)
    ui.p.wait_for_url("**/admin/job-postings", timeout=60000)
    _publish_part(ui, state, code)


def _publish_part(ui: UI, state: dict, code: str) -> None:
    ui.caption("관리자", f"공고 초안 {code} 이 만들어졌습니다")
    ui.pause(2)
    ui.click(f"tr[onclick*='{code}']")
    ui.p.wait_for_url(f"**/admin/job-postings/{code}")
    ui.wait_js("document.getElementById('body').value.length > 0 ? true : null", 120, "공고 초안 불러오기")
    ui.caption("관리자", "AI 가 쓴 공고 초안 확인 → 게시(사람 결정)")
    ui.scroll_tour(3, 450)
    for attempt in range(2):
        ui.p.locator("#pub").scroll_into_view_if_needed()
        with ui.p.expect_response(lambda r: f"/job-postings/{code}/publish" in r.url, timeout=TO["publish"] * 1000) as resp:
            ui.click("#pub", 1.2)
        if resp.value.status == 200:
            break
        msg = (resp.value.json().get("detail") or {})
        state.setdefault("retries", []).append({"stage": "publish", "attempt": attempt, "detail": msg})
        if attempt == 0:
            ui.caption("관리자", "게시 검사에 걸림 → 다시 생성")
            with ui.tl.wait("공고 다시 생성(외부 LLM)"):
                with ui.p.expect_response(lambda r: f"/job-postings/{code}/regenerate" in r.url, timeout=TO["publish"] * 1000):
                    ui.click("#regen")
            ui.pause(2)
        else:
            raise StageError(f"게시 거절: {msg}")
    ui.wait_js("document.getElementById('hd').textContent.includes('게시됨') ? true : null", 120, None)
    st, d = ui.api(f"/api/admin/job-postings/{code}")
    state["public_title"] = d.get("title")
    save_state(state)
    ui.caption("관리자", f"게시 완료 · {code} · 코퍼스 판에 고정")
    ui.p.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
    ui.pause(3)


# ---------------------------------------------------------------------------------------------- 3단계: 지원
def public_id_of(code: str) -> str:
    import psycopg
    with psycopg.connect(os.environ.get("DEMO_DATABASE_URL", DEMO_DB), autocommit=True) as c:
        return c.execute("SELECT public_id FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0]


def stage3(ui: UI, state: dict, args) -> None:
    code = state["posting_code"]
    pub = state.get("public_id") or public_id_of(code)
    state["public_id"] = pub
    ui.p.context.clear_cookies(name=args.applicant_cookie)                        # 이전 지원자 쿠키가 남아 있으면 지운다(새 지원자로 시작, 관리자 쿠키는 그대로)
    ui.goto("/jobs", "지원자", "채용 홈: 방금 게시한 AI 공고")
    card = ui.p.locator(f"a[data-apply='{pub}']")
    card.scroll_into_view_if_needed(timeout=30000)
    ui.pause(1.5)
    ui.click(card)
    ui.p.wait_for_url("**/login**", timeout=30000)
    ui.caption("지원자", "로그인 → 시험 모드 '시험 지원자로 시작'")
    ui.pause(1.0)
    ui.click("#tp")
    ui.p.wait_for_selector("#pick button[data-k]", timeout=30000)
    ui.pause(0.8)
    if ui.p.locator("#more").count():
        ui.click("#more")
    btn = ui.p.locator(f"#pick button[data-k='json'][data-c='{args.fixture}']")
    ui.caption("지원자", f"가상 AI 지원자({args.fixture}) 고르기 → 새 공고에 지원서 작성")
    ui.click(btn)
    ui.p.wait_for_url(f"**/jobs/{pub}/apply", timeout=60000)
    ui.wait_js("document.getElementById('consent') && typeof DRAFT !== 'undefined' && DRAFT ? true : null", 60, None)
    ui.caption("지원자", "지원서 확인(가상 지원자의 내용으로 채워짐)")
    ui.scroll_tour(5, 600)
    ui.p.locator("#consent").scroll_into_view_if_needed()
    ui.caption("지원자", "외부 AI 처리 동의 → 제출")
    ui.p.check("#consent")
    ui.pause(1.0)
    ui.click("#submit")
    try:
        ui.p.wait_for_url("**/me/applications", timeout=60000)
    except Exception as e:  # noqa: BLE001
        errs = ui.p.locator("#errs").inner_text() if ui.p.locator("#errs").count() else ""
        raise StageError(f"제출하지 못했습니다: {errs or e}")
    st, d = ui.api("/api/me/applications")
    aid = d["items"][0]["application_id"]
    state["application_id"] = aid
    save_state(state)
    ui.caption("지원자", f"제출 완료 · 지원 번호 {aid} · 내 지원 현황")
    ui.pause(4)


# ---------------------------------------------------------------------------------------------- 4단계: S0 1차 서류 · 1차 합격 선택
def stage4(ui: UI, state: dict, args) -> None:
    code, aid = state["posting_code"], state["application_id"]
    ensure_admin(ui, args.admin, args.password)
    advance(ui, code, "edit_until", "수정 마감")
    advance(ui, code, "screen_start_at", "S0 1차 서류 평가(이력서 칸마다 검색 → 평가, 외부 LLM)")
    ui.goto("/admin/documents", "관리자", "1차 서류 결정 화면: AI 결론은 참고 값")
    ui.p.select_option("#sel", code)
    ui.wait_js(f"""() => {{ const tr = [...document.querySelectorAll('#tb tr')].find((r) => (r.cells[0] || {{}}).textContent === '{aid}');
                 return tr && !tr.textContent.includes('평가 전') ? true : null; }}""", TO["s0"], "1차 평가 결과 표시", 3)
    ui.pause(2)
    ui.scroll_tour(2, 350)
    row = ui.p.locator("#tb tr", has=ui.p.locator("td:first-child", has_text=str(aid)))
    if row.locator("a", has_text="상세 열기").count():
        ui.click(row.locator("a", has_text="상세 열기"))
        ui.pause(3)
    ui.caption("관리자", "1차 합격 선택(사람 결정)")
    with ui.p.expect_response(lambda r: f"/postings/{code}/screen" in r.url, timeout=60000) as resp:
        ui.click(row.locator(".seg button", has_text="합격").first, 1.2)
    if resp.value.status != 201:
        raise StageError(f"1차 결정 저장 실패: {resp.value.text()[:300]}")
    ui.pause(2.5)
    advance(ui, code, "screen_due_at", "1차 확정(합격 → 코딩 대기 · 안내 발송)")
    ensure_applicant(ui, state)
    ui.goto("/me/applications", "지원자", "지원자 화면: 1차 결과와 응시 안내")
    ui.pause(1.5)
    ui.scroll_tour(2, 400)
    ui.pause(2)


# ---------------------------------------------------------------------------------------------- 5단계: S1 코딩
def coding_slot(ui: UI, slot: int) -> None:
    ui.wait_js(f"() => !document.getElementById('v_slot').classList.contains('hidden') && document.getElementById('ptitle').textContent.startsWith('{slot}번') ? true : null",
               TO["prep3"] if slot == 3 else 120, "3번 문제 준비(1·2번 리뷰 요약 → 검색 → 출제 → 검증)" if slot == 3 else None, 2)
    ui.caption("지원자", f"코딩 {slot}번 · 문제 읽기")
    ui.pause(2)
    ui.p.locator("#b_demo").wait_for(state="visible", timeout=30000)
    ui.caption("지원자", f"코딩 {slot}번 · 시험 모드 '모범 답안 채우기'(코드와 설명을 한 자씩)")
    ui.click("#b_demo")
    # 먼저 입력이 시작됐는지(버튼이 '바로 끝까지'로 바뀜) 본 뒤, 코드와 코드 설명이 다 입력되고 제출 버튼이 풀릴 때까지 기다린다
    ui.wait_js("() => document.getElementById('b_demo').textContent.trim() === '바로 끝까지' ? true : null", 60, None, 0.3)
    ui.wait_js("() => { const b = document.getElementById('b_demo'); const s = document.getElementById('b_sub'); return b.textContent.trim() === '모범 답안 채우기' && !s.disabled && document.getElementById('code').value.length > 0 ? true : null; }",
               TO["demo_fill"], f"{slot}번 모범 답안 한 자씩 입력·코드 설명 생성", 1)
    ui.pause(1.5)
    ui.caption("지원자", f"코딩 {slot}번 · 제출 → 서버 채점 게이지")
    ui.click("#b_sub")
    ui.wait_js("() => { const b = document.getElementById('b_sub'); return b.textContent.trim() === '제출' && !b.disabled && document.getElementById('rtable').textContent.includes('통과') ? true : null; }",
               TO["grade"], f"{slot}번 채점", 1)
    ui.p.locator("#rcard").scroll_into_view_if_needed()
    ui.pause(3)
    ui.caption("지원자", "다음 문제 →" if slot < 3 else "마치기")
    ui.click("#b_fin")
    ui.pause(1.5)


def stage5(ui: UI, state: dict, args) -> None:
    aid = state["application_id"]
    ensure_applicant(ui, state)
    ui.goto("/me/applications", "지원자", "S1 · 내 지원 현황 → 응시하기")
    go = ui.p.locator(f"a[href='/interview/{aid}/guide']")
    if go.count():
        ui.click(go)
        ui.p.wait_for_url(f"**/interview/{aid}/guide")
        ui.wait_js("() => !document.getElementById('go').disabled ? true : null", 60, None)
        ui.caption("지원자", "2차 응시 안내 → 코딩 테스트 시작")
        ui.pause(2)
        ui.click("#go")
        ui.p.wait_for_url(f"**/interview/{aid}/coding", timeout=60000)
    else:
        ui.goto(f"/interview/{aid}/coding", "지원자", "코딩 테스트")
        if ui.p.locator("#b_go").is_visible():
            ui.click("#b_go")
    st, cs = ui.api(f"/api/coding/{aid}/state")
    done = {s["slot"] for s in cs.get("slots", []) if s.get("finished")}
    for slot in (1, 2, 3):
        if slot in done:
            continue
        coding_slot(ui, slot)
    ui.wait_js("() => !document.getElementById('v_result').classList.contains('hidden') ? true : null", 120, None)
    ui.caption("지원자", "코딩 결과: 통과한 테스트 케이스 수(점수·등급은 보이지 않음)")
    ui.wait_js("() => !document.getElementById('b_next').disabled ? true : null", TO["after_coding"], "코딩 결과 정리(3번 리뷰·화상 난이도 판정)", 3)
    ui.scroll_tour(2, 450)
    ui.pause(2)
    ui.goto(f"/admin/results/{aid}/coding", "관리자", "관리자 화면: 코딩 결과(q3_scaled·리뷰)")
    ui.scroll_tour(3, 450)
    ui.pause(1)


# ---------------------------------------------------------------------------------------------- 6단계: S2 화상
def stage6(ui: UI, state: dict, args) -> None:
    aid = state["application_id"]
    ensure_applicant(ui, state)
    ui.goto(f"/interview/{aid}/coding", "지원자", "S2 · 코딩을 마치고 장치 점검으로")
    btn = ui.p.locator("#b_next")
    if btn.count() and btn.is_visible():
        ui.wait_js("() => !document.getElementById('b_next').disabled ? true : null", TO["after_coding"], "코딩 결과 정리", 3)
        ui.click(btn)
    else:
        ui.goto(f"/interview/{aid}/precheck")
    ui.p.wait_for_url(f"**/interview/{aid}/**", timeout=30000)
    if "/precheck" in ui.p.url:
        ui.caption("지원자", "사전 점검: 필수 동의(음성 녹음·외부 AI 처리) → 장치 점검")
        ui.pause(1)
        ui.p.check("#c_voice")
        ui.pause(0.5)
        ui.p.check("#c_ai")
        ui.pause(0.8)
        ui.click("#b_dev")
        res = ui.wait_js("""() => { const m = document.getElementById('devmsg').textContent; if (m.includes('통과')) return 'ok'; if (m.includes('실패')) return 'fail:' + [...document.querySelectorAll('#rows span')].map((s) => s.textContent).join(' / '); return null; }""",
                         TO["device"], "장치 점검(그래프 시작·카메라·마이크·얼굴 한 명)", 1)
        if res != "ok":
            raise StageError(f"장치 점검 실패: {res}")
        ui.pause(2)
        ui.click("#b_next")
        ui.p.wait_for_url(f"**/interview/{aid}/ready", timeout=120000)
    if "/ready" in ui.p.url:
        ui.caption("지원자", "면접 안내 · 질문 준비(사내 모델)")
        ui.wait_js("() => !document.getElementById('b_start').disabled ? true : null", TO["iv_ready"], "화상 질문 준비(사내 모델·검색)", 2)
        ui.pause(2)
        ui.click("#b_start")
        ui.p.wait_for_url(f"**/interview/{aid}/live", timeout=120000)
    seen, n_ans = set(), 0
    while "/done" not in ui.p.url:
        reason = "첫 질문 표시" if not seen else "다음 질문 준비(답변 평가 · 꼬리 질문 생성, 사내 모델)"
        cur = ui.wait_js("""(seen) => { if (location.pathname.endsWith('/done')) return {done: true};
            if (typeof curItem === 'undefined' || curItem == null || seen.includes(String(curItem))) return null;
            const q = document.getElementById('qtext').textContent; if (!q || q.includes('불러오는 중')) return null;
            if (!document.getElementById('wait').classList.contains('hidden')) return null;
            return {item: String(curItem), n: st && st.n, kind: st && st.kind, q}; }""".replace("(seen) =>", "() =>").replace("seen.includes", f"{json.dumps(sorted(seen))}.includes"),
                         TO["iv_next"] if seen else TO["iv_ready"], reason, 1)
        if cur.get("done"):
            break
        seen.add(cur["item"])
        ui.caption("지원자", f"화상 {cur['n']}/10 · {cur['kind']} · 질문을 듣고 '글로 답하기'")
        ui.pause(1.5)
        if ui.p.locator("#b_text").is_visible():
            ui.click("#b_text")
        text = ui.wait_js("""() => { const t = document.getElementById('sampletext').textContent; if (!t || t.includes('만드는 중')) return null; return t; }""",
                          TO["sample"], "시험 모드 모범 답안 만들기(외부 LLM)", 1)
        if "만들지 못했습니다" in text:
            state.setdefault("retries", []).append({"stage": "S2", "item": cur["item"], "note": "모범 답안 생성 실패 → 대체 답변"})
            text = "질문에 대해 제가 했던 프로젝트 경험을 바탕으로 답하겠습니다. 문제를 작게 나누고, 측정한 값으로 원인을 확인한 뒤, 고친 결과를 다시 재서 확인했습니다."
        if "/done" in ui.p.url or ui.js("() => typeof answered !== 'undefined' && answered"):
            continue
        ui.caption("지원자", f"화상 {cur['n']}/10 · 모범 답안을 글로 제출")
        ta = ui.p.locator("#ta")
        ta.fill(text)
        ui.pause(2.0)
        ui.click("#b_tsend")
        n_ans += 1
        ui.pause(1.0)
    state["s2_answers"] = n_ans
    save_state(state)
    ui.caption("지원자", "면접 종료 화면")
    ui.pause(4)


# ---------------------------------------------------------------------------------------------- 7단계: S3 보고서 · 최종 선발
def report_ready(aid: int) -> bool:
    import psycopg
    with psycopg.connect(os.environ.get("DEMO_DATABASE_URL", DEMO_DB), autocommit=True) as c:
        return bool(c.execute("SELECT 1 FROM final_report WHERE application_id=%s", (aid,)).fetchone())


def stage7(ui: UI, state: dict, args) -> None:
    code, aid = state["posting_code"], state["application_id"]
    ensure_admin(ui, args.admin, args.password)
    ui.goto(f"/admin/results/{aid}/interview", "관리자", "S2 화상 결과: 문항별 평가·tech_score")
    ui.scroll_tour(3, 500)
    ui.caption("관리자", "종합 보고서 만드는 중(S3)")
    with ui.tl.wait("S3 종합 보고서 생성(외부 LLM)"):
        poll(lambda: report_ready(aid), TO["report"], 5, "종합 보고서")
    advance(ui, code, "close_at", "전형 마감 · 순위 확정(S3)")
    ui.goto(f"/admin/results/{aid}/summary", "관리자", "종합 결과: 코딩과 화상 점수를 따로(종합 점수 없음)")
    ui.scroll_tour(4, 500)
    ui.goto(f"/admin/final?posting={code}", "관리자", "최종 선발 화면: 순위 판·AI 추천은 참고 값")
    ui.p.select_option("#sel", code)

    def board_open():
        st, d = ui.api(f"/api/admin/final?posting={code}")
        b = (d or {}).get("board") or {}
        return b if (b.get("status") or {}).get("open") else None
    with ui.tl.wait("최종 선발 화면 열림(순위 확정)"):
        poll(board_open, TO["final_open"], 5, "최종 선발 화면")
    ui.p.reload()
    ui.p.select_option("#sel", code)
    ui.pause(2)
    row = ui.p.locator("#tb tr", has=ui.p.locator(f"button[onclick^='decide({aid},']"))
    ui.caption("관리자", "최종 선발: 합격(사람 결정)")
    with ui.p.expect_response(lambda r: "/api/admin/final/decide" in r.url, timeout=60000) as resp:
        ui.click(row.locator(".seg button", has_text="합격").first, 1.2)
    if resp.value.status != 201:
        raise StageError(f"최종 결정 저장 실패: {resp.value.text()[:300]}")
    ui.pause(2.5)
    advance(ui, code, "announce_at", "발표 확정")
    advance(ui, code, "final_notice", "최종 안내 발송")
    ensure_applicant(ui, state)
    ui.goto("/me/applications", "지원자", "지원자 화면: 최종 결과 안내")
    ui.pause(1.5)
    ui.scroll_tour(2, 400)
    ui.pause(3)


STAGE_FN = {1: stage1, 2: stage2, 3: stage3, 4: stage4, 5: stage5, 6: stage6, 7: stage7}
NEEDS = {2: ["run_id"], 3: ["posting_code"], 4: ["posting_code", "application_id"], 5: ["application_id"], 6: ["application_id"], 7: ["posting_code", "application_id"]}


# ---------------------------------------------------------------------------------------------- 상태 파일 · 브라우저
_STATE_PATH: pathlib.Path | None = None


def save_state(state: dict) -> None:
    if _STATE_PATH:
        _STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def make_face_y4m(out: pathlib.Path, w: int = 640, h: int = 480, frames: int = 30) -> pathlib.Path:
    """가짜 카메라 영상(얼굴 사진 한 장을 되풀이하는 y4m). 크롬의 --use-file-for-fake-video-capture 로 넣는다."""
    if out.exists():
        return out
    import cv2
    import numpy as np
    img = cv2.imread(str(FACE_PNG))
    if img is None:
        raise StageError(f"얼굴 사진을 읽지 못했습니다: {FACE_PNG}")
    ih, iw = img.shape[:2]
    s = min(w / iw, h / ih)
    small = cv2.resize(img, (int(iw * s) // 2 * 2, int(ih * s) // 2 * 2))
    canvas = np.full((h, w, 3), 235, np.uint8)
    y0, x0 = (h - small.shape[0]) // 2, (w - small.shape[1]) // 2
    canvas[y0:y0 + small.shape[0], x0:x0 + small.shape[1]] = small
    yuv = cv2.cvtColor(canvas, cv2.COLOR_BGR2YUV_I420).tobytes()
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("wb") as f:
        f.write(f"YUV4MPEG2 W{w} H{h} F15:1 Ip A1:1 C420jpeg\n".encode())
        for _ in range(frames):
            f.write(b"FRAME\n" + yuv)
    return out


def launch(pw, args, video_dir: pathlib.Path, storage: pathlib.Path | None):
    y4m = make_face_y4m(OUT_ROOT / "_assets" / "face.y4m")
    flags = ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", f"--use-file-for-fake-video-capture={y4m}",
             "--autoplay-policy=no-user-gesture-required", "--lang=ko-KR"]
    kw = {"headless": not args.headed, "args": flags}
    if args.browser == "chrome":
        kw["channel"] = "chrome"
    browser = pw.chromium.launch(**kw)
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, record_video_dir=str(video_dir), record_video_size={"width": 1440, "height": 900},
                              locale="ko-KR", timezone_id="Asia/Seoul", storage_state=str(storage) if storage and storage.exists() else None,
                              permissions=["camera", "microphone"])
    ctx.add_init_script(script=f"({CAPTION_JS})();")
    if args.browser == "chromium":
        ctx.add_init_script(script=f"({BRAND_SHIM})();")              # 번들 Chromium 은 상표가 'Chromium' 이라 사전 점검의 Chrome 확인을 못 넘는다(시험 도구에서만)
    ctx.set_default_timeout(60000)
    return browser, ctx


def run_stage(ctx, n: int, run_dir: pathlib.Path, state: dict, args) -> bool:
    name = STAGES[n]
    print(f"\n=== {name} ===", flush=True)
    tl = Timeline(name)
    page = ctx.new_page()
    ui = UI(page, args.base, tl, args.slow)
    err = None
    try:
        STAGE_FN[n](ui, state, args)
        state.setdefault("stages_done", [])
        if name not in state["stages_done"]:
            state["stages_done"].append(name)
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
        traceback.print_exc()
        try:
            page.screenshot(path=str(run_dir / f"{name}_error.png"), full_page=True)
        except Exception:  # noqa: BLE001
            pass
    finally:
        video_name = None
        try:
            ctx.storage_state(path=str(run_dir / "storage.json"))
        except Exception:  # noqa: BLE001
            pass
        vid = page.video
        page.close()
        if vid:
            target = run_dir / f"{name}.webm"
            if target.exists():
                target = run_dir / f"{name}_{dt.datetime.now():%H%M%S}.webm"
            vid.save_as(str(target))
            try:
                pathlib.Path(vid.path()).unlink()
            except Exception:  # noqa: BLE001
                pass
            video_name = target.name
        tl.dump(run_dir / f"{name}.timeline.json", video_name, err)
        state.setdefault("stage_log", []).append({"stage": name, "video": video_name, "seconds": tl.now(), "error": err,
                                                   "long_waits": [w for w in tl.waits if w["trim"]]})
        save_state(state)
    print(f"=== {name} {'실패: ' + err if err else '끝'} ({tl.now():.0f}초) ===", flush=True)
    return err is None


# ---------------------------------------------------------------------------------------------- 점검(LLM 호출 없음)
def dry_check(args) -> int:
    from playwright.sync_api import sync_playwright
    run_dir = OUT_ROOT / f"dry-{dt.datetime.now():%Y%m%d-%H%M}"
    run_dir.mkdir(parents=True, exist_ok=True)
    tmp = run_dir / "_raw"
    results = []

    def ok(name, cond, info=""):
        results.append({"check": name, "ok": bool(cond), "info": str(info)[:300]})
        print(f"  {'OK  ' if cond else 'FAIL'} {name} {info}", flush=True)

    y4m = make_face_y4m(OUT_ROOT / "_assets" / "face.y4m")
    try:                                                                             # 가짜 카메라 영상에서 얼굴이 하나로 잡히는지(서버와 같은 함수, LLM 없음)
        sys.path.insert(0, str(ROOT))
        import cv2
        import numpy as np
        from app.media import face
        raw = y4m.read_bytes()
        hdr_end = raw.index(b"\n") + 1 + len(b"FRAME\n")
        w, h = 640, 480
        yuv = np.frombuffer(raw[hdr_end:hdr_end + w * h * 3 // 2], np.uint8).reshape(h * 3 // 2, w)
        ok("가짜 카메라 영상에 얼굴 1명", len(face.detect_faces(cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_I420))) == 1)
    except Exception as e:  # noqa: BLE001
        ok("가짜 카메라 영상에 얼굴 1명", False, e)
    with sync_playwright() as pw:
        browser, ctx = launch(pw, args, tmp, None)
        page = ctx.new_page()
        tl = Timeline("dry_dev")
        ui = UI(page, args.base, tl, args.slow)
        ui.goto("/dev", "지원자", "점검: /dev 화면 10초 녹화")
        ok("/dev 열림", page.locator("h1", has_text="시험 지원자로 시작").count() > 0)
        page.wait_for_timeout(10000)
        media = page.evaluate("""async () => { const s = await navigator.mediaDevices.getUserMedia({video: true, audio: true});
            const ctx = new AudioContext(); const an = ctx.createAnalyser(); an.fftSize = 512; ctx.createMediaStreamSource(s).connect(an);
            const buf = new Uint8Array(512); let peak = 0; const t0 = Date.now();
            while (Date.now() - t0 < 2500) { an.getByteTimeDomainData(buf); buf.forEach((v) => (peak = Math.max(peak, Math.abs(v - 128)))); await new Promise((r) => setTimeout(r, 50)); }
            const v = s.getVideoTracks()[0].getSettings(); s.getTracks().forEach((t) => t.stop());
            const brand = navigator.userAgentData ? navigator.userAgentData.brands.some((b) => b.brand === 'Google Chrome') : /Chrome\\//.test(navigator.userAgent);
            return {video: s.getVideoTracks().length, w: v.width, h: v.height, audio: s.getAudioTracks().length, peak, brand}; }""")
        ok("가짜 카메라·마이크(권한 창 없음)", media["video"] == 1 and media["audio"] == 1, media)
        ok("마이크 소리 크기(사전 점검 기준 6 이상)", media["peak"] >= 6, media["peak"])
        ok("사전 점검의 Chrome 확인 통과", media["brand"], args.browser)
        vid = page.video
        page.close()
        vid.save_as(str(run_dir / "00_dry_dev.webm"))
        tl.dump(run_dir / "00_dry_dev.timeline.json", "00_dry_dev.webm", None)
        page = ctx.new_page()
        ui = UI(page, args.base, Timeline("dry"), 0.3)
        ensure_admin(ui, args.admin, args.password)
        ok("관리자 로그인", ui.api("/api/admin/me")[0] == 200)
        for path, sel in [("/admin/docs", "#file"), ("/admin/docs", "#go"), ("/admin/staffing", "body"), ("/admin/job-postings", "#tb"),
                          ("/admin/documents", "#sel"), ("/admin/final", "#sel"), ("/admin/results", "#rows"), ("/admin/applicants", "#rows")]:
            ui.goto(path)
            ok(f"{path} {sel}", page.locator(sel).count() > 0)
        st, d = ui.api("/api/admin/job-postings")
        codes = [x["code"] for x in d.get("items", [])]
        ok("공고 목록 API", st == 200, codes)
        open_code = next((x["code"] for x in d.get("items", []) if x["status"] == "접수 중"), None)
        if open_code:
            ui.goto(f"/admin/job-postings/{open_code}")
            ok(f"공고 상세 '다음 날짜로 넘기기' 버튼 보임({open_code}, 누르지 않음)", page.locator("#adv:not(.hidden) #advbtn").count() == 1, page.locator("#advnext").inner_text())
        ok("문서 편입 API(읽기)", ui.api("/api/admin/doc-runs")[0] == 200)
        page.close()
        page = ctx.new_page()                                                          # 지원자 쪽: 로그인 화면의 시험 지원자 목록(누르지 않음)
        ui = UI(page, args.base, Timeline("dry"), 0.3)
        ui.goto("/jobs")
        ok("채용 홈 지원하기 버튼", page.locator("a[data-apply]").count() > 0, page.locator("a[data-apply]").count())
        ui.goto("/login?next=/jobs/XYZ/apply")
        page.click("#tp")
        page.wait_for_selector("#pick button[data-k]")
        if page.locator("#more").count():
            page.click("#more")
        ok(f"가상 지원자 {args.fixture} 버튼", page.locator(f"#pick button[data-k='json'][data-c='{args.fixture}']").count() == 1)
        ok("로그인 화면이 지원 공고를 넘긴다(applyTarget)", page.evaluate("applyTarget()") == "XYZ")
        ok("관리자·지원자 쿠키 분리(관리자 쿠키 유지)", any(c["name"] == "s2sess_admin" for c in ctx.cookies()) and not any(c["name"] == args.applicant_cookie for c in ctx.cookies()),
           [c["name"] for c in ctx.cookies()])
        page.close()
        ctx.close()
        browser.close()
    try:
        for p in tmp.glob("*.webm"):
            p.unlink()
        tmp.rmdir()
    except Exception:  # noqa: BLE001
        pass
    (run_dir / "dry_check.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    bad = [r for r in results if not r["ok"]]
    print(f"\n점검 {len(results) - len(bad)}/{len(results)} 통과 · 결과 {run_dir}")
    return 1 if bad else 0


# ---------------------------------------------------------------------------------------------- LLM 호출 수(읽기 전용)
def count_calls(state: dict) -> dict:
    import psycopg
    aid, rid = state.get("application_id"), state.get("run_id")
    out = {}
    with psycopg.connect(os.environ.get("DEMO_DATABASE_URL", DEMO_DB), autocommit=True) as c:
        if rid:
            out["doc_runs.llm_calls"] = c.execute("SELECT llm_calls FROM doc_runs WHERE run_id=%s", (rid,)).fetchone()[0]
        if aid:
            for t, where in (("screening_llm_call", "application_id=%s"), ("coding_llm_call", "application_id=%s"), ("final_report_llm_call", "application_id=%s"),
                             ("interview_llm_call", "session_id IN (SELECT session_id FROM interview_session WHERE application_id=%s)")):
                rows = c.execute(f"SELECT provider, model, count(*), count(fail_reason) FROM {t} WHERE {where} GROUP BY 1,2 ORDER BY 1,2", (aid,)).fetchall()
                out[t] = [{"provider": r[0], "model": r[1], "calls": r[2], "failed": r[3]} for r in rows]
    return out


# ---------------------------------------------------------------------------------------------- 실행
def main() -> int:
    ap = argparse.ArgumentParser(description="정돌테크 채용 시연 영상 녹화(관리자 ⇄ 지원자, D → S3)")
    ap.add_argument("--base", default="http://127.0.0.1:8001")
    ap.add_argument("--pdf", default=str(DEFAULT_PDF))
    ap.add_argument("--fixture", default=DEFAULT_FIXTURE, help="가상 지원자 JSON 번호(N24·N27 = AI)")
    ap.add_argument("--admin", default="kim.hr")
    ap.add_argument("--password", default=os.environ.get("DEMO_ADMIN_PASSWORD", "admin-1234"))
    ap.add_argument("--from-stage", type=int, default=1)
    ap.add_argument("--to-stage", type=int, default=7)
    ap.add_argument("--state", help="이어서 할 때 state.json(posting_code·application_id·run_id)")
    ap.add_argument("--out", help="결과 폴더(기본 data/demo_video/<YYYYMMDD-HHMM>)")
    ap.add_argument("--browser", choices=["chromium", "chrome"], default="chromium")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--applicant-cookie", default="s2sess_app", help="지원자 쿠키 이름(config web.cookie_applicant)")
    ap.add_argument("--slow", type=float, default=1.0, help="보기 좋게 쉬는 시간 배율")
    ap.add_argument("--dry-check", action="store_true", help="LLM 호출 없는 점검만")
    ap.add_argument("--count-calls", action="store_true", help="state.json 의 지원 건·문서 편입의 LLM 호출 수만 센다")
    args = ap.parse_args()
    if args.dry_check:
        return dry_check(args)

    global _STATE_PATH
    state: dict = {}
    if args.state:
        _STATE_PATH = pathlib.Path(args.state)
        state = json.loads(_STATE_PATH.read_text(encoding="utf-8")) if _STATE_PATH.exists() else {}
    if args.count_calls:
        print(json.dumps(count_calls(state), ensure_ascii=False, indent=2))
        return 0
    run_dir = pathlib.Path(args.out) if args.out else (pathlib.Path(state["run_dir"]) if state.get("run_dir") else OUT_ROOT / f"{dt.datetime.now():%Y%m%d-%H%M}")
    run_dir.mkdir(parents=True, exist_ok=True)
    state["run_dir"] = str(run_dir)
    if not _STATE_PATH:
        _STATE_PATH = run_dir / "state.json"
        if _STATE_PATH.exists() and not state:
            state = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
            state["run_dir"] = str(run_dir)
    save_state(state)
    miss = [k for k in NEEDS.get(args.from_stage, []) if not state.get(k)]   # 뒤 단계 값은 앞 단계가 만든다: 시작 단계만 검사
    if miss:
        print(f"{STAGES[args.from_stage]} 에 필요한 값이 state 에 없습니다: {miss}")
        return 2
    from playwright.sync_api import sync_playwright
    t0 = time.time()
    with sync_playwright() as pw:
        browser, ctx = launch(pw, args, run_dir / "_raw", run_dir / "storage.json")
        try:
            for n in range(args.from_stage, args.to_stage + 1):
                if not run_stage(ctx, n, run_dir, state, args):
                    print(f"\n멈춤: {STAGES[n]} 실패. 고친 뒤 --from-stage {n} --state {_STATE_PATH} 로 이어서 하세요.")
                    return 1
        finally:
            ctx.close()
            browser.close()
            try:
                (run_dir / "_raw").rmdir()
            except Exception:  # noqa: BLE001
                pass
            try:
                state["llm_calls"] = count_calls(state)
            except Exception as e:  # noqa: BLE001
                state["llm_calls"] = {"error": str(e)[:200]}
            state["total_seconds"] = round(time.time() - t0, 1)
            save_state(state)
    print(f"\n끝: {run_dir} ({(time.time() - t0) / 60:.1f}분)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

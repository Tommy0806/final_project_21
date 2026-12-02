"""문서 편입 결과 둘러보기 영상(읽기 전용, LLM 호출 없음).
이미 끝난 문서 편입 한 건(run_id)을 관리자 화면으로 보여 준다: 에이전트가 거친 도구 순서 → 만들어진 문서(등급·섹션·금지어) → 인력 요청 → 게시된 공고.
사용(interview 폴더): PYTHONUTF8=1 ../.venv/Scripts/python tools/demo_tour_docs.py --run 1 [--posting JP-AI-02]
결과: data/demo_video/<YYYYMMDD-HHMM>-docs_tour/docs_tour.webm"""
from __future__ import annotations

import argparse
import html
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import demo_record as R  # noqa: E402  같은 화면 도우미(자막·클릭 강조·로그인)를 쓴다

TOOL_KO = {"read_document": "PDF 읽기", "describe_figures": "그림 설명", "classify": "인사/기술 자동 분류", "set_label": "분류 확정",
           "translate_and_store": "한국어 번역·저장", "propose_tech_docs": "1·2·3급 프로젝트·연구·단위 코드 문서 만들기",
           "propose_open_issues": "미해결 과제 문서", "propose_incident_docs": "장애 회고 문서", "propose_staffing_request": "인력 요청 제안",
           "propose_jd_items": "직무별 JD 항목", "propose_tech_cards": "기술 카드", "submit_for_approval": "승인 대기에 올리기",
           "apply_to_corpus": "코퍼스에 반영(검증기 통과해야 함)", "regenerate_doc": "검증 실패 문서만 다시 쓰기", "hold_for_human": "사람에게 넘김",
           "finish": "끝(요약)", "reject_document": "거부", "propose_talent_values": "인재상 후보", "propose_screening_guide_update": "서류 가이드 후보"}

PANEL_JS = """(h) => { let d = document.getElementById('__demo_panel'); if (!d) { d = document.createElement('div'); d.id = '__demo_panel';
  d.style.cssText = 'position:fixed;right:24px;top:80px;z-index:2147483646;background:rgba(17,24,39,.94);color:#fff;font:14px/1.6 "Malgun Gothic",sans-serif;padding:14px 18px;border-radius:12px;max-width:560px;box-shadow:0 8px 24px #0006';
  document.documentElement.appendChild(d); } d.innerHTML = h; }"""
HIDE_PANEL_JS = "() => { const d = document.getElementById('__demo_panel'); if (d) d.remove(); }"


def tour(ui: R.UI, run_id: int, posting: str | None, args) -> None:
    R.ensure_admin(ui, args.admin, args.password)
    st, d = ui.api(f"/api/admin/doc-runs/{run_id}")
    if st != 200:
        raise R.StageError(f"문서 편입 {run_id} 을 읽지 못했습니다: {st}")
    ui.goto("/admin/docs", "관리자", f"문서 편입 결과 보기 · {d['file_name']}")
    ui.pause(2)
    # 1) 에이전트가 거친 도구 순서
    rows = "".join(f"<div>{c['step']:>2}. {html.escape(TOOL_KO.get(c['tool'], c['tool']))}"
                   f"{'' if c['ok'] else ' <b style=\"color:#fca5a5\">(거절: ' + html.escape(str(c.get('error') or ''))[:60] + ')</b>'}</div>"
                   for c in d.get("tool_calls", []))
    ui.caption("관리자", f"편입 에이전트가 거친 순서: 도구 {d['steps']}번 · 외부 LLM {d['llm_calls']}번 · 사람 확인 뒤 검색 대상")
    ui.js(PANEL_JS, f"<b>문서 편입 #{run_id} · {html.escape(d['file_name'])}</b><div style='opacity:.8;margin-bottom:6px'>분류: {html.escape(str(d.get('label')))}</div>{rows}")
    ui.pause(9)
    ui.js(HIDE_PANEL_JS)
    # 2) 만들어진 문서(등급·섹션·금지어)
    ui.js("(id) => show(id)", run_id)
    ui.wait_js("() => document.getElementById('detail') && !document.getElementById('detail').classList.contains('hidden') ? true : null", 30, None)
    ui.pause(1.5)
    cards = ui.p.locator("#detail > .card")
    order = sorted(range(cards.count()), key=lambda i: -int((d["docs"][i] or {}).get("tier", 0)) if i < len(d["docs"]) else 0)
    tier_name = {3: "3급 공개", 2: "2급 기밀", 1: "1급 최상위 기밀", 0: "0급 평가 기준·단위 코드"}
    shown = 0
    for i in order:
        if i >= len(d["docs"]):
            continue
        doc = d["docs"][i]
        if doc["tier"] == 0 and doc["doc_id"].startswith("CRT-CARD") and shown >= 7:
            continue                                                   # 기술 카드는 몇 개만
        card = cards.nth(i)
        card.scroll_into_view_if_needed()
        card.evaluate("(e) => { e.style.outline = '3px solid #f97316'; e.style.outlineOffset = '2px'; }")
        ui.caption("관리자", f"{doc['doc_id']} · {tier_name.get(doc['tier'], str(doc['tier']) + '급')} · 섹션 {len(doc.get('sections', []))}개")
        ui.pause(3.2 if doc["tier"] >= 1 or doc["doc_id"].startswith(("PRJ", "RES", "ISS", "HRQ", "UNT")) else 1.6)
        card.evaluate("(e) => { e.style.outline = ''; }")
        shown += 1
    # 3) 인력 요청 → 4) 게시된 공고
    ui.goto(f"/admin/staffing/{run_id}", "관리자", "같은 편입에서 나온 인력 요청(담당자가 AI 직무로 확정)")
    ui.scroll_tour(3, 450)
    if posting:
        ui.goto(f"/admin/job-postings/{posting}", "관리자", f"게시된 공고 {posting} · 게시 시점의 코퍼스 판에 고정(새 문서가 검색 대상)")
        ui.scroll_tour(3, 450)
    ui.caption("관리자", "문서 편입 결과 둘러보기 끝")
    ui.pause(2)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", default="http://127.0.0.1:8001")
    ap.add_argument("--run", type=int, required=True)
    ap.add_argument("--posting")
    ap.add_argument("--admin", default="kim.hr")
    ap.add_argument("--password", default="admin-1234")
    ap.add_argument("--slow", type=float, default=1.0)
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--browser", choices=["chromium", "chrome"], default="chromium")
    args = ap.parse_args()
    out = R.OUT_ROOT / (time.strftime("%Y%m%d-%H%M") + "-docs_tour")
    out.mkdir(parents=True, exist_ok=True)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser, ctx = R.launch(pw, args, out / "_raw", None)
        page = ctx.new_page()
        ui = R.UI(page, args.base, R.Timeline("docs_tour"), args.slow)
        try:
            tour(ui, args.run, args.posting, args)
        finally:
            vid = page.video
            page.close()
            ctx.close()
            browser.close()
            if vid:
                pathlib.Path(vid.path()).replace(out / "docs_tour.webm")
            try:
                (out / "_raw").rmdir()
            except Exception:  # noqa: BLE001
                pass
    print(f"끝: {out / 'docs_tour.webm'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

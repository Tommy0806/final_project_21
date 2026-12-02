"""rank_agent(S3-60~S3-68): 추천 지원자를 둘씩 비교해 줄 세운다. 공고 단위로 한 번에 한 명씩 넣는다.
- 대상은 결론이 추천인 지원자뿐이다. 입력은 보고서뿐이고 이름 대신 A·B 를 쓴다(감정·꼬리 원문·인용 없음, S3-62).
- 이진 삽입: 삽입 1회당 비교 ≤ ⌈log₂(n+1)⌉. 한 쌍을 (A,B)·(B,A)로 두 번 묻고 엇갈리면 점수 순(S3-63).
- 출력 {winner, 이유, refs} 를 검사하고 어기면 1회 재요청, 그래도 어기면 그 비교는 점수 순(S3-64). 실패한 지원자는 score_fallback.
- 순위표는 쌓기만 한다(llm_ranking_run·llm_ranking). 공고별 잠금으로 한 번에 한 명만(S3-65). LLM 순위는 참고이고 결정은 사람이다(R1)."""
from __future__ import annotations

import json
import math
import os
import re

import psycopg

from app.llm import router
from app.prompts import s3 as P
from app.settings import settings

BANNED = re.compile(r"(감정|표정|불안|긴장|거짓|진실|숨기|숨김|의도|정직|우울)")


def _provider() -> tuple[str, str]:
    return ("fake", "fake") if os.environ.get("LLM_FAKE") == "1" else ("anthropic", settings()["llm"]["external"]["model"])


def _report(conn: psycopg.Connection, application_id: int) -> dict:
    """비교에 쓰는 보고서 한 장. 인용(quote)과 꼬리 원문은 넣지 않는다. 점수는 원래 표에서 읽는다(뷰)."""
    r = conn.execute(
        """SELECT d.report_id, d.judge, d.q3_scaled, d.tech_score, d.conclusion_reason, d.preliminary, f.created_at
           FROM v_final_report_display d JOIN final_report f USING(report_id) WHERE d.application_id=%s ORDER BY f.created_at DESC, d.report_id DESC LIMIT 1""",
        (application_id,)).fetchone()
    j = r[1] if isinstance(r[1], dict) else json.loads(r[1] or "{}")
    return {"application_id": application_id, "report_id": r[0], "judge": j, "q3": float(r[2]) if r[2] is not None else None,
            "tech": float(r[3]) if r[3] is not None else None, "report_at": r[6]}


def _sheet(rep: dict) -> dict:
    j = rep["judge"]
    return {"3번 점수": rep["q3"], "화상 기술 점수": rep["tech"],
            "tech_strengths": [p["text"] for p in j.get("tech_strengths", [])], "tech_weaknesses": [p["text"] for p in j.get("tech_weaknesses", [])],
            "nontech": [f"{n['talent_id']} {n['label']}: {n['text']}" for n in j.get("nontech", [])], "overall": j.get("overall", ""),
            "결론 이유": j.get("conclusion_reason", "")}


def _valid_refs(refs, sheets: dict[str, dict]) -> bool:
    if not isinstance(refs, list) or not refs:
        return False
    for r in refs:
        m = re.fullmatch(r"([AB])\.(tech_strengths|tech_weaknesses|nontech)\.(\d+)|([AB])\.overall", str(r))
        if not m:
            return False
        who = m.group(1) or m.group(4)
        if m.group(2) and int(m.group(3)) >= len(sheets[who][m.group(2)]):
            return False
    return True


def score_wins(new: dict, old: dict) -> bool:
    """점수 순: 코딩 3번 ↓ → tech_score ↓ → 보고서 저장 시각 ↑. 새 지원자가 위면 True."""
    a = (-(new["q3"] if new["q3"] is not None else -1), -(new["tech"] if new["tech"] is not None else -1), new["report_at"])
    b = (-(old["q3"] if old["q3"] is not None else -1), -(old["tech"] if old["tech"] is not None else -1), old["report_at"])
    return a < b


def _ask_pair(conn, posting: str, first: dict, second: dict, order: str, phase: str, attempt_meta: dict) -> str | None:
    """프롬프트의 A=first, B=second 로 묻는다. 이긴 쪽의 application_id 를 돌려준다. 검사에 걸리면 1회 재요청 뒤 None."""
    sheets = {"A": _sheet(first), "B": _sheet(second)}
    prov, model = _provider()
    notes = ""
    for attempt in (1, 2):
        prompt = P.render(P.RANK, a=P.data("A", json.dumps(sheets["A"], ensure_ascii=False)), b=P.data("B", json.dumps(sheets["B"], ensure_ascii=False))) + notes
        reason = refs = winner = None
        fail = None
        try:
            out = router.call(conn, 0, None, "rank_compare", prompt, 3, max_tokens=500, meta={**attempt_meta, "attempt": attempt},
                              final_app=first["application_id"], node="rank_agent", attempt=attempt)
            winner, reason, refs = out.get("winner"), str(out.get("reason", "")), out.get("refs")
            if winner not in ("A", "B") or not reason.strip() or BANNED.search(reason) or not _valid_refs(refs, sheets):
                fail = "invalid_output"
        except (router.AuthError, router.LeakError):
            raise
        except Exception as e:  # noqa: BLE001
            fail = f"{type(e).__name__}"
        conn.execute(
            """INSERT INTO rank_comparison(posting_code,app_a,app_b,asked_order,phase,winner,reason,refs,provider,model,prompt_version,attempt,fail_reason)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (posting, first["application_id"], second["application_id"], order, phase, winner if not fail else None, reason if not fail else None,
             json.dumps(refs if not fail and refs else [], ensure_ascii=False), prov, model, P.VERSION, attempt, fail))
        if not fail:
            return (first if winner == "A" else second)["application_id"]
        notes = "\n[수정 요청] 형식과 규칙을 지키세요: winner는 A 또는 B, 이유 두 문장, refs는 보고서 칸 id, 감정·해석 낱말 금지."
    return None


def compare(conn, posting: str, x: dict, y: dict, phase: str, meta: dict) -> tuple[bool, str]:
    """x 가 y 보다 위인가? (결과, 방식) — 방식: llm / tie_score / score_fallback."""
    w1 = _ask_pair(conn, posting, x, y, "AB", phase, meta)
    w2 = _ask_pair(conn, posting, y, x, "BA", phase, meta)
    if w1 is None or w2 is None:
        return score_wins(x, y), "score_fallback"                                    # S3-64: 검사에 못 맞추면 그 비교는 점수 순
    if w1 != w2:
        return score_wins(x, y), "tie_score"                                         # S3-63: 엇갈리면 동급 → 점수 순
    return w1 == x["application_id"], "llm"


# ------------------------------------------------------------------ 순위표(쌓기만)
def current_ranking(conn: psycopg.Connection, posting: str) -> tuple[int, list[tuple[int, str]]]:
    v = conn.execute("SELECT coalesce(max(version),0) FROM llm_ranking_run WHERE posting_code=%s", (posting,)).fetchone()[0]
    rows = conn.execute("SELECT application_id, source FROM llm_ranking WHERE posting_code=%s AND version=%s ORDER BY position", (posting, v)).fetchall()
    # 철회·불참·삭제된 지원자는 뺀다(S3-54)
    ok = {r[0] for r in conn.execute("SELECT application_id FROM applications WHERE posting_code=%s AND status IN('report_ready','final_pass','final_fail') AND purged_at IS NULL", (posting,)).fetchall()}
    return v, [(a, s) for a, s in rows if a in ok]


def _write(conn, posting: str, version: int, phase: str, app: int | None, comps: int, order: list[tuple[int, str]]) -> None:
    conn.execute("INSERT INTO llm_ranking_run(posting_code,version,phase,application_id,comparisons,model) VALUES(%s,%s,%s,%s,%s,%s)",
                 (posting, version, phase, app, comps, _provider()[1]))
    for pos, (a, src) in enumerate(order, 1):
        conn.execute("INSERT INTO llm_ranking(posting_code,version,application_id,position,source) VALUES(%s,%s,%s,%s,%s)", (posting, version, a, pos, src))


def insert_one(conn: psycopg.Connection, posting: str, application_id: int, meta: dict | None = None) -> dict:
    meta = meta or {}
    version, order = current_ranking(conn, posting)
    order = [(a, s) for a, s in order if a != application_id]                     # 다시 만든 보고서면 자리를 새로 찾는다
    new = _report(conn, application_id)
    reports = {a: _report(conn, a) for a, _ in order}
    lo, hi, comps, fallback = 0, len(order), 0, False
    cap = math.ceil(math.log2(len(order) + 1)) if order else 0
    while lo < hi:
        mid = (lo + hi) // 2
        wins, how = compare(conn, posting, new, reports[order[mid][0]], "insert", meta)
        comps += 1
        fallback |= how == "score_fallback"
        lo, hi = (lo, mid) if wins else (mid + 1, hi)
    order.insert(lo, (application_id, "score_fallback" if fallback else "llm"))
    _write(conn, posting, version + 1, "insert", application_id, comps, order)
    return {"position": lo + 1, "comparisons": comps, "cap": cap, "fallback": fallback}


def process_next(conn: psycopg.Connection, posting: str, meta: dict | None = None) -> dict | None:
    """대기 요청 하나를 처리한다. 공고별 잠금으로 한 번에 한 명만 넣는다(S3-65). 판 충돌이면 다시 읽고 재시도한다."""
    for _ in range(3):
        try:
            with conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"rank:{posting}",))
                req = conn.execute("SELECT request_id, application_id FROM rank_request WHERE posting_code=%s AND status='pending' ORDER BY request_id LIMIT 1 FOR UPDATE SKIP LOCKED",
                                   (posting,)).fetchone()
                if req is None:
                    return None
                try:
                    out = insert_one(conn, posting, req[1], meta)
                    conn.execute("UPDATE rank_request SET status='done', done_at=now() WHERE request_id=%s", (req[0],))
                except (router.AuthError, router.LeakError):
                    raise
                return {"request_id": req[0], "application_id": req[1], **out}
        except psycopg.errors.UniqueViolation:
            continue                                                                  # 판 번호 충돌: 다시 읽고 재시도
    return None


def run_pending(conn: psycopg.Connection, posting: str, meta: dict | None = None) -> int:
    n = 0
    while process_next(conn, posting, meta) is not None:
        n += 1
    return n


def finalize(conn: psycopg.Connection, posting: str, meta: dict | None = None) -> dict:
    """확정 패스(S3-66): 상위 6명의 인접 쌍(1-2 … 5-6)을 다시 비교해 바뀌면 자리를 바꾼다. 바뀐 것이 없어도 확정 판을 남긴다."""
    meta = meta or {}
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"rank:{posting}",))
        version, order = current_ranking(conn, posting)
        top, max_comps = settings()["s3"]["final_top"], settings()["s3"]["final_max_comparisons"]   # S3-66(R8)
        reports = {a: _report(conn, a) for a, _ in order[:top]}
        comps, swaps = 0, 0
        for i in range(min(top, len(order)) - 1):
            if comps >= max_comps:
                break
            upper, lower = order[i], order[i + 1]
            lower_wins, how = compare(conn, posting, reports[lower[0]], reports[upper[0]], "final", meta)
            comps += 1
            if lower_wins and how == "llm":                                          # 점수 순 대체(엇갈림·실패)는 순서를 바꾸지 않는다
                order[i], order[i + 1] = lower, upper
                swaps += 1
        _write(conn, posting, version + 1, "final", None, comps, order)
    return {"comparisons": comps, "swaps": swaps, "n": len(order)}

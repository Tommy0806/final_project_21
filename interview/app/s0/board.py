"""ADM-040 1차 서류 결정 화면의 데이터(S0-40~47). 기본 화면에는 요건 ID·수치가 없다. 상세(detail)에만 요건 ID, 검색 순위, 재정렬 점수가 있다(S0-41).
정렬은 지원 번호순뿐이다. 참고 점수순 정렬은 없다(S0-43). 화면은 결정 표만 읽고, 결정은 그래프가 쌓는다(R2·R10)."""
from __future__ import annotations

import json

import psycopg

from app.s0 import common

CONCL = {"recommend": "추천", "not_recommend": "비추천", "hold": "빈칸", None: "빈칸"}
WARN = "회사 문서 표현을 베끼면 높게 나올 수 있음"


def _j(v):
    return v if isinstance(v, (dict, list)) else json.loads(v or "null")


def board(conn: psycopg.Connection, posting_code: str) -> dict:
    p = conn.execute("""SELECT posting_code,title,public_title,career_levels,screen_start_at,screen_due_at,corpus_version,coalesce(hrq_doc,'HRQ-'||job_family||'-'||topic)
                        FROM job_postings WHERE posting_code=%s""", (posting_code,)).fetchone()
    code, title, public_title, levels, start, due, _cv, hrq = p
    now = conn.execute("SELECT now()").fetchone()[0]
    state = "before" if (start is None or now < start) else ("closed" if due is not None and now >= due else "open")
    rows = conn.execute(
        """SELECT a.application_id, a.status, pii.name,
                  (SELECT e.evaluation_id FROM screening_evaluations e WHERE e.application_id=a.application_id ORDER BY e.evaluation_id DESC LIMIT 1) AS eid
           FROM applications a LEFT JOIN candidate_pii pii USING(candidate_id)
           WHERE a.posting_code=%s AND a.purged_at IS NULL AND a.withdrawn_at IS NULL
             AND (a.status IN('submitted','screen_passed','screen_rejected')
                  OR EXISTS(SELECT 1 FROM screening_evaluations e WHERE e.application_id=a.application_id)
                  OR EXISTS(SELECT 1 FROM screening_decisions d WHERE d.application_id=a.application_id))
           ORDER BY a.application_id""", (posting_code,)).fetchall()
    items, counts = [], {"pass": 0, "fail": 0, "hold": 0, "undecided": 0}
    for aid, status, name, eid in rows:
        dec = conn.execute("""SELECT decision, reason FROM screening_decisions WHERE application_id=%s AND actor IS NULL ORDER BY decided_at DESC, decision_id DESC LIMIT 1""", (aid,)).fetchone()
        final = conn.execute("SELECT decision FROM screening_decisions WHERE application_id=%s AND actor IS NOT NULL ORDER BY decision_id DESC LIMIT 1", (aid,)).fetchone()
        decision = (final[0] if final else (dec[0] if dec else None))
        counts[decision if decision in ("pass", "fail", "hold") else "undecided"] += 1
        item = {"application_id": aid, "name": name or "(삭제됨)", "decision": dec[0] if dec else None, "reason": dec[1] if dec else None,
                "final": final[0] if final else None, "status": status, "conclusion": None, "ai_label": "평가 전", "evidence": [], "notes": [], "detail": None, "failed": False}
        notes = [r[0] for r in conn.execute("SELECT note FROM screening_filters WHERE application_id=%s AND note IS NOT NULL", (aid,)).fetchall()]
        sparse = conn.execute("SELECT sparse FROM screening_filters WHERE application_id=%s AND rule='sparse_check'", (aid,)).fetchone()
        if sparse and sparse[0]:
            notes.append("기재 부족")
        item["notes"] = notes
        if eid:
            ev = conn.execute("SELECT status, conclusion, conclusion_reason, dept_opinion, opinion, issues, fallbacks FROM screening_evaluations WHERE evaluation_id=%s", (eid,)).fetchone()
            if ev[0] == "failed":
                item.update({"failed": True, "ai_label": "자동 정리 실패", "evidence": [], "notes": item["notes"]})
            else:
                op = _j(ev[4]) or {}
                labs = conn.execute("SELECT requirement_id,requirement,label,candidate_quote,reason,chunk_id FROM screening_labels WHERE evaluation_id=%s ORDER BY requirement_id", (eid,)).fetchall()
                title_of = {r["id"]: r["title"] for r in common.requirements(conn, hrq, "시니어", True)}
                item.update({"conclusion": ev[1], "ai_label": CONCL[ev[1]], "conclusion_reason": ev[2],
                             "evidence": [{"requirement": title_of.get(l[0], l[1])[:40], "label": l[2], "quote": l[3]} for l in labs if l[3] or l[2] in ("근거 없음", "부족")][:3],
                             "overall_opinion": ev[3], "project_fit": (op.get("project_fit") or {}).get("summary"),
                             "award_cert": [{"item": a.get("item"), "opinion": a.get("opinion")} for a in op.get("award_cert_opinion") or []],
                             "issues": ev[5], "fallbacks": ev[6]})
                item["detail"] = {"labels": [{"requirement_id": l[0], "label": l[2], "quote": l[3], "reason": l[4], "chunk_id": l[5]} for l in labs], "rerank_warning": WARN,
                                  "evidence": [{"query_kind": r[0], "chunk_id": r[1], "bm25_rank": r[2], "vec_rank": r[3], "rrf_score": r[4], "rerank_score": r[5]} for r in conn.execute(
                                      "SELECT query_kind,chunk_id,bm25_rank,vec_rank,rrf_score,rerank_score FROM resume_evidence WHERE application_id=%s AND chunk_id IS NOT NULL ORDER BY evidence_id", (aid,)).fetchall()]}
        items.append(item)
    return {"posting": code, "title": title, "levels": list(levels), "state": state, "start_at": start.isoformat() if start else None, "due_at": due.isoformat() if due else None,
            "counts": counts, "items": items, "criteria": _criteria(conn, hrq, list(levels)), "read_only": state == "closed"}


def _criteria(conn: psycopg.Connection, hrq: str, levels: list[str]) -> list[dict]:
    """평가 기준: 그 공고의 요건. 지원자 레벨의 필수 요건을 강조하고 다른 레벨 요건은 흐리게(S0-45)."""
    out = []
    for lv in common.LEVELS:
        for r in common.requirements(conn, hrq, lv, True):
            out.append({"level": lv, "kind": r["kind"], "title": r["title"], "text": r["text"], "emphasis": lv in levels and r["kind"] == "required"})
    return out

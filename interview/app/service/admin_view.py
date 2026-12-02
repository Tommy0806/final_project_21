"""관리자 화면 ADM-033(평가 결과 ② 화상 면접)용 읽기 뷰. 화면은 DB 의 기록만 읽는다(LG-17: 체크포인트를 읽지 않는다).
- 감독 로그·답변 출처·수정률·감정은 평가 입력이 아니다. 보고서의 "참고" 칸에만 보인다(R6).
- 검색 수치·근거 문서 ID·고치기 전 문장은 "상세"에만 둔다(UI-279c)."""
from __future__ import annotations

import json
import re

import psycopg
import psycopg.rows

from app.s2 import affect as affect_mod
from app.settings import settings

KIND_LABEL = {"q1": "이력서 확인", "q2": "인재상", "main": "본 질문", "retry": "재질문", "tail1": "꼬리 1", "tail2": "꼬리 2", "supp": "보충 질문"}
DEDUCT = re.compile(r"(회사|사내).{0,12}(조치|사례|수치|후속|방식).{0,14}(다루지|말하지|언급하지|없)")


def _parse(v):
    if v is None or isinstance(v, (list, dict)):
        return v
    return json.loads(v)


def _flags(row: dict) -> list[str]:
    out = []
    meta = row["meta"] or {}
    chk = row["checks"] or {}
    if meta.get("near_line"):
        out.append("기준선 근처")
    bad = 0
    ans = row["answer"] or ""
    for s in _parse(row.get("strength")) or []:
        q = (s.get("quote") or "").strip()
        if q and re.sub(r"\s+", "", q) not in re.sub(r"\s+", "", ans):
            bad += 1
    if bad:
        out.append(f"인용 확인 실패 {bad}")
    dd = (chk.get("dedup") or {})
    if chk.get("safe_frame") or chk.get("fixed") or chk.get("shortened") or dd.get("attempts") or chk.get("forbid_masked"):
        out.append("질문 고쳐 씀")
    if DEDUCT.search(" ".join(w.get("point", "") for w in _parse(row.get("weakness")) or [])):
        out.append("회사 기준 감점 표현")
    if meta.get("depth_capped"):
        out.append("반복 답변")
    if meta.get("unevaluated"):
        out.append("미평가")
    return out


CARD_SIGNAL_NOTE = "점수·AI 추천에 반영되지 않음"


def card_signals(rows: list[dict]) -> dict:
    """UI-275(N35·N51): 기술 카드의 '좋은 답변의 신호'에 닿은 답변. 화면 표시 전용이다(R6): 점수·judge·순위 입력에 넣지 않는다.
    기록은 면접 중 코드가 인용을 답변 원문에서 확인한 것만(turn.meta.card_hit, toolbox._card_hit)."""
    items = []
    for r in rows:
        hit = (r["meta"] or {}).get("card_hit")
        if hit:
            items.append({"item": r["item"], "kind": KIND_LABEL.get(r["kind"], r["kind"]), "topic": r["topic"],
                          "card_doc": hit.get("card_doc"), "quote": hit.get("quote")})
    return {"items": items, "note": CARD_SIGNAL_NOTE}


def interview_result(conn: psycopg.Connection, application_id: int) -> dict:
    sess = conn.execute("""SELECT session_id,status,start_band,band_source,graph_version,corpus_version,settings FROM interview_session
                           WHERE application_id=%s ORDER BY session_id DESC LIMIT 1""", (application_id,)).fetchone()
    if not sess:
        return {"started": False, "message": "화상 면접을 아직 보지 않았습니다"}
    sid, status, start_band, band_source, gv, cv, stg = sess
    cur = conn.cursor(row_factory=psycopg.rows.dict_row)
    rows = cur.execute(
        """SELECT t.item,t.kind,t.track,t.topic,t.band,t.depth,t.question,t.answer,t.answer_status,t.min_tier,t.jdc_id,t.fallback,
                  t.checks,t.meta,t.supp_of,t.retry_of,t.replay_used,t.answer_source,e.scores,e.total,e.strength,e.weakness,e.comment,
                  e.ce_answer_relevance AS ce, e.card_signal_met
           FROM interview_turn t LEFT JOIN interview_eval e ON e.session_id=t.session_id AND e.item=t.item
           WHERE t.session_id=%s ORDER BY t.item""", (sid,)).fetchall()
    res = cur.execute("SELECT tech_score,provisional,provisional_reason,score_rows,report FROM interview_result WHERE session_id=%s", (sid,)).fetchone()
    s = settings()["s2"]
    tech = [r for r in rows if r["track"] == "tech" and r["kind"] != "supp"]
    topics: dict[str, list] = {}
    for r in tech:
        topics.setdefault(r["topic"] or "-", []).append(r)
    last_band = tech[-1]["band"] if tech else start_band
    no_answer = sum(1 for r in rows if (r["meta"] or {}).get("no_answer"))
    unevaluated = sum(1 for r in rows if (r["meta"] or {}).get("unevaluated"))
    supp = sum(1 for r in rows if r["kind"] == "supp")
    score = float(res["tech_score"]) if res and res["tech_score"] is not None else None
    cards = {
        "tech_score": score, "provisional": bool(res and res["provisional"]),
        "recommend": {"threshold": s["pass_score"], "met": None if score is None else score >= s["pass_score"],
                      "diff": None if score is None else round(score - s["pass_score"], 1)},
        "topics": len(topics), "max_depth": max((r["depth"] or 0 for r in tech), default=0),
        "band_from": start_band, "band_to": last_band, "no_answer": no_answer, "unevaluated": unevaluated, "supp": supp,
        "topic_chain": {k: [r["kind"] for r in v] for k, v in topics.items()},
    }
    def box(r):
        sc = r["meta"].get("score") if r["meta"] else None
        tone = None if sc is None else ("high" if sc >= s["pass_score"] else "mid" if sc >= s["fail_score"] else "low")
        return {"item": r["item"], "kind": KIND_LABEL.get(r["kind"], r["kind"]), "band": r["band"], "score": sc, "tone": tone}
    flow = []
    for tp, rs in topics.items():
        boxes = [box(r) for r in rs]
        last = rs[-1]
        depth_unmeasured = (last["kind"] in ("main", "retry", "tail1") and (last["meta"] or {}).get("score", 0) >= s["pass_score"]
                            and rs[-1]["item"] == tech[-1]["item"])
        flow.append({"topic": tp, "boxes": boxes, "depth_unmeasured": bool(depth_unmeasured)})
    table = []
    for r in rows:
        if r["kind"] == "supp":
            continue
        meta = r["meta"] or {}
        table.append({"item": r["item"], "kind": KIND_LABEL.get(r["kind"], r["kind"]), "track": r["track"], "topic": r["topic"], "band": r["band"],
                      "question": r["question"], "score": meta.get("score"), "scores": _parse(r["scores"]),
                      "route": "사내" if r["min_tier"] in (1, 2) else "외부", "flags": _flags(r)})
    # 참고 칸(UI-274): 평가 입력이 아니다. 감독 로그·본인 확인·답변 출처·다시 듣기. 동의가 없으면 "동의 없음"으로 보인다(R6)
    proctor = dict(conn.execute("SELECT kind, count(*) FROM proctor_events WHERE application_id=%s AND phase='interview' GROUP BY kind",
                                (application_id,)).fetchall())
    consents = dict(conn.execute("SELECT kind, agreed FROM applicant_consents WHERE application_id=%s", (application_id,)).fetchall())
    src = {"voice": 0, "text": 0}
    for r in rows:
        if r["answer_source"] in src:
            src[r["answer_source"]] += 1
    reference = {
        "proctor": {k: int(proctor.get(k, 0)) for k in ("no_face", "multi_face", "identity_mismatch", "tab_hidden")},
        "identity": (stg or {}).get("identity"), "consents": {k: bool(consents.get(k)) for k in ("external_ai", "biometric", "affect")},
        "answer_sources": src, "replay_used": sum(1 for r in rows if r["replay_used"]), "affect": affect_mod.display(conn, sid),
        "note": "표정 기반 참고 수치와 감독 기록은 평가에 반영되지 않습니다",
        "card_signals": card_signals(rows),
    }
    report = (res or {}).get("report") if res else None
    return {"started": True, "status": status, "graph_version": gv, "cards": cards, "flow": flow, "table": table, "reference": reference,
            "summary": report,
            "experience": {"identity": (stg or {}).get("identity"), "font_scale": (stg or {}).get("font_scale")}}


def turn_detail(conn: psycopg.Connection, application_id: int, item: int, *, include_detail: bool = False) -> dict | None:
    cur = conn.cursor(row_factory=psycopg.rows.dict_row)
    sid = conn.execute("SELECT session_id FROM interview_session WHERE application_id=%s ORDER BY session_id DESC LIMIT 1",
                       (application_id,)).fetchone()
    if not sid:
        return None
    r = cur.execute(
        """SELECT t.*, e.scores,e.total,e.strength,e.weakness,e.comment,e.ce_answer_relevance AS ce FROM interview_turn t
           LEFT JOIN interview_eval e ON e.session_id=t.session_id AND e.item=t.item WHERE t.session_id=%s AND t.item=%s""",
        (sid[0], item)).fetchone()
    if not r:
        return None
    meta = r["meta"] or {}
    out = {"item": item, "kind": KIND_LABEL.get(r["kind"], r["kind"]), "track": r["track"], "topic": r["topic"], "band": r["band"],
           "situation": meta.get("situation"), "question": r["question"], "answer": r["answer"], "answer_status": r["answer_status"],
           "score": meta.get("score"), "scores": _parse(r["scores"]), "strengths": _parse(r["strength"]) or [],
           "weaknesses": _parse(r["weakness"]) or [], "comment": r["comment"], "opinion": meta.get("opinion"),
           "jdc_id": r["jdc_id"], "card": meta.get("card_doc"), "flags": _flags(r)}
    if include_detail:      # "상세": 근거 문서, 검색 순위, 관련성
        ev = cur.execute("SELECT chunk_id, rrf_rank, filter_ok FROM interview_evidence WHERE session_id=%s AND item=%s ORDER BY ord",
                         (sid[0], item)).fetchall()
        out["detail"] = {"evidence": ev, "ce": r["ce"], "overlap": meta.get("overlap"), "checks": r["checks"], "timing": meta.get("timing"),
                         "answer_source": r["answer_source"], "replay_used": r["replay_used"]}
    return out

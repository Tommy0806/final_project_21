"""S3 load(S3-10·11): 지원 건 하나의 기록을 DB 에서만 읽는다. 검색(RAG)은 하지 않는다(S3-01). 점수·깊이를 다시 계산하지 않는다.
- 빠진 단계(코딩·1차 서류 등)는 멈추지 않고 '없음'으로 flags 에 적는다(S3-11).
- 화상 판과 코퍼스 판이 다르면 멈춘다(EVIDENCE_OTHER_VERSION).
- 가림(R5): 이름·연락처는 가리고, 금지 낱말은 코드가 '해당 시스템'으로 바꾼다. 꼬리(tier 1·2) 문항은 금지어가 하나라도 있으면 글 전체를 빼고 점수만 남긴다(S3-13).
- 감독 이벤트·감정·답변 출처·수정률·카드 판정·개정 번호는 이 안에 들어오지 않는다(S3-14, R6)."""
from __future__ import annotations

import json

import psycopg

from app.llm.mask import find_forbidden, mask_forbidden, mask_pii, pii_terms
from app.s0 import common as s0_common
from app.settings import settings


class EvidenceOtherVersion(RuntimeError):
    """화상 세션의 코퍼스 판과 공고의 판이 다르다(S3-10). 멈추고 운영자에게 알린다."""


def _json(v):
    return json.loads(v) if isinstance(v, str) else (v or [])


def forbid_words(conn: psycopg.Connection) -> list[str]:
    rows = conn.execute("SELECT DISTINCT unnest(c.forbid) FROM doc_chunks c JOIN company_docs d USING(doc_id) WHERE d.tier IN (1,2)").fetchall()
    return sorted({r[0] for r in rows if r[0]})


def talent_items(conn: psycopg.Connection, corpus_version: str) -> list[dict]:
    """TAL-02 항목·행동 지표(문서 ID 키 조회, 검색 아님)."""
    rows = conn.execute("SELECT chunk_id, sec, heading, chunk_text FROM doc_chunks WHERE doc_id='TAL-02' ORDER BY ord").fetchall()
    return [{"id": r[1], "name": r[2].replace(r[1], "").strip(), "text": r[3]} for r in rows]


def algo_keys(conn: psycopg.Connection) -> list[str]:
    return sorted({r[0] for r in conn.execute("SELECT DISTINCT algo FROM doc_chunks WHERE algo IS NOT NULL").fetchall()})


def load(conn: psycopg.Connection, application_id: int) -> dict:
    app = conn.execute(
        """SELECT a.posting_code, p.corpus_version, a.candidate_id, a.status FROM applications a
           JOIN job_postings p USING(posting_code) WHERE a.application_id=%s""", (application_id,)).fetchone()
    posting, corpus_version, cand, status = app
    flags: list[str] = []
    sess = conn.execute(
        """SELECT session_id, corpus_version, graph_version FROM interview_session WHERE application_id=%s AND status='finished'
           ORDER BY session_id DESC LIMIT 1""", (application_id,)).fetchone()
    if sess is None:
        raise LookupError("화상 면접 기록이 없다")
    sid, sess_version, graph_version = sess
    if sess_version != corpus_version:
        raise EvidenceOtherVersion(f"화상 판 {sess_version} ≠ 공고 판 {corpus_version}")

    pii_row = conn.execute("SELECT name,email,phone,address,github_url FROM candidate_pii WHERE candidate_id=%s", (cand,)).fetchone()
    terms = pii_terms(dict(zip(["name", "email", "phone", "address", "github_url"], pii_row)) if pii_row else None)
    forbid = forbid_words(conn)
    pts = settings()["s3"]["report_points"]

    def clean(t: str | None) -> str:
        return mask_forbidden(mask_pii(t or "", terms), forbid)

    # 화상 문항
    turns, excluded = [], []
    rows = conn.execute(
        """SELECT t.item,t.kind,t.track,t.min_tier,t.band,t.depth,t.topic,t.question,t.answer,t.answer_status,t.meta,
                  e.strength,e.weakness,e.opinion
           FROM interview_turn t LEFT JOIN interview_eval e ON e.session_id=t.session_id AND e.item=t.item
           WHERE t.session_id=%s AND t.kind<>'supp' ORDER BY t.item""", (sid,)).fetchall()
    for item, kind, track, tier, band, depth, topic, q, ans, a_status, meta, st, wk, op in rows:
        meta = meta if isinstance(meta, dict) else json.loads(meta or "{}")
        d = {"id": f"{sid}:{item}", "item": item, "kind": kind, "track": track, "tier": tier, "band": band, "depth": depth, "topic": topic,
             "score": meta.get("score"), "no_answer": a_status != "ok" or not (ans or "").strip(), "text_included": True}
        # 상황 카드·강점·약점·의견도 방어 검사(꼬리 카드, R4). 11-22: 앞의 주석이 강점 뒤 항목을 가려 검사가 빠졌던 것을 고침
        raw_texts = ([q or "", ans or "", meta.get("situation") or ""] + [x.get("point", "") for x in _json(st)]
                     + [x.get("point", "") for x in _json(wk)] + [op or ""])
        if tier in (1, 2) and any(find_forbidden(t, forbid) for t in raw_texts):
            d["text_included"] = False                                      # 방어 검사 실패: 점수·주제·깊이만 넘긴다(S3-13)
            excluded.append(f"꼬리 {item}번: 기밀 포함으로 제외")
        else:
            d.update({"question": clean(q), "situation": clean(meta.get("situation")), "answer": clean(ans), "opinion": clean(op),
                      "strengths": [clean(x.get("point")) for x in _json(st)][:pts], "weaknesses": [clean(x.get("point")) for x in _json(wk)][:pts]})
        turns.append(d)
    if excluded:
        flags += excluded
    res = conn.execute("SELECT tech_score, provisional, recommendation FROM interview_result WHERE session_id=%s", (sid,)).fetchone()
    if res is None:
        flags.append("interview_result_missing")
    if not conn.execute("SELECT 1 FROM interview_context_eval WHERE session_id=%s LIMIT 1", (sid,)).fetchone():
        flags.append("context_eval_missing")

    # 이력서 기술·합격 뒤 기록(handoff)
    resume = {"id": None}
    try:
        t = s0_common.resume_tech_for_judge(conn, application_id)            # S0-53: 가린 글로 돌려주는 이력서 입력 함수
        resume = {"id": t["resume_id"], "보유기술": clean(t["보유기술"]), "기술수행경험": clean(t["기술수행경험"])}
        r2 = conn.execute("SELECT extracted FROM resumes WHERE application_id=%s ORDER BY revision DESC LIMIT 1", (application_id,)).fetchone()
        ess = ((r2[0] if isinstance(r2[0], dict) else json.loads(r2[0])).get("essays") or {})
        resume.update({"입사후포부": clean(ess.get("입사후포부")), "성격장단점": clean(ess.get("성격장단점"))})
    except LookupError:
        flags.append("resume_missing")
    ho = conn.execute("SELECT weak_value, check_in_list FROM handoff WHERE application_id=%s", (application_id,)).fetchone()
    handoff = {"결핍 가치": ho[0], "확인 목록": [clean(x) for x in _json(ho[1])]} if ho else None
    if ho is None:
        flags.append("handoff_missing")

    # 코딩(S1 구현 전에는 없을 수 있다)
    cr = conn.execute(
        """SELECT cs.session_id, cr.q3_scaled, cr.q3_grade, cr.weakness_summary, cr.interview_band FROM coding_result cr
           JOIN coding_session cs USING(session_id) WHERE cs.application_id=%s ORDER BY cr.created_at DESC LIMIT 1""", (application_id,)).fetchone()
    if cr is None:
        coding = None
        flags.append("coding_missing")
    else:
        coding = {"id": str(cr[0]), "q3_scaled": float(cr[1]) if cr[1] is not None else None, "q3_grade": cr[2],
                  "weakness_summary": cr[3], "interview_band": cr[4]}
        if cr[1] is None:
            flags.append("coding_score_missing")
    sc = conn.execute("""SELECT e.conclusion, e.dept_opinion, e.status,
                             (SELECT d.decision FROM screening_decisions d WHERE d.application_id=e.application_id AND d.actor IS NULL ORDER BY d.decided_at DESC, d.decision_id DESC LIMIT 1)
                      FROM screening_evaluations e WHERE e.application_id=%s ORDER BY e.evaluation_id DESC LIMIT 1""", (application_id,)).fetchone()
    screening = None
    if sc is None:
        flags.append("screening_missing")                                   # 1차 평가 기록이 없으면 '없음'으로 기록한다(S3-11)
    else:
        screening = {"결론": {"recommend": "추천", "not_recommend": "비추천", "hold": "보류", None: "없음"}[sc[0]], "종합 의견": clean(sc[1]) if sc[1] else None,
                     "담당자 1차 결정": {"pass": "합격", "fail": "불합격", "hold": "보류", None: "없음"}[sc[3]]}

    gate = bool(conn.execute("SELECT gate_pass(%s,%s)", (application_id, sid)).fetchone()[0])
    return {"application_id": application_id, "posting_code": posting, "session_id": sid, "graph_version": graph_version,
            "corpus_version": corpus_version, "terms": terms, "forbid": forbid, "turns": turns, "resume": resume, "handoff": handoff,
            "screening": screening, "coding": coding, "result": {"tech_score": float(res[0]) if res and res[0] is not None else None,
                                         "provisional": bool(res[1]) if res else None, "s2_recommendation": res[2] if res else None},
            "talent": talent_items(conn, corpus_version), "algo_keys": algo_keys(conn), "gate_pass": gate, "flags": flags}


def valid_ref_ids(ctx: dict) -> dict[str, set[str]]:
    """V2: 이 지원 건의 기록 id."""
    return {"turn": {t["id"] for t in ctx["turns"]}, "resume": {ctx["resume"]["id"]} - {None},
            "coding": {ctx["coding"]["id"]} if ctx["coding"] else set(), "handoff": {str(ctx["application_id"])} if ctx["handoff"] else set()}


def judge_facts(ctx: dict) -> dict:
    """judge 입력 사실. 감독·감정·출처·수정률·카드는 넣지 않는다. 점수는 숫자로만 넣는다(글에서 인용하지 못하게 프롬프트가 막는다)."""
    turns = []
    for t in ctx["turns"]:
        d = {"id": t["id"], "번호": t["item"], "종류": t["kind"], "트랙": t["track"], "주제": t["topic"], "난이도": t["band"], "깊이": t["depth"], "점수": t["score"]}
        if t["no_answer"]:
            d["무응답"] = True
        if t["text_included"]:
            d.update({k: t[k] for k in ("question", "situation", "answer", "opinion", "strengths", "weaknesses") if t.get(k)})
        else:
            d["제외"] = "기밀 포함으로 글 제외(점수·주제·깊이만)"
        turns.append(d)
    return {"화상 문항": turns,
            "1차 서류": ctx.get("screening"),
            "이력서": ctx["resume"] if ctx["resume"].get("id") else None,
            "합격 뒤 기록(handoff)": ctx["handoff"],
            "코딩": ({"id": ctx["coding"]["id"], "3번 점수": ctx["coding"]["q3_scaled"], "약점 요약": ctx["coding"]["weakness_summary"]} if ctx["coding"] else None),
            "화상 기술 점수": ctx["result"]["tech_score"], "S2 추천": ctx["result"]["s2_recommendation"],
            "점수 기준 충족(gate_pass)": ctx["gate_pass"],
            "인재상(TAL-02)": [{"talent_id": x["id"], "이름": x["name"], "행동 지표": x["text"]} for x in ctx["talent"]],
            "허용 algo_types": ctx["algo_keys"], "없는 입력": [f for f in ctx["flags"] if f.endswith("_missing")]}

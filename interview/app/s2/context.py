"""S2 입력 모으기와 세션 만들기. 노드는 시작할 때 RDB 에서 다시 읽는다(LG-11).
화상이 넘겨받는 것: coding_result.interview_band · weakness_summary, handoff (07a 2.5, 3.3)."""
from __future__ import annotations

import json

import psycopg

from app.s0 import common
from app.s2.toolbox import Run
from app.settings import settings

GRAPH_VERSION_AGENT = "s2-agent-1"
GRAPH_VERSION_RULE = "s2-rule-1"


def _flatten(extracted: dict) -> list[dict]:
    """이력서 확정값(v0.3) → 경험 단위(경험 ID 가 붙은 글). 경력의 수행 직무와 프로젝트(동기·역할·과정과 성과)."""
    out, n = [], 0
    for c in extracted.get("careers") or []:
        n += 1
        duty = c.get("duty_detail") or c.get("duty") or c.get("duties") or c.get("summary_line") or c.get("role") or ""
        out.append({"id": f"E{n}", "text": f"[경력] {duty}".strip()})
    for p in extracted.get("projects") or []:
        n += 1
        parts = [p.get("title") or p.get("name") or "", p.get("role") or "",
                 p.get("process_result") or p.get("process") or p.get("result") or p.get("summary") or ""]
        out.append({"id": f"E{n}", "text": "[프로젝트] " + " / ".join(x for x in parts if x)})
    return [e for e in out if len(e["text"]) > 8]


def band_from_coding(value: str | None) -> tuple[str, str]:
    """IV-22: 화상은 변환하지 않는다. 없으면 '중'. 상·중·하가 아니면 멈춘다."""
    if value is None:
        return "중", "default"
    if value not in ("하", "중", "상"):
        raise ValueError(f"interview_band 값이 잘못됐다: {value!r}")
    return value, "coding"


def build_ctx(conn: psycopg.Connection, application_id: int) -> dict:
    a = conn.execute(
        """SELECT p.job_family, p.career_levels, p.topic, p.corpus_version, p.title, a.candidate_id, a.is_test
           FROM applications a JOIN job_postings p ON p.posting_code=a.posting_code WHERE a.application_id=%s""",
        (application_id,)).fetchone()
    dept, levels, topic, corpus_version, title, cand_id, is_test = a
    extracted = (conn.execute("SELECT extracted FROM resumes WHERE application_id=%s ORDER BY revision DESC LIMIT 1",
                              (application_id,)).fetchone() or [{}])[0]
    if isinstance(extracted, str):
        extracted = json.loads(extracted)
    blind = common.blind_for(conn, application_id, extracted)   # 이름·연락처 + 학교·회사(NF-21, S0 와 같은 가림 도구)
    pii = blind.terms
    exps = _flatten(extracted or {})
    cr = conn.execute(
        """SELECT cr.interview_band, cr.weakness_summary, cr.band_source FROM coding_result cr
           JOIN coding_session cs ON cs.session_id=cr.session_id WHERE cs.application_id=%s ORDER BY cr.created_at DESC LIMIT 1""",
        (application_id,)).fetchone()
    band, band_source = band_from_coding(cr[0] if cr else None)
    weakness = ""
    if cr and cr[1]:
        weakness = cr[1] if isinstance(cr[1], str) else json.dumps(cr[1], ensure_ascii=False)
    ho = conn.execute("SELECT check_in_list, weak_value, weak_basis, hyde_doc FROM handoff WHERE application_id=%s",
                      (application_id,)).fetchone()
    check_in = list(ho[0]) if ho and ho[0] else []
    resume_text = "\n".join(e["text"] for e in exps)

    jd = conn.execute("SELECT sec, heading FROM doc_chunks WHERE doc_id=%s ORDER BY ord", (f"CRT-JDC-{dept}",)).fetchall()
    jd_list = "\n".join(f"{s} {h.replace(s, '').strip()}" for s, h in jd) or "(없음)"

    def main_query(run: Run) -> str:
        # 첫 본 질문(3번): weakness_summary, 없으면 이력서. 그 뒤: 이력서(답변 원문은 쓰지 않는다, IV-23)
        if not any(t.kind == "main" for t in run.turns) and weakness:
            return weakness
        return resume_text or weakness or "백엔드 개발 경험"

    def check_in_text() -> str:   # 외부 LLM 프롬프트에 들어간다: 가린 글만(R5)
        if check_in:
            return blind.mask("\n".join(f"- {x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)}" for x in check_in))
        return blind.mask(resume_text) or "(이력서 없음)"   # 비면 이력서 원문(검색 없음)

    wv = {"value": (ho[1] if ho and ho[1] else "협업과 주인의식"), "reason": (ho[2] if ho and ho[2] else "기본 질문"),
          "indicators": "- 맡은 일의 끝을 책임진다\n- 막힐 때 먼저 움직인다\n- 팀과 정보를 공유한다"}
    return {
        "dept": dept, "job": title, "level": (levels or ["신입"])[0], "topic": topic, "corpus_version": corpus_version,
        "pii": pii, "blind": blind, "band": band, "band_source": band_source, "is_test": is_test, "jd_list": jd_list,
        "main_query": main_query, "check_in_text": check_in_text, "weak_value": wv,
        "q1_source": "handoff" if check_in else "resume",
        "experience_text": lambda run: blind.mask("\n".join(f"[{e['id']}] {e['text']}" for e in exps[:settings()["s2"]["experience_units"]])) or "(없음)",
        "answer_chars": settings()["agent"]["answer_chars_to_agent"],
    }


def start_session(conn: psycopg.Connection, application_id: int, ctx: dict, *, agent: bool, consent_api: bool = True) -> Run:
    gv = GRAPH_VERSION_AGENT if agent else GRAPH_VERSION_RULE
    sid = conn.execute(
        """INSERT INTO interview_session(application_id,thread_id,graph_version,corpus_version,start_band,band_source,
             consent_api,q1_source,status,settings) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'running',%s) RETURNING session_id""",
        (application_id, str(application_id), gv, ctx["corpus_version"], ctx["band"], ctx["band_source"], consent_api,
         ctx["q1_source"], json.dumps({"font_scale": "normal"}))).fetchone()[0]
    return Run(session_id=sid, application_id=application_id, band_now=ctx["band"])

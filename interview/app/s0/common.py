"""S0 공통: 이력서 읽기·가리기와 회사 문서 직접 읽기(검색 아님, S0-18).
- 이름·학교·회사·연락처·주소·성별·나이는 가린다(R5, APP-14): 가림 낱말 목록은 규칙으로 읽은 값(candidate_pii, 학력·경력)에서 만든다.
- 평가는 지원자가 확정한 값(resumes.extracted)만 읽는다(APP-18). 개정 번호·수정 횟수·제출 시각은 읽지 않는다(APP-44, R6)."""
from __future__ import annotations

import json
import pathlib
import re

import psycopg

from app.llm.mask import mask_pii, pii_terms
from app.settings import settings

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
LEVELS = ["신입", "주니어", "시니어"]
NEG = re.compile(r"(경험(은|이)?\s*없|구현하지\s*않|기재\s*사항\s*없|해본\s*적이?\s*없|사용해\s*본\s*적이?\s*없|없습니다\.?$)")


class Blind:
    """한 지원자의 가림 도구. 외부로 나가는 글은 반드시 mask() 를 지난다."""

    def __init__(self, terms: list[str], schools: list[str], companies: list[str]):
        self.terms = terms
        self.schools = [s for s in schools if s and len(s) >= 2]
        self.companies = [c for c in dict.fromkeys(companies) if c and len(c) >= 2]

    def mask(self, text: str | None) -> str:
        t = text or ""
        for i, c in enumerate(self.companies, 1):
            t = t.replace(c, f"[회사{i}]")
        for s in sorted(self.schools, key=len, reverse=True):
            t = t.replace(s, "[학교]")
        return mask_pii(t, self.terms)

    def leaked(self, text: str) -> list[str]:
        """가린 글에 남은 가림 낱말(PII_IN_TEXT 검사). 원문은 로그에 남기지 않는다(APP-16)."""
        return [t for t in (self.terms + self.schools + self.companies) if t and t in text]


def blind_for(conn: psycopg.Connection, application_id: int, ex: dict | None) -> Blind:
    """지원 건 하나의 가림 도구(S0·S2 공통, NF-21). 인적사항(candidate_pii) + 이력서의 학교·회사 이름."""
    p = conn.execute("""SELECT pii.name,pii.email,pii.phone,pii.address,pii.github_url FROM applications a
                        JOIN candidate_pii pii USING(candidate_id) WHERE a.application_id=%s""", (application_id,)).fetchone()
    terms = pii_terms(dict(zip(["name", "email", "phone", "address", "github_url"], p)) if p else None)
    ex = ex or {}
    schools = [e.get("school") for e in ex.get("educations") or []]
    companies = [c.get("company") for c in ex.get("careers") or []]
    return Blind(terms, schools, companies)


def load_resume(conn: psycopg.Connection, application_id: int) -> tuple[dict, Blind]:
    row = conn.execute("SELECT extracted FROM resumes WHERE application_id=%s ORDER BY revision DESC LIMIT 1", (application_id,)).fetchone()
    if row is None:
        raise LookupError("이력서가 없다")
    ex = row[0] if isinstance(row[0], dict) else json.loads(row[0])
    return ex, blind_for(conn, application_id, ex)


def items(ex: dict, blind: Blind) -> list[dict]:
    """프롬프트·검색의 이력서 항목(가린 글). source_field 는 검색 단위 이름(07a 1.1)과 같다.
    입사후포부·성격 장단점은 1차에 쓰지 않는다. 학력은 넣지 않는다(학교명은 가림 낱말)."""
    out: list[dict] = []
    for i, c in enumerate(ex.get("careers") or []):
        duty = c.get("duty_detail") or c.get("summary_line") or ""
        text = f"{blind.mask(c.get('role') or '')} ({c.get('months', '')}개월) {blind.mask(duty)}".strip()
        out.append({"field": "career_duty", "ord": i, "label": "경력", "text": text})
    skills = [s for s in ex.get("skills") or [] if not s.get("is_empty")]
    if skills:
        out.append({"field": "skills", "ord": 0, "label": "보유기술",
                    "text": "\n".join(f"{blind.mask(s.get('field_raw'))}: {blind.mask(s.get('skill_text_raw'))} — {blind.mask(s.get('description'))}" for s in skills)})
    for i, p in enumerate(ex.get("projects") or []):
        parts = [f"제목: {p.get('title', '')}", f"동기: {p.get('motivation', '')}", f"개발환경: {p.get('env_raw', '')}", f"담당 역할: {p.get('role', '')}",
                 f"작업 과정과 성과: {p.get('process_result', '')}", f"느낀점: {p.get('reflection', '')}"]
        out.append({"field": "project", "ord": i, "label": f"프로젝트 {i + 1}", "text": blind.mask("\n".join(parts))})
    for key, field, label in (("지원동기", "motivation", "지원동기"), ("기술수행경험", "tech_experience", "기술수행경험")):
        v = (ex.get("essays") or {}).get(key)
        if v:
            out.append({"field": field, "ord": 0, "label": label, "text": blind.mask(v)})
    return out


def extras_text(ex: dict, blind: Blind) -> list[dict]:
    """검색 단위는 아니지만 프롬프트에 들어가는 항목(교육·자격증·수상)."""
    out = []
    for t in ex.get("trainings") or []:
        out.append({"label": "교육", "text": blind.mask(" ".join(str(v) for v in t.values() if v))})
    for c in ex.get("certs") or []:
        out.append({"label": "자격증", "text": blind.mask(f"{c.get('name', '')} ({c.get('issuer', '')})")})
    for a in ex.get("awards") or []:
        out.append({"label": "수상", "text": blind.mask(" ".join(str(v) for v in a.values() if v))})
    return out


def resume_block(ex: dict, blind: Blind) -> tuple[str, list[dict]]:
    its, ext = items(ex, blind), extras_text(ex, blind)
    lines = [f"[{i['label']}] {i['text']}" for i in its] + [f"[{e['label']}] {e['text']}" for e in ext]
    return "\n".join(lines), its + [{"field": "extra", "ord": n, "label": e["label"], "text": e["text"]} for n, e in enumerate(ext)]


# ------------------------------------------------------------------ 직접 읽는 문서(검색 아님)
def posting_info(conn: psycopg.Connection, application_id: int) -> dict:
    r = conn.execute("""SELECT p.posting_code,p.job_family,p.topic,p.career_levels,p.corpus_version,coalesce(p.hrq_doc,'HRQ-'||p.job_family||'-'||p.topic),p.title,p.public_title,p.required_langs
                        FROM applications a JOIN job_postings p USING(posting_code) WHERE a.application_id=%s""", (application_id,)).fetchone()
    return {"posting": r[0], "dept": r[1], "topic": r[2], "levels": list(r[3]), "corpus_version": r[4], "hrq_doc": r[5], "title": r[6], "public_title": r[7], "langs": list(r[8] or [])}


def chunk_text(conn: psycopg.Connection, chunk_id: str) -> str:
    r = conn.execute("SELECT chunk_text FROM doc_chunks WHERE chunk_id=%s", (chunk_id,)).fetchone()
    return r[0] if r else ""


def requirements(conn: psycopg.Connection, hrq_doc: str, level: str, include_preferred: bool) -> list[dict]:
    """HRQ 요건 항목(R1~): 구분(필수/우대)·레벨·요건. 지원자 레벨에 해당하는 것만(S0-09)."""
    out = []
    for cid, heading, text in conn.execute("SELECT chunk_id, heading, chunk_text FROM doc_chunks WHERE doc_id=%s ORDER BY ord", (hrq_doc,)).fetchall():
        m = re.match(rf"({re.escape(hrq_doc)}-R\d+)\s*(.*)", heading)
        if not m:
            continue
        kind = re.search(r"구분:\s*(\S+)", text)
        lv = re.search(r"레벨:\s*(.+)", text)
        req = re.search(r"요건:\s*(.+)", text, flags=re.S)
        kind_ = "preferred" if kind and "우대" in kind.group(1) else "required"
        levels = [x for x in re.split(r"[·,\s]+", lv.group(1).strip()) if x] if lv else LEVELS
        if level not in levels or (kind_ == "preferred" and not include_preferred):
            continue
        out.append({"id": m.group(1), "title": m.group(2).strip(), "kind": kind_, "text": (req.group(1).strip() if req else text), "chunk_id": cid})
    return out


def resume_tech_for_judge(conn: psycopg.Connection, application_id: int) -> dict:
    """S3 judge 가 읽는 이력서 입력(S0-53): 보유기술과 기술수행경험 원본 행을 가린 글로 돌려준다. 가리지 않은 글은 나가지 않는다."""
    ex, blind = load_resume(conn, application_id)
    r = conn.execute("SELECT resume_id FROM resumes WHERE application_id=%s ORDER BY revision DESC LIMIT 1", (application_id,)).fetchone()
    skills = "; ".join(f"{s.get('field_raw', '')}: {s.get('skill_text_raw', '')} ({s.get('description', '')})" for s in ex.get("skills") or [] if not s.get("is_empty"))
    return {"resume_id": str(r[0]), "보유기술": blind.mask(skills), "기술수행경험": blind.mask((ex.get("essays") or {}).get("기술수행경험"))}


def company_overview() -> str:
    p = ROOT / settings()["corpus"].get("extra_dir", "corpus_extra") / "00_프롬프트_회사개요.md"
    return p.read_text(encoding="utf-8") if p.exists() else ""

"""S3-24·UI-277: 이력서 대조 문구를 화면에서 원문으로 보인다(관리자 화면 전용, 읽기만).
- 근거 행(final_report_ref, src='resume')의 ref_id 가 가리키는 이력서 행(resumes.resume_id)의 원문에서 같은 위치를 찾는다.
- judge 가 본 글은 가린 글이다(이름·학교·회사·연락처 → [지원자 정보]·[학교]·[회사N]·[이메일]·[전화], 금지 낱말 → '해당 시스템').
  가린 자리를 원래 낱말로 거꾸로 바꾸지 않는다: 가린 자리는 '아무 글'로 두고 나머지 글이 같은 곳을 원문에서 찾아, 찾은 원문 구간을 그대로 보인다.
- 찾지 못하면 원문을 지어내지 않고 '찾지 못함'으로 보인다. 이 값은 화면 표시용이고 judge·점수·순위 입력이 아니다."""
from __future__ import annotations

import json
import re

import psycopg

from app.llm.mask import SAFE_WORD
from app.settings import settings

# 가린 자리 표시(app/s0/common.Blind.mask, app/llm/mask.mask_pii·mask_forbidden 이 쓰는 것)
_MASK = re.compile(r"\[(?:지원자 정보|이메일|전화|학교|회사\d+)\]|" + re.escape(SAFE_WORD))


def _gap() -> str:
    """가린 자리 하나가 덮을 수 있는 원문 길이(낱말·주소·이메일 한 개). 길이는 설정 s3.resume_gap_chars(R8)."""
    return r"(?:.{1,%d}?)" % int(settings()["s3"]["resume_gap_chars"])


def _edge() -> str:
    """인용 맨 앞·맨 뒤의 가린 자리: 붙은 낱말 하나. 길이는 설정 s3.resume_edge_chars(R8)."""
    return r"(?:\S{1,%d})" % int(settings()["s3"]["resume_edge_chars"])


def fields(extracted: dict) -> list[tuple[str, str]]:
    """judge 가 받은 이력서 칸(app/s3/load.py 와 같은 칸)의 원문. 보유기술은 S0-53 입력 함수와 같은 모양으로 잇는다."""
    skills = "; ".join(f"{s.get('field_raw', '')}: {s.get('skill_text_raw', '')} ({s.get('description', '')})"
                       for s in extracted.get("skills") or [] if not s.get("is_empty"))
    ess = extracted.get("essays") or {}
    out = [("보유기술", skills), ("기술수행경험", ess.get("기술수행경험") or ""), ("입사후포부", ess.get("입사후포부") or ""),
           ("성격장단점", ess.get("성격장단점") or "")]
    return [(k, v) for k, v in out if v]


def pattern(quote: str) -> re.Pattern | None:
    """가린 인용 → 원문을 찾는 정규식. 가린 자리는 빈 틈, 띄어쓰기는 한 칸 이상의 공백으로 본다.
    인용의 맨 앞·맨 뒤 가린 자리는 붙은 낱말 하나(_edge)로만 본다(앞 문장까지 끌어오지 않게)."""
    toks: list[tuple[str, str]] = []                                         # (kind, text): kind = text | mask
    pos = 0
    for m in _MASK.finditer(quote):
        if quote[pos:m.start()].strip():
            toks.append(("text", quote[pos:m.start()]))
        toks.append(("mask", m.group(0)))
        pos = m.end()
    if quote[pos:].strip():
        toks.append(("text", quote[pos:]))
    plain = sum(len(t.strip()) for k, t in toks if k == "text")
    if plain < settings()["s3"]["resume_min_plain_chars"]:                    # 가린 자리뿐인 인용은 위치를 정할 수 없다
        return None
    parts = []
    for i, (k, t) in enumerate(toks):
        if k == "text":
            parts.append(r"\s+".join(re.escape(w) for w in t.split()))
        else:
            parts.append(_edge() if i in (0, len(toks) - 1) else _gap())
    return re.compile(r"\s*".join(parts), re.S)


def locate(extracted: dict, quote: str) -> dict:
    """인용 하나의 원문 위치. 돌려주는 값: {found, field, original}. original 은 원문에서 잘라 낸 구간 그대로다."""
    pat = pattern(quote or "")
    if pat is None:
        return {"found": False, "field": None, "original": None}
    for name, text in fields(extracted):
        m = pat.search(text)
        if m:
            return {"found": True, "field": name, "original": text[m.start():m.end()]}
    return {"found": False, "field": None, "original": None}


def for_report(conn: psycopg.Connection, report_id: int) -> list[dict]:
    """보고서 하나의 이력서 근거마다 원문 위치. 항목 자리(section·ord·n)는 final_report_ref 의 것이다."""
    out = []
    cache: dict[str, dict | None] = {}
    for sec, ordn, n, ref_id, quote in conn.execute(
            """SELECT section, ord, n, ref_id, quote FROM final_report_ref WHERE report_id=%s AND src='resume' AND quote IS NOT NULL AND quote<>''
               ORDER BY section, ord, n""", (report_id,)).fetchall():
        if ref_id not in cache:
            row = conn.execute("SELECT extracted FROM resumes WHERE resume_id::text=%s", (str(ref_id),)).fetchone()
            cache[ref_id] = (row[0] if isinstance(row[0], dict) else json.loads(row[0])) if row and row[0] else None
        ex = cache[ref_id]
        loc = locate(ex, quote) if ex else {"found": False, "field": None, "original": None, "missing": True}
        out.append({"section": sec, "ord": ordn, "n": n, "ref_id": ref_id, **loc})
    return out

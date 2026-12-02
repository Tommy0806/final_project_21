"""S0 qualify(S0-06~08): 하드 필터는 SQL·규칙으로 판정하고 탈락시키지 않는다. 비고(note)만 남긴다. AI 결론의 근거로 쓰지 않는다.
- 필수 언어: 지원자의 연결된 표준 기술(skill_id) ⊇ 공고의 required 기술(required_langs 에서 만든 posting_skills 행). 아니면 "필수 요건 없음(언어)".
- 경력 구간: 관련(IT) 경력 개월(기간 겹침은 한 번만 센다)로 신입 0~23, 주니어 24~59, 시니어 60 이상. 못 정하면 "면접관 확인".
- 그 구간이 공고 레벨에 없으면 공고 레벨 중 가장 가까운 레벨로 평가하고 "공고 경력 범위와 다름" 비고를 남긴다."""
from __future__ import annotations

import datetime as dt
import json
import re

import psycopg

from app.s0.common import LEVELS
from app.settings import settings
from app.skills import link as skill_link


def band_of(months: int | None) -> str | None:
    """S0-07: 경계값 23·24·59·60."""
    if months is None:
        return None
    cut = settings()["s0"]["career_band_months"]                        # 경계값은 설정(R8)
    return "신입" if months <= cut["신입"] else ("주니어" if months <= cut["주니어"] else "시니어")


def _ym(s: str | None) -> int | None:
    if not s:
        return None
    m = re.match(r"(\d{4})-(\d{2})", str(s))
    return int(m.group(1)) * 12 + int(m.group(2)) - 1 if m else None


def career_months(careers: list[dict]) -> int | None:
    """관련(IT) 경력 개월. 기간이 겹치면 한 번만 센다. 계산할 수 없으면 None(면접관 확인)."""
    if not careers:
        return 0
    spans, extra = [], 0
    undetermined = False
    for c in careers:
        rel = c.get("is_relevant")
        if rel is None:
            undetermined = True
            continue
        if not rel:
            continue
        s, e = _ym(c.get("start_ym")), _ym(c.get("end_ym"))
        if s is not None and e is not None and e >= s:
            spans.append((s, e + 1))                                         # 시작·끝 달을 모두 센다(2025-06 ~ 2025-11 = 6개월)
        elif isinstance(c.get("months"), (int, float)):
            extra += int(c["months"])
        else:
            undetermined = True
    if undetermined and not spans and not extra:
        return None
    merged, total = [], 0
    for s, e in sorted(spans):
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    total = sum(e - s for s, e in merged) + extra
    return None if undetermined and total == 0 else total


def nearest_level(band: str, posting_levels: list[str]) -> str:
    if band in posting_levels:
        return band
    bi = LEVELS.index(band)
    return min(posting_levels, key=lambda l: abs(LEVELS.index(l) - bi))


def has_languages(conn: psycopg.Connection, application_id: int, posting_code: str, skills: list[dict]) -> tuple[bool, list[str], list[str]]:
    """S0-06: 지원자의 연결된 표준 기술(resume_skill_items.skill_id) ⊇ 공고의 required 기술(posting_skills.kind='required').
    글자 찾기가 아니라 skill_id 로 판정한다(지시서 2026-11-22 4절 7번). 연결은 평가가 읽는 지원서 JSON(resumes.extracted)으로 다시 쓴 뒤 읽는다.
    돌려주는 값: (통과, 빠진 언어, 필요한 언어). 우대 기술(kind='preferred')은 읽지 않는다(DOC-83)."""
    rid = skill_link.latest_resume_id(conn, application_id)
    have: set[int] = set()
    if rid is not None:
        skill_link.write_resume_skills(conn, rid, skills)
        have = skill_link.linked_skill_ids(conn, rid)
    req = conn.execute("""SELECT k.skill_id, k.name FROM posting_skills ps JOIN skills k USING(skill_id)
                          WHERE ps.posting_code=%s AND ps.kind='required' ORDER BY k.skill_id""", (posting_code,)).fetchall()
    missing = [n for sid, n in req if sid not in have]
    return (not missing), missing, [n for _, n in req]


def run(conn: psycopg.Connection, application_id: int, ex: dict, posting: dict) -> dict:
    """필터 결과를 screening_filters 에 쓰고 평가 레벨을 돌려준다. 탈락시키지 않는다."""
    months = career_months(ex.get("careers") or [])
    band = band_of(months)
    notes: list[str] = []
    lang_ok, missing, required = has_languages(conn, application_id, posting["posting"], ex.get("skills") or [])
    lang_note = "필수 요건 없음(언어)" if not lang_ok else None
    if band is None:
        level, band_note = posting["levels"][0] if len(posting["levels"]) == 1 else posting["levels"][0], "면접관 확인(미판정 경력)"
        eval_level = level
    else:
        eval_level = nearest_level(band, posting["levels"])
        band_note = "공고 경력 범위와 다름" if band not in posting["levels"] else None
    conn.execute("DELETE FROM screening_filters WHERE application_id=%s AND rule IN('required_lang','career_band')", (application_id,))
    conn.execute("INSERT INTO screening_filters(application_id,rule,passed,detail,note) VALUES(%s,'required_lang',%s,%s,%s)",
                 (application_id, lang_ok, json.dumps({"required": required, "missing": missing}, ensure_ascii=False), lang_note))
    conn.execute("INSERT INTO screening_filters(application_id,rule,passed,detail,note) VALUES(%s,'career_band',%s,%s,%s)",
                 (application_id, band_note is None, json.dumps({"months": months, "band": band, "posting_levels": posting["levels"], "eval_level": eval_level}, ensure_ascii=False), band_note))
    return {"months": months, "band": band, "eval_level": eval_level, "lang_ok": lang_ok, "notes": [n for n in (lang_note, band_note) if n]}

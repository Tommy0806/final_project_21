"""기술 사전 관리(APP-36c·36e, DOC-83, UI-226·229): 사전 목록·검색, 이름 → skill_id 확인, 미등록 토큰 등록·별칭 잇기.
나누기·맞추기 규칙은 link.py 한 곳에 있고 여기서는 부르기만 한다. 씨앗 파일(seed/skills.json)은 바꾸지 않는다: 등록은 DB 에만 들어간다."""
from __future__ import annotations

import logging

import psycopg

from app.skills import link

log = logging.getLogger("skills")
CATEGORIES = ("언어", "백엔드", "데이터베이스", "메시징", "인프라", "형상 관리", "테스트", "관측", "프론트엔드", "AI", "데이터", "임베디드", "의료 표준", "협업·사무", "개발 도구", "형식")


class SkillNotInDictionary(ValueError):
    code = "SKILL_NOT_IN_DICTIONARY"


class SkillError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def catalog(conn: psycopg.Connection) -> dict:
    """화면의 선택지: 사전 전체(검색은 이 목록 안에서만), 분류, 코딩 테스트 언어(is_coding_lang, APP-36e)."""
    items = [{"id": r[0], "name": r[1], "category": r[2], "is_coding_lang": r[3]} for r in
             conn.execute("SELECT skill_id, name, category, is_coding_lang FROM skills ORDER BY category, name").fetchall()]
    aliases = {}
    for a, sid in conn.execute("SELECT alias, skill_id FROM skill_aliases").fetchall():
        aliases.setdefault(sid, []).append(a)
    for it in items:
        it["aliases"] = sorted(aliases.get(it["id"], []))
    return {"items": items, "categories": list(CATEGORIES), "coding_langs": coding_langs(conn)}


def coding_langs(conn: psycopg.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT name FROM skills WHERE is_coding_lang ORDER BY skill_id").fetchall()]


def lookup(conn: psycopg.Connection, text: str) -> dict | None:
    """글 하나 → 사전의 표준 기술(이름 → 별칭, link.match 규칙). 없으면 None."""
    d = link.load_dictionary(conn)
    sid = link.match(text or "", d)
    return {"id": sid, "name": d.by_id[sid]} if sid is not None else None


def resolve_names(conn: psycopg.Connection, names: list[str] | None, *, coding_only: bool = False) -> list[tuple[int, str]]:
    """공고에 넣을 이름 → (skill_id, 표준 이름). 사전의 표준 이름만 받는다(대소문자 무시). 없으면 SkillNotInDictionary(DOC-83·UI-226)."""
    out: list[tuple[int, str]] = []
    for n in names or []:
        r = conn.execute("SELECT skill_id, name, is_coding_lang FROM skills WHERE lower(name)=lower(btrim(%s))", (n,)).fetchone()
        if not r or (coding_only and not r[2]):
            raise SkillNotInDictionary(f"사전에 없는 기술입니다: {n}" if not r else f"코딩 테스트 언어가 아닙니다: {n}")
        if r[0] not in [x[0] for x in out]:
            out.append((r[0], r[1]))
    return out


def unregistered(conn: psycopg.Connection, limit: int = 200) -> list[dict]:
    return [{"token": r[0], "n": r[1], "resumes": r[2]} for r in
            conn.execute("SELECT token_raw, n, resumes FROM v_unregistered_skills ORDER BY n DESC, token_raw LIMIT %s", (limit,)).fetchall()]


def _check_token(conn: psycopg.Connection, token: str) -> str:
    if not conn.execute("SELECT 1 FROM v_unregistered_skills WHERE token_raw=%s", (token,)).fetchone():
        raise SkillError("TOKEN_NOT_FOUND", "미등록 목록에 없는 토큰입니다")
    cands = link.candidates(token)
    if not cands:
        raise SkillError("TOKEN_EMPTY", "토큰이 비어 있습니다")
    return cands[0]


def register(conn: psycopg.Connection, token: str, category: str, name: str | None, admin_id: int) -> dict:
    """미등록 토큰을 표준 기술로 등록한다. 번호는 사전의 마지막 번호 다음. 코딩 테스트 언어로는 등록하지 않는다(APP-36e). 같은 토큰의 이력서 항목을 다시 연결한다."""
    base = _check_token(conn, token)
    name = (name or base).strip()
    if category not in CATEGORIES:
        raise SkillError("BAD_CATEGORY", "분류를 골라 주세요")
    if link.match(name, link.load_dictionary(conn)) is not None:
        raise SkillError("SKILL_EXISTS", "사전에 이미 있는 이름입니다. 별칭으로 이어 주세요")
    with conn.transaction():
        sid = conn.execute("SELECT coalesce(max(skill_id),0)+1 FROM skills").fetchone()[0]
        conn.execute("INSERT INTO skills(skill_id,name,category,subcategory,is_coding_lang) VALUES(%s,%s,%s,NULL,false)", (sid, name, category))
        alias = link.normalize(base)
        if link.normalize(name) != alias:
            conn.execute("INSERT INTO skill_aliases(alias,skill_id) VALUES(%s,%s) ON CONFLICT DO NOTHING", (alias, sid))
        n = link.relink_unregistered(conn)
    log.info("skill registered: %s (%s) by admin %s", name, sid, admin_id)
    return {"skill_id": sid, "name": name, "relinked": n}


def link_alias(conn: psycopg.Connection, token: str, skill_id: int, admin_id: int) -> dict:
    """미등록 토큰을 이미 있는 표준 기술의 별칭으로 잇는다(정규형으로 저장). 같은 토큰의 이력서 항목을 다시 연결한다."""
    base = _check_token(conn, token)
    if not conn.execute("SELECT 1 FROM skills WHERE skill_id=%s", (skill_id,)).fetchone():
        raise SkillNotInDictionary("사전에 없는 기술입니다")
    alias = link.normalize(base)
    with conn.transaction():
        conn.execute("INSERT INTO skill_aliases(alias,skill_id) VALUES(%s,%s) ON CONFLICT(alias) DO UPDATE SET skill_id=EXCLUDED.skill_id", (alias, skill_id))
        n = link.relink_unregistered(conn)
    log.info("skill alias linked: %s -> %s by admin %s", alias, skill_id, admin_id)
    return {"alias": alias, "skill_id": skill_id, "relinked": n}


def posting_skills(conn: psycopg.Connection, code: str) -> dict:
    rows = conn.execute("""SELECT ps.kind, k.name FROM posting_skills ps JOIN skills k USING(skill_id) WHERE ps.posting_code=%s ORDER BY ps.kind, k.name""", (code,)).fetchall()
    return {"required": [n for k, n in rows if k == "required"], "preferred": [n for k, n in rows if k == "preferred"]}

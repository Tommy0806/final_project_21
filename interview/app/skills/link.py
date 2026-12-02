"""표준 기술 연결(APP-36·36a·36b·36c·36d, DOC-84). 나누기·맞추기 규칙은 이 파일 한 곳에만 둔다.
이력서 적재(resume_skills·resume_skill_items)와 공고의 우대 기술 미리 채우기가 같은 함수를 쓴다.
- 코드 규칙으로만 맞춘다. LLM·임베딩·유사도로 추측하지 않는다(지시서 2026-11-22 5절). 사전에 없으면 skill_id 는 비운다(미등록).
- 나누기(APP-36a): 쉼표·슬래시·가운뎃점·줄바꿈. 괄호 안의 구분자로는 나누지 않는다(괄호와 그 안의 글은 어차피 떼고 맞춘다).
- 떼고 맞추기: 괄호와 그 안의 글, 끝의 "기초", 공백 뒤의 끝 버전 숫자(" 3.12", " 17"). 떼기 전 글로 먼저 맞추고 안 되면 뗀 글로 맞춘다
  (k6·HL7·CSS3·ROS 2 보호, 계정주 11-22). token_raw 에는 원문을 남긴다.
- 비교(APP-36b): 소문자로 바꾸고 공백·하이픈·밑줄·마침표를 지운 글. 표준 이름 먼저, 없으면 별칭.
- 우대 기술(DOC-84, 계정주 선택 (가)): 쉼표로 나눈 표현마다 낱말 묶음을 긴 것부터 겹치지 않게 사전과 맞춘다(낱말 끝의 조사 과·와는 뗀다).
  하나도 맞지 않은 표현은 "사전에 없음"이다."""
from __future__ import annotations

import json
import pathlib
import re
from dataclasses import dataclass, field

EMPTY_TEXT = "기재사항 없음"
SEPARATORS = ",/·\n"
_PAREN = re.compile(r"[(（][^()（）]*[)）]")
_TRAIL_BASIC = re.compile(r"\s*기초$")
_TRAIL_VERSION = re.compile(r"\s+\d+(?:\.\d+)*$")
_NORM_DROP = re.compile(r"[\s\-_.]+")
_PARTICLE = re.compile(r"(?<=.)[과와]$")


def normalize(s: str) -> str:
    """APP-36b 비교 형태: 소문자, 공백·하이픈·밑줄·마침표 제거. skill_aliases.alias 도 이 형태로 저장한다."""
    return _NORM_DROP.sub("", (s or "").lower())


@dataclass
class Dictionary:
    names: dict[str, tuple[int, str]] = field(default_factory=dict)       # normalize(name) → (skill_id, name)
    aliases: dict[str, int] = field(default_factory=dict)                 # alias(정규형) → skill_id
    field_map: dict[str, str] = field(default_factory=dict)               # field_raw → field_std
    by_id: dict[int, str] = field(default_factory=dict)                   # skill_id → name
    coding_langs: list[str] = field(default_factory=list)                 # is_coding_lang 이 참인 표준 이름(APP-36e)

    @classmethod
    def build(cls, skills, aliases, field_map) -> "Dictionary":
        d = cls()
        for sid, name, is_lang in skills:
            d.names[normalize(name)] = (sid, name)
            d.by_id[sid] = name
            if is_lang:
                d.coding_langs.append(name)
        for alias, sid in aliases:
            d.aliases[normalize(alias)] = sid
        d.field_map = {raw: std for raw, std in field_map}
        return d


def load_dictionary(conn) -> Dictionary:
    """DB 의 사전(skills·skill_aliases·skill_field_map). 담당자가 화면에서 등록한 것도 들어 있다."""
    return Dictionary.build(conn.execute("SELECT skill_id, name, is_coding_lang FROM skills ORDER BY skill_id").fetchall(),
                            conn.execute("SELECT alias, skill_id FROM skill_aliases").fetchall(),
                            conn.execute("SELECT field_raw, field_std FROM skill_field_map").fetchall())


def dictionary_from_seed(path: str | pathlib.Path) -> Dictionary:
    """씨앗 파일(seed/skills.json)로 만든 사전. DB 없이 재는 도구·시험용이다."""
    s = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    return Dictionary.build([(x["skill_id"], x["name"], x["is_coding_lang"]) for x in s["skills"]],
                            [(x["alias"], x["skill_id"]) for x in s["aliases"]], [(x["field_raw"], x["field_std"]) for x in s["field_map"]])


# ------------------------------------------------------------------ 나누기·맞추기
def split_tokens(text: str | None) -> list[str]:
    """쉼표·슬래시·가운뎃점·줄바꿈으로 나눈다. 괄호 안은 나누지 않는다. 앞뒤 공백만 지운 원문 토큰(중복은 한 번)."""
    out, cur, depth = [], [], 0
    for ch in text or "":
        if ch in "(（":
            depth += 1
        elif ch in ")）":
            depth = max(0, depth - 1)
        if ch in SEPARATORS and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    seen, toks = set(), []
    for t in (x.strip() for x in out):
        if t and t not in seen:
            seen.add(t)
            toks.append(t)
    return toks


def candidates(token: str) -> list[str]:
    """맞춰 볼 글 목록(앞의 것부터): 괄호 뗀 글 → 끝 "기초" 뗀 글 → 끝 버전 숫자 뗀 글."""
    c0 = token
    while _PAREN.search(c0):
        c0 = _PAREN.sub(" ", c0)
    c0 = re.sub(r"\s+", " ", c0).strip()
    c1 = _TRAIL_BASIC.sub("", c0).strip()
    c2 = _TRAIL_VERSION.sub("", c1).strip()
    out = []
    for c in (c0, c1, c2):
        if c and c not in out:
            out.append(c)
    return out


def match(token: str, d: Dictionary) -> int | None:
    """토큰 하나 → skill_id. 표준 이름 먼저, 없으면 별칭. 어디에도 없으면 None(미등록)."""
    for c in candidates(token):
        n = normalize(c)
        if not n:
            continue
        if n in d.names:
            return d.names[n][0]
        if n in d.aliases:
            return d.aliases[n]
    return None


def field_std(field_raw: str | None, d: Dictionary) -> str:
    """APP-36d: 분야 이름은 skill_field_map 으로 맞춘다. 없으면 other(반려하지 않는다)."""
    return d.field_map.get((field_raw or "").strip(), "other")


def makes_tokens(row: dict) -> bool:
    """is_empty 가 참이거나 글이 "기재사항 없음"이면 토큰을 만들지 않는다."""
    return not row.get("is_empty") and (row.get("skill_text_raw") or "").strip() != EMPTY_TEXT


def link_rows(skills: list[dict] | None, d: Dictionary) -> list[dict]:
    """이력서 기술내역(지원서 JSON 의 skills) → resume_skills 행 + 토큰(resume_skill_items)."""
    out = []
    for i, s in enumerate(skills or []):
        items = []
        if makes_tokens(s):
            for t in split_tokens(s.get("skill_text_raw")):
                if candidates(t):
                    items.append({"token_raw": t, "skill_id": match(t, d)})
        out.append({"ord": i + 1, "field_raw": (s.get("field_raw") or "").strip(), "field_std": field_std(s.get("field_raw"), d),
                    "skill_text_raw": s.get("skill_text_raw") or "", "description": s.get("description"), "is_empty": bool(s.get("is_empty")), "items": items})
    return out


# ------------------------------------------------------------------ 인력 요청서의 우대 기술(DOC-84)
def _words(phrase: str) -> list[str]:
    return [_PARTICLE.sub("", w) for w in phrase.split()]


def match_preferred(text: str | None, d: Dictionary) -> dict:
    """우대 기술 글 → {"matched": [표준 이름(정렬)], "matched_ids": [...], "not_in_dictionary": [표현(나온 순서)]}.
    쉼표로 나눈 표현마다 낱말 n-gram 을 긴 것부터, 이미 맞춘 낱말과 겹치지 않게 match() 로 맞춘다."""
    ids: list[int] = []
    missing: list[str] = []
    for phrase in (p.strip() for p in (text or "").split(",")):
        if not phrase:
            continue
        words = _words(phrase)
        used = [False] * len(words)
        hit = False
        for n in range(len(words), 0, -1):
            for i in range(0, len(words) - n + 1):
                if any(used[i:i + n]):
                    continue
                sid = match(" ".join(words[i:i + n]), d)
                if sid is not None:
                    hit = True
                    for k in range(i, i + n):
                        used[k] = True
                    if sid not in ids:
                        ids.append(sid)
        if not hit and phrase not in missing:
            missing.append(phrase)
    names = sorted(d.by_id[i] for i in ids)
    return {"matched": names, "matched_ids": sorted(ids, key=lambda i: d.by_id[i]), "not_in_dictionary": missing}


# ------------------------------------------------------------------ DB 쓰기(이력서)
def write_resume_skills(conn, resume_id: int, skills: list[dict] | None, d: Dictionary | None = None) -> dict:
    """이력서 하나의 기술내역을 resume_skills·resume_skill_items 로 다시 쓴다(지원서 JSON 이 원본이다). 연결 수를 돌려준다."""
    d = d or load_dictionary(conn)
    rows = link_rows(skills, d)
    conn.execute("DELETE FROM resume_skills WHERE resume_id=%s", (resume_id,))
    tokens = linked = 0
    for r in rows:
        rsid = conn.execute("INSERT INTO resume_skills(resume_id,ord,field_raw,skill_text_raw,description,is_empty) VALUES(%s,%s,%s,%s,%s,%s) RETURNING resume_skill_id",
                            (resume_id, r["ord"], r["field_raw"], r["skill_text_raw"], r["description"], r["is_empty"])).fetchone()[0]
        for it in r["items"]:
            conn.execute("INSERT INTO resume_skill_items(resume_skill_id,token_raw,skill_id) VALUES(%s,%s,%s)", (rsid, it["token_raw"], it["skill_id"]))
            tokens += 1
            linked += it["skill_id"] is not None
    return {"rows": len(rows), "tokens": tokens, "linked": linked}


def latest_resume_id(conn, application_id: int) -> int | None:
    r = conn.execute("SELECT resume_id FROM resumes WHERE application_id=%s ORDER BY revision DESC, resume_id DESC LIMIT 1", (application_id,)).fetchone()
    return r[0] if r else None


def linked_skill_ids(conn, resume_id: int) -> set[int]:
    return {r[0] for r in conn.execute("""SELECT i.skill_id FROM resume_skill_items i JOIN resume_skills s USING(resume_skill_id)
                                          WHERE s.resume_id=%s AND i.skill_id IS NOT NULL""", (resume_id,)).fetchall()}


def relink_all(conn) -> dict:
    """relink_skills: 이미 적재한 이력서를 모두 지원서 JSON(resumes.extracted)에서 다시 연결한다."""
    d = load_dictionary(conn)
    tot = {"resumes": 0, "tokens": 0, "linked": 0}
    for rid, ex in conn.execute("SELECT resume_id, extracted FROM resumes ORDER BY resume_id").fetchall():
        ex = ex if isinstance(ex, dict) else json.loads(ex)
        r = write_resume_skills(conn, rid, ex.get("skills"), d)
        tot["resumes"] += 1
        tot["tokens"] += r["tokens"]
        tot["linked"] += r["linked"]
    return tot


def relink_unregistered(conn) -> int:
    """APP-36c: 사전이 바뀐 뒤 미등록 토큰(skill_id NULL)을 다시 맞춘다. 채워진 행 수."""
    d = load_dictionary(conn)
    n = 0
    for rsid, tok in conn.execute("SELECT resume_skill_id, token_raw FROM resume_skill_items WHERE skill_id IS NULL").fetchall():
        sid = match(tok, d)
        if sid is not None:
            n += conn.execute("UPDATE resume_skill_items SET skill_id=%s WHERE resume_skill_id=%s AND token_raw=%s", (sid, rsid, tok)).rowcount
    return n

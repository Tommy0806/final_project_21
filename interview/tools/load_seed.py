"""표준 기술 사전 씨앗 적재(APP-36, 지시서 2026-11-22 4절 2번): python tools/load_seed.py seed/skills.json
- skill_id 는 파일의 번호를 그대로 쓴다. 다시 돌려도 행이 늘지 않는다(있으면 파일 값으로 맞춘다). 씨앗 파일은 읽기만 한다.
- 담당자가 화면에서 등록한 기술·별칭(DB 에만 있는 행)은 지우지 않는다.
- 적재 뒤 씨앗의 행이 모두 있는지, is_coding_lang 이 참인 씨앗 기술이 Python·Java 인지 확인하고, 이미 있는 공고의 required 행을 required_langs 에 맞춘다.
- 경로는 지금 폴더 → interview/ → 저장소 루트(finalproject/) 순서로 찾는다. 접속은 DATABASE_URL 로만 한다."""
from __future__ import annotations

import json
import os
import pathlib
import sys

import psycopg

HERE = pathlib.Path(__file__).resolve().parent.parent          # interview/


def resolve(arg: str) -> pathlib.Path:
    p = pathlib.Path(arg)
    for c in (p, HERE / p, HERE.parent / p):
        if c.is_file():
            return c.resolve()
    raise SystemExit(f"씨앗 파일을 찾을 수 없습니다: {arg}")


def load(conn: psycopg.Connection, seed: dict) -> dict:
    with conn.transaction():
        for s in seed["skills"]:
            conn.execute("""INSERT INTO skills(skill_id,name,category,subcategory,is_coding_lang) VALUES(%s,%s,%s,%s,%s)
                            ON CONFLICT(skill_id) DO UPDATE SET name=EXCLUDED.name, category=EXCLUDED.category, subcategory=EXCLUDED.subcategory, is_coding_lang=EXCLUDED.is_coding_lang""",
                         (s["skill_id"], s["name"], s["category"], s["subcategory"], s["is_coding_lang"]))
        for a in seed["aliases"]:
            conn.execute("INSERT INTO skill_aliases(alias,skill_id) VALUES(%s,%s) ON CONFLICT(alias) DO UPDATE SET skill_id=EXCLUDED.skill_id", (a["alias"], a["skill_id"]))
        for f in seed["field_map"]:
            conn.execute("INSERT INTO skill_field_map(field_raw,field_std) VALUES(%s,%s) ON CONFLICT(field_raw) DO UPDATE SET field_std=EXCLUDED.field_std", (f["field_raw"], f["field_std"]))
        # 사전이 생기기 전에 required_langs 가 있던 공고: required 행을 맞춘다(트리거가 이름을 확인하고 행을 만든다)
        conn.execute("UPDATE job_postings SET required_langs=required_langs WHERE cardinality(required_langs) > 0")
    return check(conn, seed)


def check(conn: psycopg.Connection, seed: dict) -> dict:
    n = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("skills", "skill_aliases", "skill_field_map")}
    ids = {r[0] for r in conn.execute("SELECT skill_id FROM skills").fetchall()}
    aliases = {r[0] for r in conn.execute("SELECT alias FROM skill_aliases").fetchall()}
    fields = {r[0] for r in conn.execute("SELECT field_raw FROM skill_field_map").fetchall()}
    missing = [s["skill_id"] for s in seed["skills"] if s["skill_id"] not in ids] + [a["alias"] for a in seed["aliases"] if a["alias"] not in aliases] \
        + [f["field_raw"] for f in seed["field_map"] if f["field_raw"] not in fields]
    langs = [r[0] for r in conn.execute("SELECT name FROM skills WHERE is_coding_lang ORDER BY skill_id").fetchall()]
    return {**n, "coding_langs": langs, "missing": missing,
            "seed": {"skills": len(seed["skills"]), "aliases": len(seed["aliases"]), "field_map": len(seed["field_map"])}}


def main(argv: list[str]) -> int:
    path = resolve(argv[1] if len(argv) > 1 else "seed/skills.json")
    seed = json.loads(path.read_text(encoding="utf-8"))
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        r = load(c, seed)
    print(json.dumps(r, ensure_ascii=False))
    ok = not r["missing"] and r["coding_langs"] == ["Python", "Java"]
    if (r["skills"], r["skill_aliases"], r["skill_field_map"]) != (r["seed"]["skills"], r["seed"]["aliases"], r["seed"]["field_map"]):
        print("참고: DB 에 씨앗 밖의 행이 있습니다(담당자가 화면에서 등록한 기술·별칭)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))

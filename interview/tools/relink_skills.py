"""이미 적재한 이력서의 기술내역을 다시 연결한다(APP-36, 지시서 2026-11-22 4절 4번): python tools/relink_skills.py [--fixtures]
- 기본: DB 의 모든 이력서(resumes.extracted 의 skills)를 resume_skills·resume_skill_items 로 다시 쓴다. 접속은 DATABASE_URL 로만 한다.
- --fixtures: DB 에 쓰지 않고 가상 지원자 38명(fixtures/json 19 + fixtures/pdf_expected 19)의 연결 비율과 미등록 상위 토큰을 잰다(사전은 DB 의 것)."""
from __future__ import annotations

import collections
import json
import os
import pathlib
import sys

import psycopg

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from app.skills import link as L  # noqa: E402

FIX = pathlib.Path(__file__).resolve().parent.parent.parent / "fixtures"


def fixture_files() -> list[pathlib.Path]:
    return sorted((FIX / "json").glob("*.json")) + sorted((FIX / "pdf_expected").glob("*.json"))


def measure(d: L.Dictionary) -> dict:
    tot = ok = 0
    un: collections.Counter = collections.Counter()
    other = collections.Counter()
    files = fixture_files()
    for f in files:
        x = json.loads(f.read_text(encoding="utf-8"))
        for r in L.link_rows(x.get("skills"), d):
            if r["field_std"] == "other":
                other[r["field_raw"]] += 1
            for it in r["items"]:
                tot += 1
                ok += it["skill_id"] is not None
                if it["skill_id"] is None:
                    un[it["token_raw"]] += 1
    return {"people": len(files), "tokens": tot, "linked": ok, "ratio": round(ok / tot, 4) if tot else None,
            "unregistered_top": un.most_common(30), "field_other": sorted(other)}


def main(argv: list[str]) -> int:
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        if "--fixtures" in argv:
            print(json.dumps(measure(L.load_dictionary(c)), ensure_ascii=False))
        else:
            print(json.dumps(L.relink_all(c), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

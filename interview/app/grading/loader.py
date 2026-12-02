"""문제 은행 적재(씨앗 21개, 7-1단계). `app/grading/problems.json`(reference/coding/problems.json 을 그대로 복사한 것)을 DB 에 넣는다. 실행 중에 reference/ 를 읽지 않는다.
- 비공개 케이스는 씨앗(생성기 + 케이스별 시드)에서 결정적으로 다시 만든다. 입력의 sha256 앞 16자가 씨앗의 hash 와 같아야 한다(재현성, NFR-CT-05).
- 바꾸는 것은 표기뿐이다: 등급은 L1~L5, 수준 표기("골드 4", "Lv.3 …")는 지원자에게 보이지 않는다(등급은 비공개, CT-34).
- 오답 코드 원문은 씨앗에 없다(통계만 있다). coding_wrong_code 는 비어 있고 meta.wrongs 에 통계를 둔다."""
from __future__ import annotations

import hashlib
import json
import pathlib
import random

import psycopg
from psycopg.types.json import Jsonb

from app.d import vocab as V

SEED = pathlib.Path(__file__).resolve().parent / "problems.json"


def seed_problems() -> list[dict]:
    return json.loads(SEED.read_text(encoding="utf-8"))["main"]


def make_input(p: dict, case: dict) -> str:
    """케이스 하나의 입력. stdin 형은 문자열, func 형은 인자 목록 JSON."""
    ns: dict = {}
    exec(compile(p["gen"], f"gen-{p['id']}", "exec"), ns)
    out = ns["generate"](random.Random(case["seed"]), case["size"])
    return out if isinstance(out, str) else json.dumps(out)


def case_hash_ok(p: dict, case: dict, text: str) -> bool:
    return hashlib.sha256(text.encode()).hexdigest()[:16] == case["hash"]


def load_seed(conn: psycopg.Connection) -> dict:
    """멱등: 이미 있는 문제는 건너뛴다. 돌려주는 값: {loaded, skipped, hash_mismatch}."""
    for k in V.ALGO_KEYS:
        conn.execute("INSERT INTO algo_type(key,name) VALUES(%s,%s) ON CONFLICT DO NOTHING", (k, V.ALGO_NAME_OF[k]))
    loaded = skipped = bad = 0
    types_by_grade: dict[str, set[str]] = {}
    for p in seed_problems():
        types_by_grade.setdefault(p["level"], set()).add(p["type"])
        if conn.execute("SELECT 1 FROM coding_problem WHERE problem_id=%s AND version=1", (p["id"],)).fetchone():
            skipped += 1
            continue
        meta = {"title": p["title"], "input": p.get("input"), "output": p.get("output"), "samples": p["samples"], "params": p.get("params"), "constraints": p.get("constraints"),
                "explanation": p.get("explanation"), "verify": p["verify"], "tier_label": p.get("tier_label"), "track": p.get("track")}
        with conn.transaction():
            conn.execute(
                """INSERT INTO coding_problem(problem_id,version,slot,grade,type,mode,origin,status,title,statement,answer_java,answer_python,generator,java_call,time_limit_ms,approved_by,approved_at,validated_at,meta)
                   VALUES(%s,1,%s,%s,%s,%s,%s,'approved',%s,%s,%s,%s,%s,%s,%s,'seed',now(),now(),%s)""",
                (p["id"], p["slot"], p["level"], p["type"], p["mode"], p["origin"], p["title"], p["statement"], p["ref_java"], p["ref_python"], p["gen"], p.get("java_call"),
                 Jsonb({"python": p["limit_ms"], "java": p["limit_ms"]}), Jsonb(meta)))
            for n, c in enumerate(p["cases"], 1):
                text = make_input(p, c)
                if not case_hash_ok(p, c, text):
                    bad += 1
                conn.execute("INSERT INTO coding_case(problem_id,version,case_no,size_group,input,expected,is_sample,in_grading_set,kills) VALUES(%s,1,%s,%s,%s,%s,false,true,%s)",
                             (p["id"], n, c["size"], text, c["expected"], [str(k) for k in c.get("kills", [])]))
        loaded += 1
    # 등급별 허용표: 값이 저장소에 없어 씨앗 문제에서 읽은 (등급, 유형) 짝만 넣는다. 계정주가 확정하면 새 판(version 2)으로 쌓는다.
    for g, types in types_by_grade.items():
        for t in types:
            conn.execute("INSERT INTO grade_allowed_type(version,grade,algo_key,source) VALUES(1,%s,%s,'seed-derived') ON CONFLICT DO NOTHING", (g, t))
    return {"loaded": loaded, "skipped": skipped, "hash_mismatch": bad}


# 등급별 허용표 version 2(계정주 확정 2026-11-17, 백준 난이도 기준). 값은 고치지 않고 새 판으로 쌓는다(R10).
ALLOWED_V2 = {
    "L1": ["greedy", "sort", "prefix", "twoptr", "bfsdfs", "hash", "impl"],
    "L2": ["dp", "bfsdfs", "greedy", "bsearch", "twoptr", "heap"],
    "L3": ["shortest", "bsearch", "bfsdfs", "tree", "dp", "twoptr", "heap", "unionfind", "greedy", "topo", "prefix", "sort", "hash", "impl"],   # 계정주: L3 는 씨앗에서 읽은 현재 값 그대로
    "L4": ["topo", "dp", "shortest", "unionfind", "bitmask", "tree"],
    "L5": ["bsearch", "dp", "tree", "bitmask", "shortest", "string"],
}


def load_allowed_v2(conn: psycopg.Connection) -> dict:
    """멱등. 등급마다 유형 2개 이상이어야 한다(CT-14a). 돌려주는 값: {rows, seed_outside}: 씨앗 문제 중 새 표 밖 유형인 것."""
    for g, keys in ALLOWED_V2.items():
        assert len(keys) >= 2, g
        for k in keys:
            conn.execute("INSERT INTO grade_allowed_type(version,grade,algo_key,source) VALUES(2,%s,%s,'owner-2026-11-17') ON CONFLICT DO NOTHING", (g, k))
    outside = [(p["id"], p["slot"], p["level"], p["type"]) for p in seed_problems() if p["type"] not in ALLOWED_V2[p["level"]]]
    return {"rows": sum(len(v) for v in ALLOWED_V2.values()), "seed_outside": outside}

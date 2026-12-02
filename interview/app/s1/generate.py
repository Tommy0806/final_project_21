"""3번 즉석 출제: write_problem(LLM) → verify_problem(실행기) → fix_problem(LLM 1회) → 대체 문제(CT-07·CT-02~05·CT-08).
최종 문제는 케이스 100개(그룹 5개 × 20개) 검증을 통과한 것 또는 대체 문제뿐이다(R7). 검증은 코드가 한다. LLM 의 말로는 통과하지 않는다.
- 생성기와 검사기는 지원자 코드가 아니라 LLM 이 쓴 코드이므로 별도 프로세스에서 시간 제한을 두고 돌린다(시험 판은 격리 컨테이너가 없다: 7-1 경고와 같다).
- 시험 판의 입력 검사는 그룹마다 validity_counts 개를 만들어 검사기에 통과시키고(CT-03), 채점 표본은 그룹마다 앞의 20개를 고정한다(CT-21)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import pathlib
from concurrent.futures import ThreadPoolExecutor

import psycopg
from psycopg.types.json import Jsonb

from app.d import vocab as V
from app.grading import runner
from app.llm import router
from app.prompts import s1 as P
from app.s1.review import LlmBudget, pii_of
from app.settings import settings

REQUIRED = ["title", "statement", "samples", "ref_python", "ref_java", "brute_python", "generator", "validator", "wrongs"]

GEN_HARNESS = r'''
import json, random, sys
spec = json.load(open(sys.argv[1], encoding="utf-8"))
g, v = {}, {}
exec(compile(spec["generator"], "generator", "exec"), g)
exec(compile(spec["validator"], "validator", "exec"), v)
keep = {tuple(k) for k in spec["keep"]}
bad, total, kept = {}, {}, []
for size, seed in spec["jobs"]:
    text = g["generate"](random.Random(seed), size)
    if not isinstance(text, str):
        raise TypeError("generate 는 문자열을 돌려줘야 한다")
    ok = bool(v["validate"](text))
    total[size] = total.get(size, 0) + 1
    if not ok:
        bad[size] = bad.get(size, 0) + 1
    if (size, seed) in keep:
        kept.append({"size": size, "seed": seed, "input": text, "valid": ok})
json.dump({"bad": bad, "total": total, "kept": kept}, open(sys.argv[2], "w", encoding="utf-8"))
'''


def cfg() -> dict:
    return settings()["coding"]


class VerifyResult(dict):
    pass


def struct_errors(d: dict) -> list[str]:
    errs = []
    for k in REQUIRED:
        if not d.get(k):
            errs.append(f"MISSING:{k}")
    if isinstance(d.get("samples"), list) and not 1 <= len(d["samples"]) <= 3:
        errs.append("SAMPLES_COUNT")
    if isinstance(d.get("wrongs"), list) and len(d["wrongs"]) < cfg()["min_wrong_codes"]:
        errs.append("WRONGS_TOO_FEW")
    return errs


def _run_gen(d: dict) -> tuple[dict | None, list[str]]:
    counts, keep_n = cfg()["validity_counts"], cfg()["sample_per_group"]
    jobs = [[size, size * 100_000 + i] for size in range(1, cfg()["groups"] + 1) for i in range(max(counts[size - 1], keep_n))]       # 채점 표본은 항상 검사한다
    keep = [[size, size * 100_000 + i] for size in range(1, cfg()["groups"] + 1) for i in range(keep_n)]
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="gen-"))
    try:
        (tmp / "spec.json").write_text(json.dumps({"generator": d["generator"], "validator": d["validator"], "jobs": jobs, "keep": keep}), encoding="utf-8")
        (tmp / "h.py").write_text(GEN_HARNESS, encoding="utf-8")
        try:
            r = subprocess.run([runner.PYTHON, "-I", str(tmp / "h.py"), str(tmp / "spec.json"), str(tmp / "out.json")], capture_output=True, text=True, timeout=cfg()["verify_gen_timeout_seconds"], cwd=str(tmp))
        except subprocess.TimeoutExpired:
            return None, ["GEN_TIMEOUT"]
        if r.returncode != 0:
            return None, [f"GEN_ERROR:{(r.stderr or '')[-200:]}"]
        return json.loads((tmp / "out.json").read_text(encoding="utf-8")), []
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def _run_all(language: str, code: str, inputs: list[str], limit_s: float) -> list[tuple[str, str, int]]:
    prep = runner.Prepared(language, "stdin", code)
    try:
        if prep.compile_error:
            return [("compile_error", prep.compile_error, 0)] * len(inputs)
        with ThreadPoolExecutor(max_workers=cfg()["grading_workers"]) as ex:
            return list(ex.map(lambda t: prep.run(t, limit_s), inputs))
    finally:
        prep.close()


def verify_problem(d: dict) -> VerifyResult:
    """검증(CT-02~05·08). 돌려주는 값: {ok, errors, cases:[{size,input,expected,kills}], stats}. errors 는 에디터에게 가는 사유이므로 입력 원문을 담지 않는다."""
    errs = struct_errors(d)
    if errs:
        return VerifyResult(ok=False, errors=errs, cases=[], stats={})
    limit_ms = int(d.get("time_limit_ms") or cfg()["default_time_limit_ms"])
    limit_s = limit_ms / 1000.0
    gen, gerrs = _run_gen(d)
    if gerrs:
        return VerifyResult(ok=False, errors=gerrs, cases=[], stats={})
    bad = sum(gen["bad"].values())
    total = sum(gen["total"].values())
    if bad:
        errs.append(f"INVALID_INPUTS:{bad}/{total} 그룹별 {gen['bad']}")                    # 제약 위반 입력 0건이어야 한다(CT-03)
    kept = sorted(gen["kept"], key=lambda k: (k["size"], k["seed"]))
    if len(kept) != cfg()["groups"] * cfg()["sample_per_group"]:
        errs.append("CASE_COUNT")
    inputs = [k["input"] for k in kept]
    py = _run_all("python", d["ref_python"], inputs, limit_s)
    if any(v != "ok" for v, _, _ in py):
        errs.append("REF_PYTHON_FAIL:" + ",".join(sorted({v for v, _, _ in py if v != "ok"})))
    expected = [o for _, o, _ in py]
    jv = _run_all("java", d["ref_java"], inputs, limit_s + cfg()["java_startup_allowance_seconds"])
    if any(v != "ok" for v, _, _ in jv):
        errs.append("REF_JAVA_FAIL:" + ",".join(sorted({v for v, _, _ in jv if v != "ok"})))
    elif not errs or all(not e.startswith("REF_PYTHON_FAIL") for e in errs):
        dis = [i for i, (_, o, _) in enumerate(jv) if not runner.same(expected[i], o, "stdin")]
        if dis:
            errs.append(f"REFS_DISAGREE:{len(dis)}개 케이스에서 Python·Java 출력이 다름(그룹 {sorted({kept[i]['size'] for i in dis})})")       # CT-04
    small = [i for i, k in enumerate(kept) if k["size"] <= 2]
    br = _run_all("python", d["brute_python"], [inputs[i] for i in small], limit_s * 5)
    bd = [i for i, (v, o, _) in zip(small, br) if v != "ok" or not runner.same(expected[i], o, "stdin")]
    if bd:
        errs.append(f"BRUTE_MISMATCH:{len(bd)}개(그룹 1~2)")                                 # size 1~2 는 완전탐색과 같아야 한다
    sm_in = [s.get("input", "") for s in d["samples"]]
    sm = _run_all("python", d["ref_python"], sm_in, limit_s)
    if any(v != "ok" or not runner.same(str(s.get("output", "")), o, "stdin") for s, (v, o, _) in zip(d["samples"], sm)):
        errs.append("SAMPLE_MISMATCH")                                                   # 지원자가 보는 예제는 정답 코드의 출력과 같아야 한다
    max_ms = max((ms for _, _, ms in py), default=0)
    if max_ms > limit_ms * cfg()["verify_time_fraction"]:
        errs.append(f"REF_TOO_SLOW:{max_ms}ms > 제한의 {int(cfg()['verify_time_fraction'] * 100)}%")      # CT-05
    kills: list[list[int]] = [[] for _ in kept]
    wrong_info = []
    for wi, w in enumerate(d["wrongs"]):
        res = _run_all("python", str(w.get("code") or ""), inputs, limit_s)
        killed = [i for i, (v, o, _) in enumerate(res) if v != "ok" or not runner.same(expected[i], o, "stdin")]
        if not killed:
            errs.append(f"WRONG_PASSES:{wi}")                                            # 통과하는 오답 0개(CT-08)
        for i in killed:
            kills[i].append(wi)
        wrong_info.append({"name": f"wrong-{wi}", "kind": w.get("kind") if w.get("kind") in ("minor", "major") else "major", "fail_grading": len(killed),
                           "groups": sorted({kept[i]["size"] for i in killed})})
    cases = [{"size": k["size"], "input": k["input"], "expected": expected[i], "kills": kills[i]} for i, k in enumerate(kept)]
    return VerifyResult(ok=not errs, errors=errs, cases=cases, stats={"generated": total, "validator_ok": total - bad, "wrongs": wrong_info, "maxms_python": max_ms, "limit_ms": limit_ms})


# ------------------------------------------------------------------ LLM 도구
def _docs_text(docs: list[dict]) -> str:
    return "\n\n".join(f"[{d['doc_id']} · {d['heading']}]\n{d['text'][:cfg()['doc_chars']]}" for d in docs) or "(참고 문서 없음)"


def write_problem(conn: psycopg.Connection, aid: int, grade: str, type_key: str, weak_types: list[str], docs: list[dict], budget: LlmBudget, *, critic_path: bool = False) -> dict:
    """출제(LLM 1회). 출제 프롬프트에는 등급·유형·공개 문서(tier 3)만 들어가고 가상 설명서(HyDE)는 들어가지 않는다(CT-16)."""
    extra = "필요한 유형의 근거 문서가 없으므로, 근거가 없으면 인접 유형의 일반적인 업무 상황으로 출제하세요." if critic_path else ""
    prompt = P.GENERATE.format(grade=grade, tier=cfg()["grade_labels"][grade], algo_name=V.ALGO_NAME_OF[type_key], algo_key=type_key,
                               weak=", ".join(V.ALGO_NAME_OF.get(t, t) for t in weak_types) or "없음", extra=extra, docs=_docs_text(docs))
    budget.take("generate")
    return router.call(conn, 0, None, "s1_generate", prompt, 3, pii=pii_of(conn, aid), max_tokens=cfg()["generate_max_tokens"], meta={"type": type_key, "grade": grade}, coding_app=aid, node="generate")


def fix_problem(conn: psycopg.Connection, aid: int, draft: dict, errors: list[str], budget: LlmBudget) -> dict:
    """에디터(LLM 1회): 검증 실패 사유를 보고 고친다. 사유에는 입력 원문이 없다."""
    budget.take("editor")
    prompt = P.EDITOR.format(errors="; ".join(errors)[:1500], draft=json.dumps(draft, ensure_ascii=False)[:cfg()["editor_draft_chars"]])
    return router.call(conn, 0, None, "s1_editor", prompt, 3, pii=pii_of(conn, aid), max_tokens=cfg()["generate_max_tokens"], meta={"errors": errors}, coding_app=aid, node="editor")


def persist(conn: psycopg.Connection, aid: int | None, d: dict, ver: VerifyResult, grade: str, type_key: str, source_docs: list[str], rewrites: int, *, problem_id: str | None = None, slot: int = 3, origin: str = "ai_written") -> str:
    """검증을 통과한 문제를 문제 표에 쌓는다(approved_by = system:auto). 지원 건 하나를 위한 문제라 풀에는 섞이지 않는다(meta.generated_for)."""
    if problem_id is None:
        n = conn.execute("SELECT count(*) FROM coding_problem WHERE problem_id LIKE %s", (f"g3-{aid}-%",)).fetchone()[0] + 1
        problem_id = f"g3-{aid}-{n}"
    pid = problem_id
    limit = int(d.get("time_limit_ms") or cfg()["default_time_limit_ms"])
    meta = ({"generated_for": aid} if aid is not None else {}) | {"title": d["title"], "input": d.get("input_format"), "output": d.get("output_format"), "samples": d["samples"],
            "verify": {"generated": ver["stats"]["generated"], "validator_ok": ver["stats"]["validator_ok"], "wrongs": ver["stats"]["wrongs"], "maxms_python": ver["stats"]["maxms_python"]}}
    with conn.transaction():
        conn.execute("""INSERT INTO coding_problem(problem_id,version,slot,grade,type,mode,origin,status,title,statement,answer_java,answer_python,brute_force,generator,checker,time_limit_ms,
                          prompt_version,source_doc_ids,rewrite_count,validated_at,approved_by,approved_at,meta)
                        VALUES(%s,1,%s,%s,%s,'stdin',%s,'approved',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now(),'system:auto',now(),%s)""",
                     (pid, slot, grade, type_key, origin, d["title"], d["statement"], d["ref_java"], d["ref_python"], d["brute_python"], d["generator"], d["validator"], Jsonb({"python": limit, "java": limit}),
                      P.GENERATE_VERSION, source_docs, rewrites, Jsonb(meta)))
        for i, w in enumerate(d["wrongs"]):
            conn.execute("INSERT INTO coding_wrong_code(problem_id,version,wrong_id,kind,language,code) VALUES(%s,1,%s,%s,'python',%s)", (pid, f"wrong-{i}", ver["stats"]["wrongs"][i]["kind"], str(w.get("code"))))
        for no, c in enumerate(ver["cases"], 1):
            conn.execute("INSERT INTO coding_case(problem_id,version,case_no,size_group,input,expected,is_sample,in_grading_set,kills) VALUES(%s,1,%s,%s,%s,%s,false,true,%s)",
                         (pid, no, c["size"], c["input"], c["expected"], [str(k) for k in c["kills"]]))
    return pid


def use_fallback(conn: psycopg.Connection, grade: str, used: set[str]) -> str | None:
    """같은 등급의 미리 검증한 대체 문제(CT-07). 즉석에서 만든 문제는 대체 풀이 아니다."""
    r = conn.execute("""SELECT problem_id FROM coding_problem WHERE slot=3 AND grade=%s AND status='approved' AND NOT (meta ? 'generated_for') AND NOT (problem_id = ANY(%s))
                        ORDER BY problem_id LIMIT 1""", (grade, list(used))).fetchone()
    return r[0] if r else None

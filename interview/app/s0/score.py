"""S0 score(S0-20~27, 3.8절): screening_hr_v6 프롬프트로 요건별 라벨·인용·결론을 받고, 코드가 검사한 뒤에만 저장한다(S0-30).
- 점수 칸은 없다. 결론은 추천/비추천/보류 3값(S0-20). 추천 기준은 코드가 다시 확인한다(S0-21).
- 검사에 걸리면 1회 다시 요청한다. 그래도 결론 검사만 걸리면 결론을 빈칸(자동 보류, CONCLUSION_DOWNGRADED)으로 두고 라벨은 저장한다. 형식 오류면 결론 NULL(S0-25).
- 어떤 오류도 지원자를 탈락시키지 않는다(LG-53). 인용은 가린 이력서 원문에 있어야 한다(QUOTE_NOT_FOUND)."""
from __future__ import annotations

import json
import re

import psycopg

from app.llm import router
from app.prompts import s0 as P
from app.s0 import common
from app.settings import settings

CONCL = {"추천": "recommend", "비추천": "not_recommend", "보류": "hold"}
LABELS = ("충족", "부분", "부족", "근거 없음")
LEVELS4 = ("직무 직접", "기초 역량", "성실성만", "관계없음")
VERDICT = re.compile(r"(추천|비추천|합격|불합격|뽑을\s*만|배치해야)")
CONCL_VERDICT = re.compile(r"(점수|등급|합격|불합격)")
ID_IN_TEXT = re.compile(r"(chunk_id|HRQ-[A-Z]+-[A-Z]+-R\d+|JDC-[A-Z]+-\d+|PRJ-[A-Z]+-\d|PUB-\d+|project#\d)")


def _norm(s: str | None) -> str:
    return re.sub(r"\s+", "", s or "")


def _clip(t: str, n: int = 500) -> str:
    return t if len(t) <= n else t[:n] + "…"


def _team(conn: psycopg.Connection, hrq_doc: str) -> str:
    r = conn.execute("SELECT heading FROM doc_chunks WHERE chunk_id=%s", (f"{hrq_doc}#s1",)).fetchone()
    m = re.match(rf"{re.escape(hrq_doc)}\s+(\S+)", r[0]) if r else None
    return m.group(1) if m else hrq_doc


def build_blocks(conn: psycopg.Connection, posting: dict, level: str, reqs: list[dict], ret: dict, resume_text: str, units_by_id: dict) -> tuple[dict, dict]:
    """프롬프트 칸과, 검사에 쓸 허용 목록(chunk·항목·요건·JDC)을 만든다."""
    hits = ret["hits"]
    chunks: dict[str, str] = {}

    def evidence(kinds: list[str]) -> str:
        byc: dict[str, list[dict]] = {}
        for k in kinds:
            for x in hits.get(k, []):
                byc.setdefault(x["hit"].chunk_id, []).append(x)
        lines = []
        for cid, xs in byc.items():
            h = xs[0]["hit"]
            chunks[cid] = h.text
            ranks = ", ".join(f"{('project#' + str(x['unit']['ord'] + 1)) if x['unit']['field'] == 'project' else x['unit']['field']}: BM25 {x['hit'].bm25_rank or '-'}위·벡터 {x['hit'].vec_rank or '-'}위" for x in xs)
            lines.append(f"- chunk_id={cid} | {h.heading}\n  {_clip(h.text)}\n  이력서 항목별 검색: {ranks}")
        return "\n".join(lines) or "(없음)"

    def jd_ids() -> set[str]:
        ids = set()
        for x in hits.get("strength_vs_jdcheck", []):
            ids |= set(re.findall(r"JDC-[A-Z]+-\d+", x["hit"].text + x["hit"].heading))
        return ids

    ev_hrq, ev_strength = evidence(["resume_vs_hrq"]), evidence(["strength_vs_jdcheck"])
    ev_project, ev_incident = evidence(["project_vs_project", "tech_vs_project"]), evidence(["tech_vs_incident"])
    label_of = {u["unit_id"]: (f"{u['field']}#{u['ord'] + 1}" if u["field"] == "project" else u["field"]) for u in ret["units"]}
    r2r = []
    for r in reqs:
        near = ", ".join(f"{label_of.get(h['unit_id'], h['unit_id'])}(BM25 {h['bm25_rank'] or '-'}위·벡터 {h['vec_rank'] or '-'}위)" for h in ret["req_to_resume"].get(r["id"], [])) or "(가까운 항목 없음)"
        r2r.append(f"- {r['id']} → {near}")
    s = lambda cid: common.chunk_text(conn, cid)  # noqa: E731
    hrq = posting["hrq_doc"]
    jd = conn.execute("SELECT chunk_text FROM doc_chunks WHERE chunk_id='JD-01#s1'").fetchone()
    vals = {
        "dept_name": _team(conn, hrq), "hrq_doc": hrq, "company_overview": common.company_overview(),
        "posting_line": f"{posting['public_title']} ({'·'.join(posting['levels'])})", "job_description": jd[0] if jd else "(기술서 없음)",
        "level": level, "requirements": "\n".join(f"- {r['id']} [{'필수' if r['kind'] == 'required' else '우대'}] {r['title']}: {r['text']}" for r in reqs) or "(없음)",
        "guidance": "\n".join(s(f"GDE-01#s{n}") for n in (2, 3, 6)), "req_to_resume": "\n".join(r2r) or "(없음)", "nontech": s(f"{hrq}#s3") or "(없음)",
        "awards_rules": "\n".join([s(f"{hrq}#s4"), s("GDE-01#s4"), s("CRT-01#s2")]), "preferred": s("CRT-01#s1"),
        "evidence_hrq": ev_hrq, "jd_doc": f"CRT-JDC-{posting['dept']}", "evidence_strength": ev_strength, "evidence_project": ev_project,
        "fit_allowed": "\n".join(f"- chunk_id={a['chunk_id']} ↔ {a['item']}" for a in ret["allowed"]) or "없음", "evidence_incident": ev_incident,
        "resume": P.data("resume", resume_text),
    }
    allowed = {"chunks": set(chunks) | {r["chunk_id"] for r in reqs}, "items": {a["item"] for a in ret["allowed"]}, "fit": {(a["chunk_id"], a["item"]) for a in ret["allowed"]},
               "reqs": {r["id"]: r for r in reqs}, "jdc": jd_ids()}
    return vals, allowed


def render(vals: dict) -> str:
    return P.SYSTEM_RAW.format(**vals) + "\n\n" + P.DATA_GUARD + "\n\n" + P.USER_RAW.format(**vals)


def check(out: dict, allowed: dict, resume_norm: str) -> dict:
    """출력 검사. 돌려주는 값: {"format": [...], "item": [...], "conclusion": [...]}와 정리된 출력."""
    errs = {"format": [], "item": [], "conclusion": []}
    if not isinstance(out.get("requirements"), list):
        errs["format"].append("JSON_ERROR")
        return {"errs": errs, "out": out}
    reqs = {r["requirement_id"]: r for r in out["requirements"] if isinstance(r, dict) and r.get("requirement_id")}
    for rid in allowed["reqs"]:
        if rid not in reqs:
            errs["format"].append(f"MISSING_REQ:{rid}")
    for rid in reqs:
        if rid not in allowed["reqs"]:
            errs["format"].append(f"UNKNOWN_REQ:{rid}")
    for rid, r in reqs.items():
        if rid not in allowed["reqs"]:
            continue
        lab, q = r.get("label"), r.get("candidate_quote")
        if lab not in LABELS:
            errs["format"].append(f"JSON_ERROR:label:{rid}")
            continue
        if lab in ("충족", "부분"):
            if not q or _norm(q) not in resume_norm or common.NEG.search(q):
                errs["item"].append(f"QUOTE_NOT_FOUND:{rid}")
        elif q and _norm(q) not in resume_norm:
            errs["item"].append(f"QUOTE_NOT_FOUND:{rid}")
        if r.get("chunk_id") and r["chunk_id"] not in allowed["chunks"]:
            errs["item"].append(f"CHUNK_NOT_FOUND:{rid}")
    pf = out.get("project_fit")
    if pf:
        if (pf.get("chunk_id"), pf.get("item")) not in allowed["fit"] or _norm(pf.get("candidate_quote")) not in resume_norm:
            errs["item"].append("FIT_NOT_ALLOWED")
    for field in ("overall_opinion",):
        if VERDICT.search(out.get(field) or "") or ID_IN_TEXT.search(out.get(field) or ""):
            errs["item"].append(f"OPINION_VERDICT:{field}")
    if pf and (VERDICT.search(pf.get("summary") or "") or ID_IN_TEXT.search(pf.get("summary") or "")):
        errs["item"].append("OPINION_VERDICT:project_fit")
    for a in out.get("award_cert_opinion") or []:
        if a.get("level") not in LEVELS4 or VERDICT.search(a.get("opinion") or ""):
            errs["item"].append("OPINION_VERDICT:award")
    for o in out.get("similarity_opinion") or []:
        if VERDICT.search(o.get("opinion") or ""):
            errs["item"].append("OPINION_VERDICT:similarity")
    # 결론(S0-21·23·24)
    c = out.get("conclusion")
    if c not in CONCL:
        errs["conclusion"].append("JSON_ERROR:conclusion")
    else:
        ev = out.get("conclusion_evidence") or []
        if CONCL_VERDICT.search(out.get("conclusion_reason") or ""):
            errs["conclusion"].append("CONCLUSION_VERDICT")
        if c == "추천":
            req_ok = all(reqs.get(rid, {}).get("label") == "충족" for rid, r in allowed["reqs"].items() if r["kind"] == "required")
            award = any(a.get("wanted") is True and a.get("level") in ("직무 직접", "기초 역량") for a in out.get("award_cert_opinion") or [])
            fit = bool(pf) and pf.get("judgement") == "높음" and "FIT_NOT_ALLOWED" not in errs["item"]
            if not (req_ok and (award or fit)):
                errs["conclusion"].append("CONCLUSION_CRITERIA")
        if c in ("추천", "비추천"):
            if len(ev) < settings()["s0"]["min_conclusion_evidence"]:
                errs["conclusion"].append("CONCLUSION_EVIDENCE_COUNT")
            for e in ev:
                lab = reqs.get(e.get("requirement_id"), {}).get("label")
                if (c == "추천" and lab != "충족") or (c == "비추천" and lab not in ("부족", "근거 없음")):
                    errs["conclusion"].append("CONCLUSION_EVIDENCE_LABEL")
                    break
                if e.get("candidate_quote") and _norm(e["candidate_quote"]) not in resume_norm:
                    errs["conclusion"].append("QUOTE_NOT_FOUND:evidence")
                    break
    return {"errs": errs, "out": out}


def clean(out: dict, allowed: dict, resume_norm: str, errs: dict, retried_done: bool) -> tuple[dict, list[str], str | None]:
    """재요청 뒤에도 남은 문제를 정리한다: 항목만 제거하고(S0-26) 결론만 걸리면 자동 보류. 돌려주는 값: (출력, 이슈, 결론 값 또는 None)."""
    issues: list[str] = []
    out = json.loads(json.dumps(out))
    for r in out.get("requirements", []):
        q = r.get("candidate_quote")
        if r.get("label") in ("충족", "부분") and (not q or _norm(q) not in resume_norm or common.NEG.search(q)):
            r["label"], r["candidate_quote"] = "근거 없음", None
            issues.append(f"QUOTE_NOT_FOUND:{r.get('requirement_id')}")
        elif q and _norm(q) not in resume_norm:
            r["candidate_quote"] = None
        if r.get("chunk_id") and r["chunk_id"] not in allowed["chunks"]:
            r["chunk_id"] = None
            issues.append(f"CHUNK_NOT_FOUND:{r.get('requirement_id')}")
    pf = out.get("project_fit")
    if pf and ((pf.get("chunk_id"), pf.get("item")) not in allowed["fit"] or _norm(pf.get("candidate_quote")) not in resume_norm or VERDICT.search(pf.get("summary") or "") or ID_IN_TEXT.search(pf.get("summary") or "")):
        out["project_fit"] = None
        issues.append("FIT_NOT_ALLOWED")
    if VERDICT.search(out.get("overall_opinion") or "") or ID_IN_TEXT.search(out.get("overall_opinion") or ""):
        out["overall_opinion"] = ""
        issues.append("OPINION_VERDICT:overall_opinion")
    out["award_cert_opinion"] = [a for a in out.get("award_cert_opinion") or [] if a.get("level") in LEVELS4 and not VERDICT.search(a.get("opinion") or "")]
    out["similarity_opinion"] = [o for o in out.get("similarity_opinion") or [] if o.get("chunk_id") in allowed["chunks"] and not VERDICT.search(o.get("opinion") or "")]
    sc = {x.get("jdc_id") for x in out.get("strength_summary") or []}
    out["strength_summary"] = [x for x in out.get("strength_summary") or [] if x.get("jdc_id") in allowed["jdc"]]
    out["preferred_items"] = [x for x in out.get("preferred_items") or [] if _norm(x.get("candidate_quote")) in resume_norm and x.get("candidate_quote")]
    re_check = check(out, allowed, resume_norm)["errs"]
    concl = CONCL.get(out.get("conclusion"))
    if re_check["conclusion"]:
        issues.append("CONCLUSION_DOWNGRADED")
        issues += [f"CONCLUSION:{e}" for e in re_check["conclusion"]]
        concl = "hold"
    return out, issues, concl


def evaluate(conn: psycopg.Connection, application_id: int, vals: dict, allowed: dict, resume_text: str, blind: common.Blind) -> dict:
    """LLM 호출 최대 2회(최초 1 + 재요청 1). 호출 실패는 '자동 정리 실패'(결론 NULL)로 남기고 탈락시키지 않는다."""
    resume_norm = _norm(resume_text)
    notes = ""
    out, calls, last_errs = None, 0, None
    for attempt in (1, 2):
        prompt = render(vals) + notes
        leaked = blind.leaked(prompt)
        if leaked:                                                                 # BLIND_LEAK/PII_IN_TEXT: 보내지 않는다. 걸린 낱말 원문은 기록하지 않는다
            return {"status": "failed", "calls": calls, "issues": ["BLIND_LEAK"], "out": None, "conclusion": None}
        calls += 1
        try:
            raw = router.call(conn, 0, None, "s0_score", prompt, 3, pii=blind.terms, max_tokens=settings()["s0"]["score_max_tokens"], screen_app=application_id, node="score", attempt=attempt,
                              meta={"attempt": attempt})
        except (router.AuthError, router.LeakError, router.RateLimited):          # 호출 한도는 '실패'로 남기지 않고 일괄 평가의 재시도 큐로(NF-35)
            raise
        except json.JSONDecodeError:                                               # JSON_ERROR: 1회 다시 요청한다
            last_errs, out = {"format": ["JSON_ERROR"], "item": [], "conclusion": []}, None
            notes = "\n[수정 요청] JSON_ERROR: 설명 없이 JSON 하나만 출력하세요."
            continue
        except Exception as e:  # noqa: BLE001
            return {"status": "failed", "calls": calls, "issues": [f"LLM_FAILED:{type(e).__name__}"], "out": None, "conclusion": None}
        res = check(raw, allowed, resume_norm)
        errs = res["errs"]
        last_errs, out = errs, raw
        if not (errs["format"] or errs["item"] or errs["conclusion"]):
            break
        notes = "\n[수정 요청] 다음 검사에 걸렸습니다: " + ", ".join(errs["format"] + errs["item"] + errs["conclusion"]) + ". 규칙을 지켜 JSON만 다시 출력하세요."
    if last_errs["format"]:                                                        # 형식 오류: 재요청 뒤에도 → 실패(결론 NULL)
        return {"status": "failed", "calls": calls, "issues": last_errs["format"], "out": None, "conclusion": None}
    cleaned, issues, concl = clean(out, allowed, resume_norm, last_errs, True)
    return {"status": "ok", "calls": calls, "issues": issues, "out": cleaned, "conclusion": concl}


def save(conn: psycopg.Connection, application_id: int, posting: dict, reqs: dict, result: dict, fallbacks: list[str]) -> int:
    out = result["out"] or {}
    ev_ids = [r[0] for r in conn.execute("SELECT evidence_id FROM resume_evidence WHERE application_id=%s", (application_id,)).fetchall()]
    rev = conn.execute("SELECT revision FROM resumes WHERE application_id=%s ORDER BY revision DESC LIMIT 1", (application_id,)).fetchone()[0]
    with conn.transaction():
        eid = conn.execute(
            """INSERT INTO screening_evaluations(application_id,corpus_version,revision,status,rationale,evidence_ids,llm_model,prompt_version,verify_status,opinion,issues,dept_opinion,
                 conclusion,conclusion_reason,fallbacks,llm_calls) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING evaluation_id""",
            (application_id, posting["corpus_version"], rev, result["status"], out.get("overall_opinion"), ev_ids, settings()["llm"]["external"]["model"], P.SCREEN_VERSION,
             "passed" if not result["issues"] else "fixed", json.dumps(out, ensure_ascii=False), result["issues"], out.get("overall_opinion"), result["conclusion"],
             out.get("conclusion_reason") if result["conclusion"] and result["conclusion"] != "hold" or out.get("conclusion_reason") else None, fallbacks, result["calls"])).fetchone()[0]
        for r in out.get("requirements", []):
            req = reqs.get(r.get("requirement_id"))
            if not req:
                continue
            conn.execute("""INSERT INTO screening_labels(evaluation_id,requirement_id,kind,requirement,label,candidate_quote,source_field,chunk_id,reason,corpus_version)
                            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                         (eid, r["requirement_id"], req["kind"], req["text"], r["label"], r.get("candidate_quote"), r.get("source_field"), r.get("chunk_id"), r.get("reason") or "", posting["corpus_version"]))
        for o in out.get("similarity_opinion") or []:
            conn.execute("""INSERT INTO screening_similarity_opinions(evaluation_id,application_id,chunk_id,item,opinion,corpus_version) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                         (eid, application_id, o["chunk_id"], str(o.get("item", "")), o.get("opinion", ""), posting["corpus_version"]))
    return eid

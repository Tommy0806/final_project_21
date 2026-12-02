"""S0 retrieve(S0-10~17): 확정 검색 짝만(retrieval_pairs, active). 칸마다 따로 BM25 ∥ bge-m3 → RRF. 칸을 이어 붙여 한 질의로 만들지 않는다.
- 1차 검색 단계에는 LLM 질의 재작성을 쓰지 않는다(S0-12). 100자 넘는 칸은 요약, 짧은 칸은 원문이 질의다.
- 근거는 tier 0·3 뿐이고(S0-14, DB 트리거가 한 번 더 거부), 그 공고의 코퍼스 판 안에서만 찾는다(검색 함수가 지원 건에서 판을 읽는다, R11).
- 점수(RRF·순위)는 문서를 고르는 데만 쓰고 문턱·추천에 쓰지 않는다(S0-13). 재정렬은 순위를 바꾸지 않는다: 최종 근거마다 (이력서 칸, 근거 청크)의 bge-reranker 점수를 참고로만 붙인다(S0-13, 11-24). 실패하면 rerank_skipped 로 적고 점수 없이 진행."""
from __future__ import annotations

import psycopg
from rank_bm25 import BM25Okapi

from app.rag import search as rag
from app.s0 import units as U
from app.service import embed_check
from app.settings import settings

PAIR_FIELDS = {"strength_vs_jdcheck": ["career_duty", "skills"], "resume_vs_hrq": ["motivation", "career_duty", "skills", "project"],
               "project_vs_project": ["project"], "tech_vs_project": ["tech_experience"], "tech_vs_incident": ["career_duty", "skills", "project", "tech_experience"]}


def pairs(conn: psycopg.Connection) -> dict[str, dict]:
    """실행할 짝은 DB 표가 정한다. 비활성 짝은 지우지 않고 실행만 하지 않는다(S0-10)."""
    cols = ["query_kind", "source_fields", "target_tiers", "top_k", "status", "target_doc_ids", "exclude_secs", "phase"]
    return {r[0]: dict(zip(cols, r)) for r in conn.execute(f"SELECT {','.join(cols)} FROM retrieval_pairs WHERE phase='S0' AND status='active'").fetchall()}


def _filters(kind: str, p: dict, posting: dict, level: str) -> rag.Filters:
    f = rag.Filters(tiers=[int(t) for t in p["target_tiers"]], stage="1차")
    if kind == "strength_vs_jdcheck":
        f.doc_ids, f.level = [f"CRT-JDC-{posting['dept']}"], level
    elif kind == "resume_vs_hrq":
        f.doc_ids, f.exclude_secs = [posting["hrq_doc"]], list(p["exclude_secs"] or [])
    elif kind in ("project_vs_project", "tech_vs_project"):
        f.doc_id_prefixes, f.dept, f.level = ["PUB-", "PRJ-"], posting["dept"], level
    elif kind == "tech_vs_incident":
        f.doc_id_prefixes, f.dept, f.level = ["INC-"], posting["dept"], level
    return f


def requirement_to_resume(conn: psycopg.Connection, application_id: int, reqs: list[dict], unit_rows: list[dict], notes: list[str]) -> dict[str, list[dict]]:
    """거꾸로 짝 tech_vs_hrq_req: 요건 항목이 질의, 대상은 그 지원자의 이력서 단위(S0-16: 그 지원 건 안에서만). 요건마다 상위 3."""
    out: dict[str, list[dict]] = {}
    if not unit_rows:
        return {r["id"]: [] for r in reqs}
    cfg = settings()["search"]
    vecs, mismatch = {}, False
    for uid, vec, model in conn.execute("SELECT unit_id, embedding::text, embed_model FROM resume_text_units WHERE application_id=%s AND embedding IS NOT NULL",
                                        (application_id,)).fetchall():
        if embed_check.same_model(model):
            vecs[uid] = vec
        else:                                                                   # RC-47: 질의와 다른 모델의 벡터는 섞어 비교하지 않는다(BM25 쪽만 쓴다)
            mismatch = True
    if mismatch:
        notes.append(embed_check.CODE)
    corpus = [rag.tokenize(u["text"]) for u in unit_rows]
    bm = BM25Okapi(corpus)
    dense_ok = True
    for r in reqs:
        scores = bm.get_scores(rag.tokenize(r["text"])) if rag.tokenize(r["text"]) else [0.0] * len(unit_rows)
        order = sorted(range(len(unit_rows)), key=lambda i: -scores[i])
        bm_rank = {unit_rows[i]["unit_id"]: n + 1 for n, i in enumerate(order[:cfg["candidates_per_arm"]]) if scores[i] > 0}
        vec_rank: dict[int, int] = {}
        try:
            qv = U.embed([r["text"]])[0]
            sims = []
            for u in unit_rows:
                v = vecs.get(u["unit_id"])
                if v:
                    vv = [float(x) for x in v.strip("[]").split(",")]
                    dot = sum(a * b for a, b in zip(qv, vv))
                    na, nb = sum(a * a for a in qv) ** 0.5, sum(b * b for b in vv) ** 0.5
                    sims.append((dot / (na * nb) if na and nb else 0.0, u["unit_id"]))
            vec_rank = {uid: n + 1 for n, (_, uid) in enumerate(sorted(sims, reverse=True)[:cfg["candidates_per_arm"]])}
        except Exception:  # noqa: BLE001  dense_failed: BM25 만으로 진행하고 표시한다(S0-60)
            dense_ok = False
        k = cfg["rrf_k"]
        fused = {uid: (1 / (k + bm_rank[uid]) if uid in bm_rank else 0) + (1 / (k + vec_rank[uid]) if uid in vec_rank else 0) for uid in set(bm_rank) | set(vec_rank)}
        top = sorted(fused, key=lambda u: -fused[u])[:3]
        byid = {u["unit_id"]: u for u in unit_rows}
        out[r["id"]] = [{"unit_id": uid, "field": byid[uid]["field"], "ord": byid[uid]["ord"], "rrf": fused[uid], "bm25_rank": bm_rank.get(uid), "vec_rank": vec_rank.get(uid)} for uid in top]
        for rank_, h in enumerate(out[r["id"]], 1):
            conn.execute("""INSERT INTO resume_evidence(application_id,query_kind,unit_ids,rank,rrf_score,bm25_rank,vec_rank,notes)
                            VALUES(%s,'tech_vs_hrq_req',%s,%s,%s,%s,%s,%s)""", (application_id, [h["unit_id"]], rank_, h["rrf"], h["bm25_rank"], h["vec_rank"], [r["id"]]))
    if not dense_ok:
        notes.append("dense_failed")
    return out


def _rerank(pairs_: list[tuple[str, str]]) -> list[float | None] | None:
    """(이력서 칸 글, 근거 청크 글) 쌍의 재정렬 점수(0~1, 참고). 순위·문턱·추천에 쓰지 않는다(S0-13, 07a 8번). 모델이 없거나 NaN 이면 None."""
    if not pairs_ or not settings()["s0"].get("rerank", True):
        return None
    try:
        import math
        from app.s2.local_models import _ce
        vals = [float(v) for v in _ce().predict(pairs_)]
        return [None if math.isnan(v) else round(v, 4) for v in vals]
    except Exception:  # noqa: BLE001
        return None


def run(conn: psycopg.Connection, application_id: int, posting: dict, level: str, reqs: list[dict]) -> dict:
    """모든 활성 짝을 실행하고 기록한다(resume_evidence·resume_similarity). 돌려주는 값은 프롬프트에 넣을 근거 묶음."""
    notes: list[str] = []
    prs = pairs(conn)
    unit_rows = U.units(conn, application_id)
    by_field: dict[str, list[dict]] = {}
    for u in unit_rows:
        by_field.setdefault(u["field"], []).append(u)
    result: dict[str, list[dict]] = {}
    for kind, p in prs.items():
        if kind == "tech_vs_hrq_req":
            continue
        hits_all = []
        for fld in PAIR_FIELDS.get(kind, []):
            for u in by_field.get(fld, []):                                         # 칸마다 따로 검색(이어 붙이지 않는다, S0-11)
                try:
                    hits = rag.search(conn, application_id, u["text"], _filters(kind, p, posting, level), p["top_k"])
                except Exception as e:  # noqa: BLE001
                    notes.append(f"dense_failed:{kind}")
                    hits = []
                if not hits:
                    notes.append(f"no_hits:{kind}:{fld}")
                rr = _rerank([(u["text"], h.text) for h in hits]) if hits else None
                if hits and (rr is None or any(v is None for v in rr)):
                    notes.append("rerank_skipped")                                  # 점수 없이 진행(S0 대체 경로 표)
                for i, h in enumerate(hits):
                    conn.execute("""INSERT INTO resume_evidence(application_id,query_kind,unit_ids,chunk_id,rank,rrf_score,bm25_rank,vec_rank,rerank_score,corpus_version)
                                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", (application_id, kind, [u["unit_id"]], h.chunk_id, h.rrf_rank, h.rrf_score, h.bm25_rank, h.vec_rank,
                                                                         rr[i] if rr else None, posting["corpus_version"]))
                    conn.execute("""INSERT INTO resume_similarity(application_id,query_kind,unit_id,source_field,source_ord,chunk_id,bm25_rank,vec_rank,rrf_score,dense_mode,corpus_version)
                                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                                 (application_id, kind, u["unit_id"], u["field"], u["ord"], h.chunk_id, h.bm25_rank, h.vec_rank, h.rrf_score, "original" if u["status"] == "original_fallback" else "summary", posting["corpus_version"]))
                    hits_all.append({"unit": u, "hit": h})
        result[kind] = hits_all
    # 업무 가능성 후보(S0-17): 프로젝트 항목 검색에서 BM25·벡터 모두 3위 안인 회사 프로젝트 청크(코드가 고른다)
    allowed = []
    for x in result.get("project_vs_project", []):
        h = x["hit"]
        top = settings()["s0"]["fit_rank_max"]
        if h.bm25_rank is not None and h.vec_rank is not None and h.bm25_rank <= top and h.vec_rank <= top:
            allowed.append({"chunk_id": h.chunk_id, "item": f"project#{x['unit']['ord'] + 1}", "unit_id": x["unit"]["unit_id"]})
    req_map = requirement_to_resume(conn, application_id, reqs, unit_rows, notes) if "tech_vs_hrq_req" in prs else {}
    return {"hits": result, "allowed": allowed, "req_to_resume": req_map, "notes": sorted(set(notes)), "units": unit_rows, "pairs": sorted(prs)}

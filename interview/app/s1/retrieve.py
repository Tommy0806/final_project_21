"""S1.hyde · S1.retrieve · 연결 문서 따라가기(CT-13~16b, 07a 2절).
- HyDE 는 검색에만 쓴다. 출제 프롬프트에는 넣지 않는다(CT-16). 이력서·지원자 코드·코드 설명은 질의에 들어가지 않는다(07a 2.1).
- 검색 대상: 단위 코드 설명서(문서 ID 가 UNT-A 로 시작) + 지원 직군의 JD 체크리스트(CRT-JDC). 필터는 직군만, 제품으로 거르지 않는다. 결과는 RRF 상위 3, 재정렬·RAG-Fusion 없음.
- 따라가기: 상위 3 단위 코드의 related 를 따라가 tier 3 공개 문서의 섹션을 문서마다 2개, 전체 6개까지. tier 2 상세판이면 paired_doc 의 공개판으로 바꾸고, 공개판이 없거나 tier 3 이 아니면 넣지 않는다."""
from __future__ import annotations

import re

import psycopg

from app.d import vocab as V
from app.llm import router
from app.prompts import s1 as P
from app.rag import search as rag
from app.s1.review import LlmBudget, pii_of
from app.settings import settings

NAME_TO_KEY = {v: k for k, v in V.ALGO_NAME_OF.items()}
LINK_LINE = re.compile(r"연결 알고리즘 유형:\s*(.+)")


def cfg() -> dict:
    return settings()["coding"]


def make_hyde(conn: psycopg.Connection, aid: int, summaries: list[dict], budget: LlmBudget) -> str:
    """가상 설명서(LLM 1회). 입력은 구조화 요약뿐이다(코드 원문 없음)."""
    text = "\n".join(f"{s['slot']}번({V.ALGO_NAME_OF.get(s.get('type'), s.get('type'))}): 사용 알고리즘 {s.get('algorithms') or '없음'}, 약점 태그 {s.get('weak_tags') or '없음'}, "
                     f"실패 그룹 {s.get('failed_groups') or '없음'}, 점수 {s.get('partial')}" for s in summaries)
    budget.take("hyde")
    raw = router.call(conn, 0, None, "s1_hyde", P.HYDE.format(summary=text), 3, pii=pii_of(conn, aid), max_tokens=700, meta={}, coding_app=aid, node="hyde")
    return str(raw.get("text") or "")[:cfg()["hyde_max_chars"]]


def job_family(conn: psycopg.Connection, aid: int) -> str:
    return conn.execute("SELECT p.job_family FROM job_postings p JOIN applications a USING(posting_code) WHERE a.application_id=%s", (aid,)).fetchone()[0]


def jd_keywords(conn: psycopg.Connection, family: str) -> list[str]:
    """지원 직무의 JD 역량 키워드(BM25 질의에만 들어간다). DB 에서 읽는다."""
    rows = conn.execute("SELECT chunk_text FROM doc_chunks WHERE doc_id=%s", (f"CRT-JDC-{family}",)).fetchall()
    out: list[str] = []
    for (t,) in rows:
        m = re.search(r"역량 키워드:\s*(.+)", t)
        if m:
            out += [x.strip() for x in m.group(1).split(",")][:3]
    return out[:cfg()["jd_keywords_max"]]


def hit_types(conn: psycopg.Connection, hit: rag.Hit) -> set[str]:
    """검색된 항목의 알고리즘 유형: 단위 코드는 algo 칸, JD 항목은 '연결 알고리즘 유형' 줄."""
    if hit.doc_id.startswith("UNT-A"):
        r = conn.execute("SELECT algo FROM doc_chunks WHERE chunk_id=%s", (hit.chunk_id,)).fetchone()
        return {r[0]} if r and r[0] in V.ALGO_KEYS else set()
    m = LINK_LINE.search(hit.text)
    if not m:
        return set()
    keys = set()
    for name in re.split(r"[,、]", m.group(1)):
        k = NAME_TO_KEY.get(name.strip())
        if k:
            keys.add(k)
    return keys


def search_units(conn: psycopg.Connection, aid: int, hyde: str, summaries: list[dict], needed: list[str], extra: str = "") -> dict:
    """검색 1회(RRF 상위 3). 돌려주는 값: {hits:[{chunk_id, doc_id, types, heading}], top_types, query_len}."""
    tags = sorted({t for s in summaries for t in s.get("weak_tags", [])})
    algos = sorted({a for s in summaries for a in s.get("algorithms", [])})
    needed_names = [V.ALGO_NAME_OF[k] for k in needed if k in V.ALGO_NAME_OF]
    fails = [f"그룹{g}" for s in summaries for g in s.get("failed_groups", [])]
    vec = " ".join([hyde, " ".join(tags), " ".join(V.ALGO_NAME_OF.get(a, a) for a in algos), " ".join(needed_names), extra]).strip()
    fam = job_family(conn, aid)
    bm = " ".join(tags + [V.ALGO_NAME_OF.get(a, a) for a in algos] + fails + needed_names + jd_keywords(conn, fam))
    f = rag.Filters(dept=fam, doc_id_prefixes=["UNT-A", "CRT-JDC"], tiers=[0])
    allhits = rag.search(conn, aid, vec or "알고리즘", f, k=max(cfg()["search_record_k"], cfg()["search_k"]), weak_query_for_bm25=bm or None)   # 상위 10 까지 기록하고 상위 3 만 쓴다(관리자 화면 UI-267)
    hits = allhits[: cfg()["search_k"]]
    out = [{"chunk_id": h.chunk_id, "doc_id": h.doc_id, "heading": h.heading, "types": sorted(hit_types(conn, h)), "related": list(h.related or [])} for h in hits]
    top10 = [{"chunk_id": h.chunk_id, "doc_id": h.doc_id, "heading": h.heading, "rrf_rank": h.rrf_rank, "rrf_score": round(h.rrf_score, 5), "bm25_rank": h.bm25_rank, "vec_rank": h.vec_rank} for h in allhits]
    return {"hits": out, "top_types": sorted({t for h in out for t in h["types"]}), "family": fam, "top10": top10, "queries": {"vector": vec, "bm25": bm}}


def applicant_level(conn: psycopg.Connection, aid: int) -> str | None:
    """지원자의 평가 레벨: 1차의 경력 판정(screening_filters career_band 의 eval_level). 없으면 공고 레벨이 하나일 때 그 레벨, 아니면 None(레벨로 거르지 않음)."""
    r = conn.execute("SELECT detail->>'eval_level' FROM screening_filters WHERE application_id=%s AND rule='career_band'", (aid,)).fetchone()
    if r and r[0]:
        return r[0]
    p = conn.execute("SELECT p.career_levels FROM applications a JOIN job_postings p USING(posting_code) WHERE a.application_id=%s", (aid,)).fetchone()
    return p[0][0] if p and p[0] and len(p[0]) == 1 else None


def follow_related(conn: psycopg.Connection, aid: int, search_result: dict, summaries: list[dict], hyde: str) -> list[dict]:
    """상위 3 단위 코드의 related → 공개 tier 3 문서의 섹션(문서마다 2개, 전체 최대 6개). 돌려주는 값: [{doc_id, chunk_id, heading, text}]."""
    max_total, per_doc = cfg()["related_max_sections"], cfg()["related_per_doc"]
    fam = search_result["family"]
    level = applicant_level(conn, aid)
    query = " ".join([hyde] + [t for s in summaries for t in s.get("weak_tags", [])]) or "알고리즘 업무 상황"
    seen_docs: list[str] = []
    for h in search_result["hits"]:
        if not h["doc_id"].startswith("UNT-A"):
            continue
        for rel in h["related"]:
            doc = _public_doc(conn, rel)
            if doc and doc not in seen_docs:
                seen_docs.append(doc)
    out: list[dict] = []
    for doc in seen_docs:
        if len(out) >= max_total:
            break
        f = rag.Filters(dept=fam, doc_ids=[doc], tiers=[3], level=level)         # stages 필터는 적용하지 않는다. 레벨은 07a 2.3(11-24)
        for h in rag.search(conn, aid, query, f, k=per_doc):
            if h.tier == 3 and len(out) < max_total:
                out.append({"doc_id": h.doc_id, "chunk_id": h.chunk_id, "heading": h.heading, "text": h.text})
    return out


def _public_doc(conn: psycopg.Connection, doc_id: str) -> str | None:
    """related 가 가리키는 문서를 공개(tier 3) 문서로 바꾼다. tier 2 상세판이면 paired_doc 의 공개판, 없거나 tier 3 이 아니면 None."""
    r = conn.execute("SELECT tier, paired_doc FROM company_docs WHERE doc_id=%s AND is_active", (doc_id,)).fetchone()
    if not r:
        return None
    if r[0] == 3:
        return doc_id
    if r[0] == 2 and r[1]:
        p = conn.execute("SELECT tier FROM company_docs WHERE doc_id=%s AND is_active", (r[1],)).fetchone()
        return r[1] if p and p[0] == 3 else None
    return None

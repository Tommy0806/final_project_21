"""검색 엔진 하나: search(application_id, 질의, 필터) = 메타 필터 → BM25(kiwipiepy) ∥ bge-m3 → RRF(k=60).
- 코퍼스 판은 지원 건 → 공고에서 읽는다. 호출자는 판을 정할 수 없다(R11, IV-31).
- application_id 가 없으면 예외(LG-55).
- 재정렬·CE 는 쓰지 않는다(FR-79). 유사도·RRF 점수는 문서를 고르는 데만 쓴다(07a 0절 8번).
- RAG-Fusion 은 화상 꼬리 1·2 에서만(07장 7.2, RAG-20): fused_search() 가 개념마다 search() 를 부르고 RRF 로 합친다.
  쓸지 말지는 설정 s2.tail_fusion.enabled(11-23부터 켬)와 라우터(개념 수, RC-12)가 정한다. 이 파일의 search() 자체는 바뀌지 않는다.
- RC-47: 질의 모델(corpus.embed_model)과 다른 모델로 만든 청크 벡터는 벡터 비교에서 뺀다(BM25 에는 남는다). 뺀 수는 결과의
  embed_mismatch 에 남기고 로그에 embed_model_mismatch 로 적는다."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache

import ollama
import psycopg
from kiwipiepy import Kiwi
from rank_bm25 import BM25Okapi

from app.service import embed_check
from app.settings import settings

log = logging.getLogger("rag.search")


@dataclass
class Filters:
    tiers: list[int] | None = None
    stage: str | None = None              # '2차' 등: stages 에 포함된 청크만
    dept: str | None = None               # 지원 직군
    ct_band: str | None = None
    topic: str | None = None
    doc_types: list[str] | None = None
    doc_id_prefixes: list[str] | None = None   # 예: ['UNT-A'] (doc_type 이 아니라 ID 접두어로 거른다)
    doc_ids: list[str] | None = None
    exclude_doc_ids: list[str] = field(default_factory=list)
    exclude_prefixes: list[str] = field(default_factory=list)   # 예: ['PUB-']
    visibility: list[str] | None = None   # section_visibility (tier 1·2)
    exclude_internal: bool = True
    level: str | None = None              # '신입' 등: 청크의 level 에 포함된 것만
    exclude_secs: list[str] = field(default_factory=list)   # 예: ['s2'] (옛 요건 문단)


@dataclass
class Hit:
    chunk_id: str
    doc_id: str
    tier: int
    topic: str | None
    heading: str
    text: str
    visibility: str | None
    related: list[str]
    rrf_rank: int
    rrf_score: float
    bm25_rank: int | None
    vec_rank: int | None
    filter_ok: bool = True
    sources: list = field(default_factory=list)   # RAG-Fusion: [(개념 번호, 그 개념 검색의 순위)]. 보통 검색은 비어 있다


class Hits(list):
    """search() 결과. 목록처럼 쓴다. RC-47 기록: 질의 모델 이름과 벡터 비교에서 뺀 청크 수."""
    query_model: str = ""
    embed_mismatch: int = 0


@lru_cache
def _kiwi() -> Kiwi:
    return Kiwi()


_KEEP = ("NN", "VV", "VA", "SL", "SN", "XR")


def tokenize(text: str) -> list[str]:
    return [t.form.lower() for t in _kiwi().tokenize(text) if t.tag.startswith(_KEEP)]


@lru_cache(maxsize=8192)
def _tok_cached(chunk_id: str, text: str) -> tuple[str, ...]:
    return tuple(tokenize(text))


def _where(f: Filters, seq: int) -> tuple[str, list]:
    cl = ["cv.seq <= %s", "d.is_active",
          # 확인 전 문서는 어느 단계의 검색에도 나오지 않는다(DOC-56). 대체된 문서는 공고의 판이 대체 판 이상이면 뺀다(DOC-59a)
          "(d.run_id IS NULL OR EXISTS(SELECT 1 FROM doc_runs r WHERE r.run_id=d.run_id AND r.confirm_status='confirmed'))",
          "(d.superseded_from_version IS NULL OR %s < (SELECT v.seq FROM corpus_versions v WHERE v.corpus_version=d.superseded_from_version))"]
    p: list = [seq, seq]
    if f.exclude_internal:
        cl.append("d.disclosure <> 'internal'")
    if f.tiers is not None:
        cl.append("d.tier = ANY(%s)"); p.append(f.tiers)
    if f.stage:
        cl.append("%s = ANY(d.stages)"); p.append(f.stage)
    if f.dept:
        cl.append("%s = ANY(c.dept)"); p.append(f.dept)
    if f.level:
        cl.append("%s = ANY(c.level)"); p.append(f.level)
    if f.exclude_secs:
        cl.append("NOT (c.sec = ANY(%s))"); p.append(f.exclude_secs)
    if f.ct_band:
        cl.append("c.ct_band = %s"); p.append(f.ct_band)
    if f.topic:
        cl.append("c.topic = %s"); p.append(f.topic)
    if f.doc_types:
        cl.append("d.doc_type = ANY(%s)"); p.append(f.doc_types)
    if f.doc_id_prefixes:
        cl.append("(" + " OR ".join(["d.doc_id LIKE %s"] * len(f.doc_id_prefixes)) + ")")
        p += [x + "%" for x in f.doc_id_prefixes]
    if f.doc_ids:
        cl.append("d.doc_id = ANY(%s)"); p.append(f.doc_ids)
    if f.exclude_doc_ids:
        cl.append("NOT (d.doc_id = ANY(%s))"); p.append(f.exclude_doc_ids)
    for x in f.exclude_prefixes:
        cl.append("d.doc_id NOT LIKE %s"); p.append(x + "%")
    if f.visibility:
        cl.append("c.section_visibility = ANY(%s)"); p.append(f.visibility)
    return " AND ".join(cl), p


def posting_corpus_version(conn: psycopg.Connection, application_id: int) -> tuple[str, int]:
    row = conn.execute(
        """SELECT p.corpus_version, cv.seq FROM applications a
           JOIN job_postings p ON p.posting_code=a.posting_code
           JOIN corpus_versions cv ON cv.corpus_version=p.corpus_version
           WHERE a.application_id=%s""", (application_id,)).fetchone()
    if not row:
        raise LookupError("공고에 코퍼스 판이 고정되어 있지 않다")
    return row[0], row[1]


def embed_query(text: str) -> list[float]:
    return ollama.embed(model=settings()["corpus"]["embed_model"], input=[text])["embeddings"][0]


def search(conn: psycopg.Connection, application_id: int | None, query: str, filters: Filters, k: int,
           *, weak_query_for_bm25: str | None = None) -> list[Hit]:
    if application_id is None:
        raise ValueError("application_id 없는 검색 호출은 허용되지 않는다 (LG-55)")
    cfg = settings()["search"]
    _, seq = posting_corpus_version(conn, application_id)
    where, params = _where(filters, seq)
    base = f"""FROM doc_chunks c JOIN company_docs d ON d.doc_id=c.doc_id
               JOIN corpus_versions cv ON cv.corpus_version=c.first_version WHERE {where}"""
    # 벡터 쪽: 필터 안에서 코사인 거리 순 상위 N. 질의와 같은 모델의 벡터만 비교한다(RC-47)
    qmodel = embed_check.query_model()
    qv = str(embed_query(query))
    # 11-23: HNSW 근사 색인은 표 통계(자동 ANALYZE)에 따라 쓰이거나 안 쓰여 같은 질의의 순위가 달라졌다. exact_vector 이면
    # 정렬식을 색인이 받을 수 없는 꼴(+ 0)로 써서 언제나 정확한 거리 순서로 고른다(세션 설정을 바꾸지 않는다)
    order = "(c.embedding <=> %s::vector) + 0" if cfg.get("exact_vector", True) else "c.embedding <=> %s::vector"
    vec_rows = conn.execute(
        f"SELECT c.chunk_id {base} AND c.embedding IS NOT NULL AND c.embed_model = %s ORDER BY {order} LIMIT %s",
        params + [qmodel, qv, cfg["candidates_per_arm"]]).fetchall()
    mismatch = conn.execute(
        f"SELECT count(*) {base} AND c.embedding IS NOT NULL AND c.embed_model IS DISTINCT FROM %s", params + [qmodel]).fetchone()[0]
    if mismatch:
        log.warning("%s: 질의 %s 와 다른 모델(또는 모델 이름 없음)의 청크 %d개를 벡터 비교에서 뺐다", embed_check.CODE, qmodel, mismatch)

    def done(xs: list[Hit]) -> Hits:
        out = Hits(xs)
        out.query_model, out.embed_mismatch = qmodel, int(mismatch)
        return out
    # BM25 쪽: 필터를 통과한 청크 전체를 형태소로 쪼개 점수 매김(색인은 DB에 두지 않는다, DB-12)
    pool = conn.execute(
        f"SELECT c.chunk_id, c.heading, c.chunk_text {base}", params).fetchall()
    if not pool:
        return done([])
    corpus = [list(_tok_cached(cid, h + " " + t)) for cid, h, t in pool]
    bm = BM25Okapi(corpus)
    qt = tokenize(weak_query_for_bm25 or query)
    scores = bm.get_scores(qt) if qt else [0.0] * len(pool)
    order = sorted(range(len(pool)), key=lambda i: -scores[i])
    bm_rank = {pool[i][0]: r + 1 for r, i in enumerate(order[: cfg["candidates_per_arm"]]) if scores[i] > 0}
    vec_rank = {cid: r + 1 for r, (cid,) in enumerate(vec_rows)}
    rrf_k = cfg["rrf_k"]
    fused: dict[str, float] = {}
    for cid in set(bm_rank) | set(vec_rank):
        fused[cid] = (1 / (rrf_k + bm_rank[cid]) if cid in bm_rank else 0) + (1 / (rrf_k + vec_rank[cid]) if cid in vec_rank else 0)
    # 11-24: 같은 점수는 (더 잘한 쪽 순위, chunk_id)로 가른다. 전에는 파이썬 set 순회 순서(실행마다 다름)를 따라 같은 질의의 순위가 바뀌었다
    best = {c: min(bm_rank.get(c, 10 ** 9), vec_rank.get(c, 10 ** 9)) for c in fused}
    top = sorted(fused, key=lambda c: (-fused[c], best[c], c))[:k]
    if not top:
        return done([])
    rows = {r[0]: r for r in conn.execute(
        """SELECT c.chunk_id, c.doc_id, d.tier, c.topic, c.heading, c.chunk_text, c.section_visibility, c.related
           FROM doc_chunks c JOIN company_docs d ON d.doc_id=c.doc_id WHERE c.chunk_id = ANY(%s)""", (top,)).fetchall()}
    return done([Hit(cid, rows[cid][1], rows[cid][2], rows[cid][3], rows[cid][4], rows[cid][5], rows[cid][6], rows[cid][7],
                     i + 1, fused[cid], bm_rank.get(cid), vec_rank.get(cid)) for i, cid in enumerate(top)])


def fused_search(conn: psycopg.Connection, application_id: int | None, queries: list[str], filters: Filters, k: int, *,
                 per_query_k: int, weak_suffix: str = "") -> Hits:
    """RAG-Fusion(07장 7.2, RAG-20): 질의(개념)마다 search() 를 따로 부르고, 각 결과의 순위를 RRF(k = search.rrf_k)로 합쳐 상위 k.
    판·필터는 search() 와 같다(R11: 판은 지원 건에서 읽는다). 점수로 버리지 않고 순위로만 고른다(RC-05).
    같은 점수는 (가장 좋은 개념 순위, 처음 나온 순서)로 가른다."""
    rrf_k = settings()["search"]["rrf_k"]
    score: dict[str, float] = {}
    first: dict[str, Hit] = {}
    best: dict[str, int] = {}
    order: list[str] = []
    mismatch, qmodel = 0, ""
    for qi, q in enumerate(queries):
        hits = search(conn, application_id, q, filters, per_query_k, weak_query_for_bm25=q + " " + weak_suffix)   # 꼬리의 보통 검색과 같은 방식(질의 + 에이전트 말)
        mismatch, qmodel = max(mismatch, getattr(hits, "embed_mismatch", 0)), getattr(hits, "query_model", qmodel)
        for h in hits:
            if h.chunk_id not in first:
                first[h.chunk_id] = h
                h.sources = []
                order.append(h.chunk_id)
            score[h.chunk_id] = score.get(h.chunk_id, 0.0) + 1 / (rrf_k + h.rrf_rank)
            best[h.chunk_id] = min(best.get(h.chunk_id, h.rrf_rank), h.rrf_rank)
            first[h.chunk_id].sources.append((qi, h.rrf_rank))
    top = sorted(order, key=lambda c: (-score[c], best[c], order.index(c)))[:k]
    out = Hits()
    for i, cid in enumerate(top):
        h = first[cid]
        h.rrf_rank, h.rrf_score = i + 1, score[cid]
        out.append(h)
    out.query_model, out.embed_mismatch = qmodel, mismatch
    return out


def posting_forbid_words(conn: psycopg.Connection, application_id: int) -> list[str]:
    """공고에 고정된 코퍼스 판(R11) 안의 기밀(tier 1·2) 청크 금지어 전부. 1·2번·본 질문의 금지어 검사(IV-42)에 쓴다.
    게시 뒤 편입된 문서의 금지어는 들어가지 않는다. 검색에서 빠지는 문서(확인 대기·internal·대체됨)의 금지어도 넣는다(더 많이 막는 쪽)."""
    _, seq = posting_corpus_version(conn, application_id)
    rows = conn.execute(
        """SELECT c.forbid FROM doc_chunks c JOIN company_docs d ON d.doc_id=c.doc_id
           JOIN corpus_versions cv ON cv.corpus_version=c.first_version
           WHERE cv.seq <= %s AND d.tier IN (1, 2)""", (seq,)).fetchall()
    return sorted({w for (f,) in rows for w in (f or []) if w})

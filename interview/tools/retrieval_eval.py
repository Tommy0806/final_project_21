"""검색 품질 평가: eval_set_v1.json 의 사례를 실제 공용 검색 search()(app/rag/search.py)에 그대로 넣고 recall@k·hit@1·MRR·nDCG@k 를 잰다.

- 읽기만 한다. 연결을 읽기 전용(default_transaction_read_only)으로 열어 DB 에 쓰지 않는다. 검색 코드는 고치지 않고 불러 쓴다.
- LLM 을 부르지 않는다. 질의 임베딩만 search() 가 쓰는 모델(corpus.embed_model, Ollama bge-m3)로 만든다.
- LangSmith 추적은 끈다(환경변수를 false 로 먼저 둔다. .env 는 이미 정한 값을 덮지 않는다).
- 설정은 파일을 고치지 않고 이 프로세스 안에서만 바꾼다(--fusion, --exact-vector).

사용(interview 폴더에서):
  python tools/retrieval_eval.py --db postgresql://postgres:1234@localhost:5434/interview
  python tools/retrieval_eval.py --db ... --fusion on --exact-vector off --scope s2_tail1 --out data/retrieval_eval/<이름>

--fusion on: 꼬리(s2_tail1·s2_tail2) 사례를 toolbox 와 같은 fused_search() 로 돌린다. 단 시스템의 개념 나누기는 사내 LLM 이므로
  여기서는 LLM 없이 문장 나누기(정해진 규칙)로 대신한다. 개념 수가 tail_fusion.min_concepts 미만이면 시스템처럼 보통 검색으로 간다.
  그래서 --fusion on 숫자는 '실제 Fusion' 이 아니라 'fused_search 경로 + 문장 단위 질의' 의 숫자다(README 참고).
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import pathlib
import re
import statistics as st
import sys
import time
from collections import defaultdict

for _k in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"):
    os.environ[_k] = "false"
os.environ.pop("TRACE_TESTS", None)

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEFAULT_SET = ROOT / "data" / "retrieval_eval" / "eval_set_v1.json"
TAIL_SCOPES = ("s2_tail1", "s2_tail2")
METRICS = ("recall", "success", "hit1", "mrr", "ndcg", "precision")


# ---------------------------------------------------------------------- 지표(순수 함수, DB 없이 시험한다)
def dedupe(xs: list[str]) -> list[str]:
    out: list[str] = []
    for x in xs:
        if x not in out:
            out.append(x)
    return out


def score(ranked: list[str], gold: set[str], k: int) -> dict:
    """ranked = 검색 결과 순서대로의 ID(문서 단위면 문서 ID 를 처음 나온 순서로 중복 없이). gold = 정답 ID 집합.
    recall@k = 상위 k 안의 정답 수 / 정답 수, success@k = 상위 k 안에 정답이 하나라도, hit@1 = 1위가 정답,
    MRR = 1 / 첫 정답의 순위(없으면 0), nDCG@k = 이진 관련도(1/log2(순위+1)), 이상값은 min(정답 수, k)개가 앞에 있을 때,
    precision@k = 상위 k 안의 정답 수 / k."""
    top = ranked[:k]
    rel = [1 if x in gold else 0 for x in top]
    n_hit = sum(rel)
    first = next((i + 1 for i, x in enumerate(ranked) if x in gold), None)
    dcg = sum(r / math.log2(i + 2) for i, r in enumerate(rel))
    idcg = sum(1 / math.log2(i + 2) for i in range(min(len(gold), k)))
    return {"recall": (n_hit / len(gold)) if gold else 0.0, "success": 1.0 if n_hit else 0.0, "hit1": 1.0 if top and top[0] in gold else 0.0,
            "mrr": (1 / first) if first and first <= k else 0.0, "ndcg": (dcg / idcg) if idcg else 0.0, "precision": n_hit / k if k else 0.0}


def aggregate(rows: list[dict]) -> dict:
    if not rows:
        return {"n": 0}
    out = {"n": len(rows)}
    for m in METRICS:
        out[m] = round(st.mean(r[m] for r in rows), 3)
    return out


def split_sentences(text: str, min_chars: int, max_n: int) -> list[str]:
    """--fusion on 의 개념 대신: 문장 끝(. ! ? 다.) 에서 나눈다. 짧은 문장·중복은 버리고 앞에서 max_n 개."""
    parts = re.split(r"(?<=[.!?])\s+|\n+", text or "")
    out: list[str] = []
    for p in parts:
        p = re.sub(r"\s+", " ", p).strip()
        if len(p) >= min_chars and p not in out:
            out.append(p)
    return out[:max_n]


def validate_case(c: dict) -> list[str]:
    """묶음 파일의 한 사례가 갖춰야 할 칸. 시험(test_retrieval_eval)과 도구가 같이 쓴다."""
    need = ["id", "scope", "query", "query_source", "filters", "k", "application_id", "gold_doc_ids", "gold_rule", "status", "gold_level"]
    errs = [f"{c.get('id')}: {f} 없음" for f in need if f not in c]
    if errs:
        return errs
    if not str(c["query"]).strip():
        errs.append(f"{c['id']}: 질의가 비었다")
    if not c["gold_doc_ids"]:
        errs.append(f"{c['id']}: 문서 정답이 비었다")
    if c["gold_level"] == "chunk" and not c.get("gold_chunk_ids"):
        errs.append(f"{c['id']}: 섹션 단위인데 섹션 정답이 없다")
    if not isinstance(c["k"], int) or c["k"] < 1:
        errs.append(f"{c['id']}: k 가 잘못됐다")
    if not str(c["query_source"]).startswith(("real:", "synthetic:")):
        errs.append(f"{c['id']}: query_source 는 real: 또는 synthetic: 으로 시작한다")
    if c["status"] != "draft-needs-owner-review" and not str(c["status"]).startswith("owner-reviewed"):
        errs.append(f"{c['id']}: status 값이 잘못됐다")
    return errs


# ---------------------------------------------------------------------- 실행
def run_case(conn, case: dict, fusion: bool) -> dict:
    from app.rag import search as rag
    from app.settings import settings

    f = rag.Filters(**case["filters"])
    aid, k, q = case["application_id"], case["k"], case["query"]
    bm = case.get("bm25_query")
    fz = None
    t0 = time.time()
    # k+1 개를 받아 앞 k 개를 쓴다. 정렬 뒤 자르는 것이라 결과는 k 로 부른 것과 같고, k 번째와 k+1 번째의 점수가 같은지(자르는 자리의 동점) 볼 수 있다
    if fusion and case["scope"] in TAIL_SCOPES:
        fc = settings()["s2"]["tail_fusion"]
        qs = split_sentences(q, fc["concept_min_chars"], fc["max_concepts"])
        fz = {"concepts": len(qs), "used": len(qs) >= fc["min_concepts"], "split": "sentence(no LLM)"}
        if fz["used"]:
            more = rag.fused_search(conn, aid, qs, f, k + 1, per_query_k=fc["per_concept_k"], weak_suffix="")
        else:
            more = rag.search(conn, aid, q, f, k + 1, weak_query_for_bm25=bm)
    else:
        more = rag.search(conn, aid, q, f, k + 1, weak_query_for_bm25=bm)
    ms = int((time.time() - t0) * 1000)
    hits = list(more)[:k]
    scores = [round(h.rrf_score, 9) for h in more]
    tie_at_cut = len(scores) > k and scores[k - 1] == scores[k]
    ties_in_topk = sum(1 for i in range(1, len(hits)) if scores[i] == scores[i - 1])

    # 정답이 이 필터 안에 들어올 수 있는가(들어올 수 없으면 검색이 아니라 필터·정답 규칙의 문제)
    _, seq = rag.posting_corpus_version(conn, aid)
    where, params = rag._where(f, seq)
    base = f"FROM doc_chunks c JOIN company_docs d ON d.doc_id=c.doc_id JOIN corpus_versions cv ON cv.corpus_version=c.first_version WHERE {where}"
    pool = conn.execute(f"SELECT count(*), count(DISTINCT c.doc_id) {base}", params).fetchone()
    gold_docs = set(case["gold_doc_ids"])
    gold_chunks = set(case.get("gold_chunk_ids") or [])
    reach_docs = {r[0] for r in conn.execute(f"SELECT DISTINCT c.doc_id {base} AND c.doc_id = ANY(%s)", params + [sorted(gold_docs)]).fetchall()}
    reach_chunks = {r[0] for r in conn.execute(f"SELECT c.chunk_id {base} AND c.chunk_id = ANY(%s)", params + [sorted(gold_chunks)]).fetchall()} if gold_chunks else set()

    chunk_rank = [h.chunk_id for h in hits]
    doc_rank = dedupe([h.doc_id for h in hits])
    res = {"id": case["id"], "scope": case["scope"], "source": case["query_source"].split(":", 1)[0], "query_source": case["query_source"],
           "application_id": aid, "k": k, "gold_level": case["gold_level"], "ms": ms, "fusion": fz,
           "pool_chunks": pool[0], "pool_docs": pool[1], "gold_docs": sorted(gold_docs), "gold_docs_in_pool": sorted(reach_docs),
           "gold_chunks_n": len(gold_chunks), "gold_chunks_in_pool": len(reach_chunks),
           "hits": [{"rank": h.rrf_rank, "chunk_id": h.chunk_id, "doc_id": h.doc_id, "heading": h.heading, "bm25_rank": h.bm25_rank, "vec_rank": h.vec_rank,
                     "rrf": round(h.rrf_score, 5), "gold_doc": h.doc_id in gold_docs, "gold_chunk": h.chunk_id in gold_chunks} for h in hits],
           "embed_mismatch": getattr(more, "embed_mismatch", 0), "tie_at_cut": tie_at_cut, "ties_in_topk": ties_in_topk,
           "doc": score(doc_rank, gold_docs, k)}
    # 문서 단위 ranked 는 상위 k 개 hit 안의 서로 다른 문서들이다(같은 문서의 섹션이 여럿이면 하나로 센다)
    if gold_chunks:
        res["chunk"] = score(chunk_rank, gold_chunks, k)
    res["primary"] = res["chunk"] if case["gold_level"] == "chunk" else res["doc"]
    # 기록과 같은 결과가 나오는가(같은 질의·필터를 다시 돌린 재현 확인. 정답이 아니다)
    rec = case.get("recorded_top10") or case.get("recorded_hits")
    if rec:
        res["replay_same_topk"] = chunk_rank[:k] == rec[:k]                 # 순서까지 같은가
        res["replay_same_set"] = set(chunk_rank[:k]) == set(rec[:k])        # 순서는 달라도 같은 것들인가(동점 순서는 실행마다 다를 수 있다)
        res["recorded_topk"] = rec[:k]
    return res


def summarize(results: list[dict], meta: dict) -> tuple[dict, str]:
    by_scope: dict[str, list] = defaultdict(list)
    by_scope_src: dict[tuple, list] = defaultdict(list)
    for r in results:
        by_scope[r["scope"]].append(r["primary"])
        by_scope_src[(r["scope"], r["source"])].append(r["primary"])
    summ = {"meta": meta, "overall": aggregate([r["primary"] for r in results]),
            "overall_real": aggregate([r["primary"] for r in results if r["source"] == "real"]),
            "overall_synthetic": aggregate([r["primary"] for r in results if r["source"] == "synthetic"]),
            "macro_over_scopes": {m: round(st.mean(aggregate(v)[m] for v in by_scope.values()), 3) for m in METRICS} if by_scope else {},
            "by_scope": {s: aggregate(v) for s, v in sorted(by_scope.items())},
            "by_scope_source": {f"{s}|{src}": aggregate(v) for (s, src), v in sorted(by_scope_src.items())},
            "gold_not_in_pool": [r["id"] for r in results if set(r["gold_docs"]) - set(r["gold_docs_in_pool"])],
            "replay_order_mismatch": [r["id"] for r in results if r.get("replay_same_topk") is False],
            "replay_set_mismatch": [r["id"] for r in results if r.get("replay_same_set") is False],
            "tie_at_cut": [r["id"] for r in results if r["tie_at_cut"]],
            "cases_with_ties_in_topk": [r["id"] for r in results if r["ties_in_topk"]],
            "pythonhashseed": os.environ.get("PYTHONHASHSEED"),
            "embed_mismatch_total": sum(r["embed_mismatch"] for r in results)}
    L = [f"# 검색 평가 결과 ({meta['started']})", "",
         f"- 묶음: `{meta['eval_set']}` (사례 {len(results)}개, 상태 {meta['set_status']})",
         f"- 설정: fusion={meta['fusion']}, exact_vector={meta['exact_vector']}, embed_model={meta['embed_model']}, rrf_k={meta['rrf_k']}, candidates_per_arm={meta['candidates_per_arm']}",
         "- **정답은 메타데이터에서 기계적으로 뽑은 초안이다. 계정주 검토 전에는 이 숫자를 믿지 않는다.**", "",
         "## 범위별(주 단위: 각 사례의 gold_level)", "",
         "| 범위 | 출처 | n | recall@k | success@k | hit@1 | MRR | nDCG@k | precision@k |", "|---|---|---|---|---|---|---|---|---|"]
    for key, a in summ["by_scope_source"].items():
        s, src = key.split("|")
        L.append(f"| {s} | {src} | {a['n']} | {a['recall']} | {a['success']} | {a['hit1']} | {a['mrr']} | {a['ndcg']} | {a['precision']} |")
    for name, a in (("전체", summ["overall"]), ("전체·실제", summ["overall_real"]), ("전체·합성", summ["overall_synthetic"])):
        if a.get("n"):
            L.append(f"| **{name}** | | {a['n']} | {a['recall']} | {a['success']} | {a['hit1']} | {a['mrr']} | {a['ndcg']} | {a['precision']} |")
    L += ["", f"범위 평균(macro): {json.dumps(summ['macro_over_scopes'], ensure_ascii=False)}", "",
          f"- 정답 문서가 필터 밖에 있는 사례: {summ['gold_not_in_pool'] or '없음'}",
          f"- 기록과 다시 돌린 상위 k 의 순서가 다른 사례: {summ['replay_order_mismatch'] or '없음'} / 구성까지 다른 사례: {summ['replay_set_mismatch'] or '없음'}",
          f"- RRF 동점이 상위 k 안에 있는 사례: {summ['cases_with_ties_in_topk'] or '없음'}",
          f"- 자르는 자리(k 번째 = k+1 번째)가 동점인 사례: {summ['tie_at_cut'] or '없음'} (search() 는 동점 순서를 정하지 않아 실행마다 달라질 수 있다. PYTHONHASHSEED={summ['pythonhashseed']})",
          f"- 벡터 비교에서 뺀 다른 모델 청크 수 합계(RC-47): {summ['embed_mismatch_total']}", "",
          "## 사례별", "", "| 사례 | 범위 | 출처 | k | 정답 수 | 필터 안 정답 | 1위 | 상위 k 의 정답 | recall | MRR | 재현 |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        lvl = r["gold_level"]
        n_gold = r["gold_chunks_n"] if lvl == "chunk" else len(r["gold_docs"])
        in_pool = r["gold_chunks_in_pool"] if lvl == "chunk" else len(r["gold_docs_in_pool"])
        top1 = r["hits"][0]["chunk_id"] if r["hits"] else "-"
        got = sum(1 for h in r["hits"] if (h["gold_chunk"] if lvl == "chunk" else h["gold_doc"]))
        rp = "-" if "replay_same_topk" not in r else ("같음" if r["replay_same_topk"] else ("순서만 다름" if r["replay_same_set"] else "다름"))
        if r["tie_at_cut"]:
            rp += " (자르는 자리 동점)"
        L.append(f"| {r['id']} | {r['scope']} | {r['source']} | {r['k']} | {n_gold} | {in_pool} | {top1} | {got} | {r['primary']['recall']:.2f} | {r['primary']['mrr']:.2f} | {rp} |")
    return summ, "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser(description="공용 검색 search() 품질 평가(읽기 전용, LLM 없음)")
    ap.add_argument("--db", required=True, help="데모 DB 주소. .env 를 읽지 않으므로 직접 넘긴다")
    ap.add_argument("--set", default=str(DEFAULT_SET), help="평가 묶음 JSON")
    ap.add_argument("--out", default=None, help="결과 폴더. 기본 data/retrieval_eval/<시각>")
    ap.add_argument("--fusion", choices=["on", "off"], default="off", help="꼬리 범위를 fused_search 경로로(문장 나누기, LLM 없음)")
    ap.add_argument("--exact-vector", choices=["on", "off"], default=None, help="search.exact_vector 를 이 실행 안에서만 바꾼다(기본: 설정 파일 값)")
    ap.add_argument("--scope", action="append", help="이 범위만(여러 번 줄 수 있다)")
    a = ap.parse_args()

    os.environ["DATABASE_URL"] = a.db          # 이 프로세스 안에서만. .env 의 값을 쓰지 않는다
    import psycopg
    from app.settings import settings

    scfg = settings()["search"]
    if a.exact_vector is not None:
        scfg["exact_vector"] = a.exact_vector == "on"
    data = json.loads(pathlib.Path(a.set).read_text(encoding="utf-8"))
    errs = [e for c in data["cases"] for e in validate_case(c)]
    if errs:
        sys.exit("묶음 파일 오류:\n" + "\n".join(errs))
    cases = [c for c in data["cases"] if not a.scope or c["scope"] in a.scope]
    started = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = pathlib.Path(a.out) if a.out else ROOT / "data" / "retrieval_eval" / started
    out.mkdir(parents=True, exist_ok=True)
    meta = {"started": started, "eval_set": str(pathlib.Path(a.set).resolve().relative_to(ROOT)) if pathlib.Path(a.set).resolve().is_relative_to(ROOT) else a.set,
            "set_status": data.get("status"), "fusion": a.fusion, "exact_vector": scfg.get("exact_vector", True),
            "embed_model": settings()["corpus"]["embed_model"], "rrf_k": scfg["rrf_k"], "candidates_per_arm": scfg["candidates_per_arm"],
            "tail_fusion": settings()["s2"]["tail_fusion"] if a.fusion == "on" else None, "scopes": a.scope}
    results = []
    with psycopg.connect(a.db) as conn:
        conn.execute("SET default_transaction_read_only = on")   # 이 연결로는 어떤 쓰기도 되지 않는다
        conn.commit()
        for c in cases:
            r = run_case(conn, c, a.fusion == "on")
            conn.rollback()                                       # 읽기만 했으니 되돌릴 것도 없다(트랜잭션을 길게 잡지 않는다)
            results.append(r)
            print(f"{r['id']:<16} {r['scope']:<11} recall={r['primary']['recall']:.2f} mrr={r['primary']['mrr']:.2f} {r['ms']}ms", flush=True)
    summ, md = summarize(results, meta)
    (out / "results.json").write_text(json.dumps({"summary": summ, "cases": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "summary.md").write_text(md, encoding="utf-8")
    print(md)
    print("결과:", out)


if __name__ == "__main__":
    main()

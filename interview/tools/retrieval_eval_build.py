"""검색 품질 평가 묶음(eval_set_v1.json) 만들기. 읽기만 한다(DB 쓰기 없음, LLM·임베딩 호출 없음).

정답(gold)은 코퍼스 메타데이터(paired_doc, related, algo, '연결 알고리즘 유형' 줄, '역량 키워드' 줄)에서 기계적으로만 뽑는다.
사람이 고른 정답이 아니다. 규칙은 사례마다 gold_rule 에, 전체 설명은 data/retrieval_eval/README.md 에 있다.

질의 출처
- real:demo_db.*   데모 DB 에 기록된 실제 글(화상 답변 interview_turn.answer, 코딩 s1_trace 의 질의, 1차 이력서 단위 요약)
- synthetic:corpus.*  코퍼스 글에서 정해진 규칙으로 만든 질의(제목·소제목·섹션 앞부분). LLM 을 쓰지 않는다

사용(interview 폴더에서):
  python tools/retrieval_eval_build.py --db postgresql://postgres:1234@localhost:5434/interview [--out data/retrieval_eval/eval_set_v1.json]
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys

for _k in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"):
    os.environ[_k] = "false"

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402

from app.d import vocab as V  # noqa: E402
from app.settings import settings  # noqa: E402

TOPICS = ["CSB", "DRN", "FAC", "MED", "PAY", "TKT"]          # tier 1~3 프로젝트·장애 문서가 있는 제품(COMMON 은 PUB 만 있어 화상 대상이 아니다)
DEPT_APP = {"FE": 3, "BE": 1}                                # 합성 사례를 묶는 데모 지원 건(공고 직군 → 지원 건). 둘 다 1110c 공고
STATUS = "draft-needs-owner-review"
NAME_TO_KEY = {v: k for k, v in V.ALGO_NAME_OF.items()}
LINK_LINE = re.compile(r"연결 알고리즘 유형:\s*(.+)")
KW_LINE = re.compile(r"역량 키워드:\s*(.+)")

RULES = {
    "s2_tail1_real": "본 질문 문서 M = 그 본 질문 turn 의 meta.doc_ids[0](실제 면접 기록). M 에 paired_doc 이 있으면(장애 회고 공개판 INC-…-P) "
                     "gold = {M.paired_doc}(같은 사건의 상세판, 07a 3.2). M 이 3급 프로젝트 PRJ-<제품>-3* 이면 gold = {PRJ-<제품>-2}(같은 제품의 2급 프로젝트 문서). 문서 단위.",
    "s2_tail2_real": "꼬리 1 turn 의 meta.doc_ids[0] = T 일 때, gold = T 의 모든 섹션 related 가운데 tier 1 문서(toolbox._related_tier1 과 같은 규칙). "
                     "필터는 related 우선 경로(doc_ids=gold, 답이 정해짐)가 아니라 그 뒤의 대체 경로(tier 1, 2차, 같은 주제)를 쓴다. 문서 단위.",
    "s2_main_syn": "제품마다·직군(FE·BE)마다, 3급 프로젝트 섹션 가운데 제목에 '>' 가 있고 ct_band='중'(시작 난이도 기본값)인 첫 섹션 S(이미 쓴 섹션은 건너뜀)의 소제목(마지막 '>' 뒤, 앞 번호와 끝 '(하|중|상)' 을 뗀 글)이 질의. "
                   "gold = {S}(섹션 단위), 문서 단위 gold = {S 의 문서}. 필터는 본 질문과 같다(tier 3, 2차, 직군, S 의 ct_band, PUB 제외).",
    "s2_tail1_syn": "제품마다·직군(FE·BE)마다, 상세판에 그 직군 섹션이 있는 첫 장애 회고 공개판 P(이미 쓴 문서는 건너뜀)의 제목에서 '<제품명> 장애 회고: ' 와 ' (공개판)' 을 뗀 글이 질의. gold = {P.paired_doc}(상세판, tier 2). 문서 단위.",
    "s2_tail2_syn": "제품마다 서로 다른 tier 2 문서 2개에서, related 에 tier 1 문서가 있는 첫 상황(situation) 섹션 C 의 본문 앞 300자가 질의. gold = C.related 가운데 tier 1 이고 2차 단계인 문서. "
                    "필터는 꼬리 2 대체 경로(tier 1, 2차, 같은 주제). 문서 단위.",
    "s1_units_real": "질의 = 실제 코딩 기록(coding_result.s1_trace.retrieval.queries)의 벡터·BM25 질의 그대로. 질의 유형 집합 A = 1·2번 리뷰 요약의 사용 알고리즘 ∪ "
                     "약점 태그 ∪ 틀린 유형(needed). gold = 검색 대상(UNT-A·CRT-JDC, 지원 직군, tier 0) 섹션 가운데 유형이 A 와 겹치는 것. "
                     "유형은 app/s1/retrieve.hit_types 와 같다(UNT-A 는 algo 칸, JDC 는 '연결 알고리즘 유형' 줄). 섹션 단위.",
    "s1_units_syn": "알고리즘 유형 a 의 단위 코드 설명서 U(UNT-A, 정렬 첫 번째, 직군 포함) 의 '### 설명서' 부분이 벡터 질의(가상 설명서와 같은 꼴), "
                    "BM25 질의 = 유형 이름 + 직군 JD 역량 키워드(search_units 와 같은 꼴). U 자신은 exclude_doc_ids 로 뺀다. "
                    "gold = 같은 필터 안에서 유형에 a 가 들어 있는 섹션(UNT-A algo = a, JDC 연결 유형에 a). 섹션 단위.",
    "s0_jdcheck_real": "질의 = 데모 DB resume_text_units 의 요약(없으면 원문, app/s0/units.units 와 같다), strength_vs_jdcheck 짝의 칸(경력 수행 직무·보유기술). "
                       "gold = CRT-JDC-<직군> 항목 가운데 '역량 키워드' 의 낱말이 하나라도 질의 글에 (대소문자 무시) 그대로 들어 있는 것. 낱말 일치 규칙이라 BM25 쪽에 유리하다. 섹션 단위.",
}


def fdict(**kw) -> dict:
    """Filters 의 칸 이름 그대로. 빠진 칸은 Filters 기본값."""
    return {k: v for k, v in kw.items() if v is not None}


def case(cid, scope, query, source, filters, k, aid, posting, gold_docs, gold_chunks, level, rule, **extra) -> dict:
    out = {"id": cid, "scope": scope, "query": query, "bm25_query": extra.pop("bm25_query", None), "query_source": source,
           "filters": filters, "k": k, "application_id": aid, "posting_code": posting, "corpus_version": "1110c",
           "gold_doc_ids": sorted(gold_docs), "gold_chunk_ids": sorted(gold_chunks) if gold_chunks else None,
           "gold_level": level, "gold_rule": rule, "status": STATUS}
    out.update(extra)
    return out


def posting_of(c, aid):
    return c.execute("SELECT a.posting_code, p.corpus_version, p.job_family, p.career_levels FROM applications a JOIN job_postings p USING(posting_code) "
                     "WHERE a.application_id=%s", (aid,)).fetchone()


def tier1_related(c, doc_id: str) -> list[str]:
    ids = [r[0] for r in c.execute("SELECT DISTINCT unnest(related) FROM doc_chunks WHERE doc_id=%s", (doc_id,)).fetchall()]
    if not ids:
        return []
    return sorted(r[0] for r in c.execute("SELECT doc_id FROM company_docs WHERE doc_id = ANY(%s) AND tier=1", (ids,)).fetchall())


def chunk_types(c, chunk_id: str, doc_id: str, text: str, algo: str | None) -> set[str]:
    if doc_id.startswith("UNT-A"):
        return {algo} if algo in V.ALGO_KEYS else set()
    m = LINK_LINE.search(text or "")
    if not m:
        return set()
    return {NAME_TO_KEY[n.strip()] for n in re.split(r"[,、]", m.group(1)) if n.strip() in NAME_TO_KEY}


def s1_pool(c, dept: str, exclude: list[str] | None = None) -> list[tuple]:
    rows = c.execute("""SELECT c.chunk_id, c.doc_id, c.chunk_text, c.algo FROM doc_chunks c JOIN company_docs d ON d.doc_id=c.doc_id
                        WHERE d.tier=0 AND d.is_active AND d.disclosure<>'internal' AND %s = ANY(c.dept)
                          AND (d.doc_id LIKE 'UNT-A%%' OR d.doc_id LIKE 'CRT-JDC%%') ORDER BY c.chunk_id""", (dept,)).fetchall()
    return [r for r in rows if not exclude or r[1] not in exclude]


def jd_keywords(c, family: str) -> list[str]:
    """app/s1/retrieve.jd_keywords 와 같은 규칙(같은 상한)."""
    out: list[str] = []
    for (t,) in c.execute("SELECT chunk_text FROM doc_chunks WHERE doc_id=%s", (f"CRT-JDC-{family}",)).fetchall():
        m = KW_LINE.search(t)
        if m:
            out += [x.strip() for x in m.group(1).split(",")][:3]
    return out[:settings()["coding"]["jd_keywords_max"]]


def build(c) -> list[dict]:
    s2k = settings()["s2"]["search_k"]
    cases: list[dict] = []

    # ---------------------------------------------------------------- S2 실제 면접 기록(데모 DB interview_turn)
    sessions = c.execute("SELECT session_id, application_id FROM interview_session ORDER BY session_id").fetchall()
    for sid, aid in sessions:
        posting, cv, dept, _ = posting_of(c, aid)
        turns = {r[0]: r for r in c.execute("SELECT item, kind, depth, topic, answer, meta FROM interview_turn WHERE session_id=%s ORDER BY item",
                                            (sid,)).fetchall()}
        for item, (it, kind, depth, topic, answer, meta) in sorted(turns.items()):
            nxt = turns.get(item + 1)
            if not nxt or not answer or len(answer.strip()) < 100:      # 답이 비었거나 너무 짧은(잡음) 답은 쓰지 않는다
                continue
            if kind == "main" and nxt[1] == "tail1":
                docs = (meta or {}).get("doc_ids") or []
                if not docs:
                    continue
                m = docs[0]
                pd = c.execute("SELECT paired_doc FROM company_docs WHERE doc_id=%s", (m,)).fetchone()
                if pd and pd[0]:
                    gold, how = [pd[0]], "paired_doc"
                else:
                    mm = re.match(r"PRJ-([A-Z]+)-3", m)
                    if not mm:
                        continue
                    gold, how = [f"PRJ-{mm.group(1)}-2"], "same_family_tier2_project"
                cases.append(case(f"t1r-s{sid}-i{item}", "s2_tail1", answer, f"real:demo_db.interview_turn(session={sid},item={item}).answer",
                                  fdict(tiers=[2], stage="2차", dept=dept, topic=topic), s2k["tail"], aid, posting, gold, None, "doc",
                                  RULES["s2_tail1_real"], main_doc=m, gold_via=how, next_item_recorded_docs=(nxt[5] or {}).get("doc_ids")))
            if kind == "tail1" and nxt[1] == "tail2":
                docs = (meta or {}).get("doc_ids") or []
                if not docs:
                    continue
                gold = tier1_related(c, docs[0])
                if not gold:
                    continue
                cases.append(case(f"t2r-s{sid}-i{item}", "s2_tail2", answer, f"real:demo_db.interview_turn(session={sid},item={item}).answer",
                                  fdict(tiers=[1], stage="2차", topic=topic), s2k["tail"], aid, posting, gold, None, "doc",
                                  RULES["s2_tail2_real"], tail1_doc=docs[0], filter_path="tail2_fallback",
                                  next_item_recorded_docs=(nxt[5] or {}).get("doc_ids")))

    # ---------------------------------------------------------------- S2 본 질문(합성: 3급 프로젝트 소제목)
    used_main: set[str] = set()
    for topic in TOPICS:
        for dept, aid in DEPT_APP.items():
            posting = posting_of(c, aid)[0]
            rows = c.execute("""SELECT c.chunk_id, c.doc_id, c.heading, c.ct_band FROM doc_chunks c JOIN company_docs d ON d.doc_id=c.doc_id
                                WHERE d.doc_id LIKE %s AND d.tier=3 AND '2차' = ANY(d.stages) AND %s = ANY(c.dept) AND c.heading LIKE '%%>%%'
                                  AND c.ct_band = '중'
                                ORDER BY d.doc_id, c.ord""", (f"PRJ-{topic}-3%", dept)).fetchall()
            for cid, did, heading, band in rows:
                if cid in used_main:                                    # 두 직군에 같은 섹션이 걸리면 다음 섹션
                    continue
                q = heading.rsplit(">", 1)[1]
                q = re.sub(r"^\s*[\d.]+\s*", "", q)
                q = re.sub(r"\s*\((하|중|상)\)\s*$", "", q).strip()
                if len(q) >= 4:
                    used_main.add(cid)
                    cases.append(case(f"mS-{topic}-{dept}", "s2_main", q, f"synthetic:corpus.heading({cid})",
                                      fdict(tiers=[3], stage="2차", dept=dept, ct_band=band, exclude_prefixes=["PUB-"]), s2k["main"], aid, posting,
                                      [did], [cid], "chunk", RULES["s2_main_syn"]))
                    break

    # ---------------------------------------------------------------- S2 꼬리 1(합성: 장애 회고 공개판 제목 → 상세판)
    used_inc: set[str] = set()
    for topic in TOPICS:
        for dept, aid in DEPT_APP.items():
            posting = posting_of(c, aid)[0]
            rows = c.execute("""SELECT d.doc_id, d.title, d.paired_doc FROM company_docs d
                                WHERE d.doc_id LIKE %s AND d.tier=3 AND d.paired_doc IS NOT NULL
                                  AND EXISTS(SELECT 1 FROM doc_chunks c WHERE c.doc_id=d.paired_doc AND %s = ANY(c.dept))
                                ORDER BY d.doc_id""", (f"INC-{topic}-%-P", dept)).fetchall()
            for did, title, paired in rows:
                if did in used_inc:
                    continue
                used_inc.add(did)
                q = re.sub(r"\s*\(공개판\)\s*$", "", title.split(":", 1)[1] if ":" in title else title).strip()
                cases.append(case(f"t1S-{topic}-{dept}", "s2_tail1", q, f"synthetic:corpus.title({did})",
                                  fdict(tiers=[2], stage="2차", dept=dept, topic=topic), s2k["tail"], aid, posting, [paired], None, "doc",
                                  RULES["s2_tail1_syn"], source_doc=did))
                break

    # ---------------------------------------------------------------- S2 꼬리 2(합성: tier 2 상황 섹션 → related tier 1)
    aid = DEPT_APP["FE"]
    posting = posting_of(c, aid)[0]
    for topic in TOPICS:
        rows = c.execute("""SELECT c.chunk_id, c.doc_id, c.chunk_text, c.related FROM doc_chunks c JOIN company_docs d ON d.doc_id=c.doc_id
                            WHERE d.tier=2 AND d.topic=%s AND c.section_visibility='situation' AND cardinality(c.related) > 0
                            ORDER BY d.doc_id, c.ord""", (topic,)).fetchall()
        used_docs: list[str] = []
        for cid, did, text, related in rows:
            if did in used_docs:
                continue
            gold = sorted(r[0] for r in c.execute("SELECT doc_id FROM company_docs WHERE doc_id = ANY(%s) AND tier=1 AND '2차' = ANY(stages)",
                                                  (list(related),)).fetchall())
            if not gold:
                continue
            used_docs.append(did)
            cases.append(case(f"t2S-{topic}-{len(used_docs)}", "s2_tail2", text[:300], f"synthetic:corpus.chunk_text[:300]({cid})",
                              fdict(tiers=[1], stage="2차", topic=topic), s2k["tail"], aid, posting, gold, None, "doc",
                              RULES["s2_tail2_syn"], source_chunk=cid, filter_path="tail2_fallback"))
            if len(used_docs) >= 2:
                break

    # ---------------------------------------------------------------- S1 3번 검색(실제 코딩 기록)
    ck = settings()["coding"]
    for aid, sess, tr in c.execute("""SELECT cs.application_id, cs.session_id, cr.s1_trace FROM coding_result cr JOIN coding_session cs USING(session_id)
                                      WHERE cr.s1_trace ? 'retrieval' ORDER BY 1""").fetchall():
        posting, cv, dept, _ = posting_of(c, aid)
        r = tr["retrieval"]
        algos: set[str] = set(r.get("needed") or [])
        for (summ,) in c.execute("""SELECT rv.summary FROM coding_review rv JOIN coding_attempt at USING(attempt_id)
                                    WHERE at.session_id=%s AND at.slot IN (1,2)""", (sess,)).fetchall():
            algos |= set((summ or {}).get("algorithms") or [])
            algos |= {NAME_TO_KEY.get(t, t) for t in (summ or {}).get("weak_tags") or [] if NAME_TO_KEY.get(t, t) in V.ALGO_KEYS}
        gold = [(cid, did) for cid, did, text, algo in s1_pool(c, dept) if chunk_types(c, cid, did, text, algo) & algos]
        cases.append(case(f"s1r-app{aid}", "s1_units", r["queries"]["vector"], f"real:demo_db.coding_result(session={sess}).s1_trace.retrieval.queries",
                          fdict(tiers=[0], dept=dept, doc_id_prefixes=["UNT-A", "CRT-JDC"]), ck["search_k"], aid, posting,
                          {d for _, d in gold}, [x for x, _ in gold], "chunk", RULES["s1_units_real"], bm25_query=r["queries"]["bm25"],
                          query_algos=sorted(algos), recorded_top10=[h["chunk_id"] for h in r.get("top10") or []]))

    # ---------------------------------------------------------------- S1 3번 검색(합성: 설명서 글 → 같은 유형)
    dept, aid = "FE", DEPT_APP["FE"]
    posting = posting_of(c, aid)[0]
    kws = jd_keywords(c, dept)
    for algo in sorted(V.ALGO_KEYS):
        src = c.execute("""SELECT c.doc_id, c.chunk_text FROM doc_chunks c JOIN company_docs d ON d.doc_id=c.doc_id
                           WHERE d.doc_id LIKE 'UNT-A%%' AND c.algo=%s AND %s = ANY(c.dept) ORDER BY d.doc_id LIMIT 1""", (algo, dept)).fetchone()
        if not src:
            continue
        sdoc, stext = src
        desc = stext.split("### 코드", 1)[0].replace("### 설명서", "").strip()
        gold = [(cid, did) for cid, did, text, a in s1_pool(c, dept, exclude=[sdoc]) if algo in chunk_types(c, cid, did, text, a)]
        if not gold:
            continue
        bm = " ".join([V.ALGO_NAME_OF[algo]] + kws)
        cases.append(case(f"s1S-{algo}", "s1_units", desc, f"synthetic:corpus.unit_description({sdoc})",
                          fdict(tiers=[0], dept=dept, doc_id_prefixes=["UNT-A", "CRT-JDC"], exclude_doc_ids=[sdoc]), ck["search_k"], aid, posting,
                          {d for _, d in gold}, [x for x, _ in gold], "chunk", RULES["s1_units_syn"], bm25_query=bm, query_algos=[algo], source_doc=sdoc))

    # ---------------------------------------------------------------- S0 strength_vs_jdcheck(실제 이력서 단위)
    pair = c.execute("SELECT top_k, source_fields FROM retrieval_pairs WHERE query_kind='strength_vs_jdcheck' AND status='active'").fetchone()
    if pair:
        top_k, fields = pair
        for uid, aid, fld, text in c.execute("""SELECT unit_id, application_id, source_field, coalesce(summary, original) FROM resume_text_units
                                                WHERE phase='S0' AND summary_status<>'short' AND source_field = ANY(%s) ORDER BY application_id, unit_id""",
                                             (list(fields),)).fetchall():
            posting, cv, dept, levels = posting_of(c, aid)
            level = (levels or ["신입"])[0]
            low = text.lower()
            gold, matched = [], {}
            for cid, ctext in c.execute("SELECT chunk_id, chunk_text FROM doc_chunks WHERE doc_id=%s AND %s = ANY(level) ORDER BY ord",
                                        (f"CRT-JDC-{dept}", level)).fetchall():
                m = KW_LINE.search(ctext)
                if not m:
                    continue
                hit = [w.strip() for w in m.group(1).split(",") if len(w.strip()) >= 2 and w.strip().lower() in low]
                if hit:
                    gold.append(cid)
                    matched[cid] = hit
            if not gold:
                continue
            # 기록된 결과(재현 확인용, 정답 아님): 가장 최근 실행의 top_k 행을 rank 순서로. 행마다 created_at 이 조금씩 달라 최근 top_k 행을 먼저 고른다
            rec = c.execute("""SELECT rank, chunk_id FROM resume_evidence WHERE application_id=%s AND query_kind='strength_vs_jdcheck'
                               AND unit_ids = ARRAY[%s]::bigint[] ORDER BY created_at DESC, evidence_id DESC LIMIT %s""", (aid, uid, top_k)).fetchall()
            recorded = [x for _, x in sorted(rec)]
            cases.append(case(f"s0r-app{aid}-u{uid}", "s0_jdcheck", text, f"real:demo_db.resume_text_units(unit_id={uid},field={fld})",
                              fdict(tiers=[0], stage="1차", doc_ids=[f"CRT-JDC-{dept}"], level=level), top_k, aid, posting,
                              [f"CRT-JDC-{dept}"], gold, "chunk", RULES["s0_jdcheck_real"], matched_keywords=matched, recorded_hits=recorded))
    return cases


def main():
    ap = argparse.ArgumentParser(description="검색 평가 묶음 만들기(읽기 전용)")
    ap.add_argument("--db", required=True, help="데모 DB 주소(예: postgresql://postgres:1234@localhost:5434/interview)")
    ap.add_argument("--out", default=str(ROOT / "data" / "retrieval_eval" / "eval_set_v1.json"))
    a = ap.parse_args()
    with psycopg.connect(a.db) as c:
        c.execute("SET default_transaction_read_only = on")       # 읽기 전용(실수로라도 쓰지 않는다)
        cases = build(c)
    out = {"version": "v1", "status": STATUS, "corpus_version": "1110c", "rules": RULES,
           "note": "정답은 메타데이터에서 기계적으로 뽑은 초안이다. 계정주 검토 전에는 숫자를 믿지 않는다.", "cases": cases}
    p = pathlib.Path(a.out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    from collections import Counter
    print(len(cases), "cases", dict(Counter((x["scope"], x["query_source"].split(":")[0]) for x in cases)))


if __name__ == "__main__":
    main()

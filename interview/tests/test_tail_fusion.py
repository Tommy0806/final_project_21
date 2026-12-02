"""꼬리 검색의 RAG-Fusion(07장 7.2, RAG-20, RC-12)과 공용 검색의 임베딩 모델 검사(RC-47), 금지어·고쳐 쓰기 후속(IV-42, FR-53).
- 설정 s2.tail_fusion.enabled 가 꺼져 있으면(11-23부터 기본은 켬) 검색 호출이 바꾸기 전 코드와 같다: tests/golden/s2_rule_search_trace.json 과 비교한다.
- 켜면 꼬리 1·2 에서 사내 모델이 답변을 개념으로 나누고(R4), 답변 원문에 그대로 있는 구절만 질의로 쓴다(R7·RC-11). 개념 2개 이상일 때만."""
import json
import pathlib
from dataclasses import asdict

import pytest

from app.llm import fake
from app.rag import search as S
from app.s2 import toolbox as TB
from app.s2.toolbox import Toolbox, Turn
from app.settings import settings
from test_s2_rule import full, make, scripted

GOLDEN = pathlib.Path(__file__).resolve().parent / "golden" / "s2_rule_search_trace.json"
REAL = fake.respond


def _recorder(monkeypatch):
    """toolbox 가 부르는 search 를 감싸 호출을 적는다. 같은 점수의 순서는 (점수, chunk_id)로 고정한다(골든을 만든 방식과 같다)."""
    trace = []
    orig = S.search

    def rec(conn, aid, query, filters, k, **kw):
        hits = orig(conn, aid, query, filters, k + 10, **kw)
        hits.sort(key=lambda h: (-round(h.rrf_score, 12), h.chunk_id))
        hits = hits[:k]
        for i, h in enumerate(hits):
            h.rrf_rank = i + 1
        trace.append({"query": query, "filters": asdict(filters), "k": k, "weak": kw.get("weak_query_for_bm25"),
                      "hits": [[h.chunk_id, h.rrf_rank] for h in hits]})
        return hits
    monkeypatch.setattr(TB, "search", rec)
    monkeypatch.setattr(S, "search", rec)          # fused_search 가 부르는 search 도 같은 기록에 남긴다
    return trace


def _purposes(conn, sid):
    return [r[0] for r in conn.execute("SELECT purpose FROM interview_llm_call WHERE session_id=%s ORDER BY call_id", (sid,)).fetchall()]


def _fusion_on(monkeypatch, **kw):
    cfg = settings()["s2"]["tail_fusion"]
    monkeypatch.setitem(cfg, "enabled", True)
    for k, v in kw.items():
        monkeypatch.setitem(cfg, k, v)


# ------------------------------------------------------------------ 끈 상태 = 바꾸기 전과 같다
def test_RC12_tail_fusion_default_on_and_router_value_in_settings():
    fc = settings()["s2"]["tail_fusion"]
    assert fc["enabled"] is True                          # 켬(계정주 11-23, 비교 10건을 보고 결정)
    assert fc["min_concepts"] == 2                        # RC-12: 라우터 값(답변의 개념 수)이 설정에 있다
    assert settings()["s2"]["search_k"]["tail"] == 2      # FR-79·RAG-20: 꼬리 상위 2


@pytest.mark.parametrize("name,default", [("s85", 85), ("s55", 55)])
def test_RAG20_flag_off_search_calls_identical_to_pre_change_golden(seeded, monkeypatch, name, default):
    """끈 상태의 검색 호출(질의·필터·k·BM25 질의·결과 순위)이 바꾸기 전 코드의 기록과 한 글자도 다르지 않다."""
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    # 벡터 색인(HNSW)은 근사 검색이라 표 통계가 바뀌면(자동 ANALYZE) 계획이 색인 ↔ 정확 계산으로 바뀌고 순위가 달라진다(11-23 확인).
    # 골든도 이 설정으로 만들었다: 정확한 거리 순서로 비교해, 바뀐 것이 코드뿐일 때만 실패하게 한다
    seeded.execute("SET enable_indexscan = off")
    monkeypatch.setitem(settings()["s2"]["tail_fusion"], "enabled", False)   # 끈 상태를 시험한다(기본값은 켬)
    trace = _recorder(monkeypatch)
    tb, ctx, run, _ = full(seeded, scripted(default=default))
    g = golden[name]
    assert len(trace) == len(g)
    for new, old in zip(trace, g):
        if new["k"] == old["k"]:
            assert new == old                                                   # 꼬리(tier 1·2)·재질문 검색: 한 글자도 같다
        else:                                                                   # 11-24: 본 질문 검색은 쓴 주제를 거른 뒤 자르려고 k 를 더 받는다
            assert old["filters"]["tiers"] == [3] and new["k"] > old["k"]       # 그 밖은 같고, 더 받은 결과의 앞부분이 예전 상위 k 와 같다
            assert {**new, "k": old["k"], "hits": new["hits"][:old["k"]]} == old
    assert "tail_concepts" not in _purposes(seeded, run.session_id)        # 개념 나누기 호출 0건
    assert all("fusion" not in t.meta for t in run.turns)                  # 기록 키도 없다
    assert all("fusion" not in v for v in run.cands.values())
    seeded.execute("RESET enable_indexscan")


# ------------------------------------------------------------------ 켠 상태
def test_RAG20_flag_on_multi_concept_answer_uses_per_concept_search_and_rrf(seeded, monkeypatch):
    _fusion_on(monkeypatch)
    trace = _recorder(monkeypatch)
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    tails = [t for t in run.turns if t.kind in ("tail1", "tail2")]
    assert tails
    for t in tails:
        fz = t.meta["fusion"]
        assert fz["used"] is True and fz["concepts"] >= 2                   # RAG-20: 개념 수 기록
        assert any(src for src in fz["sources"].values())                  # 합친 근거에 (개념 번호, 개념 검색 순위). 꼬리 1의 상세판은 지금 방식으로 골라 비어 있다
    # 개념별 검색의 질의는 전부 직전 답변(가린 글)의 일부다(RC-11, R7)
    answers = [tb._masked(t.answer) for t in run.turns if t.answer]
    pref_k = settings()["s2"]["search_k"]["tail_pref"]                     # 꼬리 1의 상세판(paired_doc) 섹션 고르기는 지금 방식 그대로
    tail_q = [x for x in trace if x["filters"]["tiers"] in ([1], [2]) and x["k"] != pref_k]
    assert tail_q
    for x in tail_q:
        assert x["k"] == settings()["s2"]["tail_fusion"]["per_concept_k"]
        assert any(x["query"] in a for a in answers), x["query"]
    rows = seeded.execute("SELECT route, min_tier FROM interview_llm_call WHERE session_id=%s AND purpose='tail_concepts'",
                          (run.session_id,)).fetchall()
    assert len(rows) == len(tails)
    assert all(r == ("internal", 2) or r == ("internal", 1) for r in rows)  # R4: 꼬리 검색 쪽은 사내 모델만
    saved = seeded.execute("SELECT meta->'fusion'->>'concepts' FROM interview_turn WHERE session_id=%s AND kind='tail1'",
                           (run.session_id,)).fetchall()
    assert saved and all(int(x[0]) >= 2 for x in saved)                     # DB 에도 남는다


def _one_concept(p, prompt, m):
    if p == "tail_concepts":
        a = fake._answer(prompt)
        return json.dumps({"concepts": [{"name": "하나", "quote": a[:20]}]}, ensure_ascii=False)
    return REAL(p, prompt, m)


def test_RC12_single_concept_answer_keeps_answer_text_search(seeded, monkeypatch):
    """개념이 하나뿐이면 라우터가 Fusion 을 쓰지 않는다: 질의 = 답변 원문, k = 2(지금 방식)."""
    _fusion_on(monkeypatch)
    monkeypatch.setattr(fake, "respond", _one_concept)
    trace = _recorder(monkeypatch)
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    tails = [t for t in run.turns if t.kind in ("tail1", "tail2")]
    assert tails and all(t.meta["fusion"] == {"concepts": 1, "used": False, "reason": "below_min_concepts", "sources": t.meta["fusion"]["sources"]}
                         for t in tails)
    raw = {t.answer for t in run.turns if t.answer}
    tail_q = [x for x in trace if x["filters"]["tiers"] in ([1], [2]) and x["k"] == 2]
    assert tail_q and all(x["query"] in raw for x in tail_q)


def test_R7_concepts_not_copied_from_answer_are_dropped(seeded, monkeypatch):
    _fusion_on(monkeypatch)
    tb, ctx, run = make(seeded, scripted())
    ans = "대기열 길이를 지표로 보고 병목을 찾습니다. 재시도는 지수 백오프로 간격을 늘립니다."

    def respond(p, prompt, m):
        if p == "tail_concepts":
            return json.dumps({"concepts": [{"quote": "대기열 길이를 지표로 보고 병목을 찾습니다."},     # 원문 그대로 → 남김
                                            {"quote": "재시도 간격을 지수적으로 늘림"},                 # 바꿔 씀 → 버림
                                            {"quote": "재시도는  지수 백오프로\n간격을 늘립니다."},       # 띄어쓰기만 다름 → 남김
                                            {"quote": "대기열 길이를 지표로 보고 병목을 찾습니다."},     # 중복 → 버림
                                            {"quote": "병목"}, "지수 백오프로 간격을"]}, ensure_ascii=False)   # 짧음 → 버림, 글만 → 남김
        return REAL(p, prompt, m)
    monkeypatch.setattr(fake, "respond", respond)
    qs = tb._split_concepts(ans, 2, 5)
    assert qs == ["대기열 길이를 지표로 보고 병목을 찾습니다.", "재시도는 지수 백오프로 간격을 늘립니다.", "지수 백오프로 간격을"]
    monkeypatch.setitem(settings()["s2"]["tail_fusion"], "max_concepts", 2)
    assert len(tb._split_concepts(ans, 2, 5)) == 2                          # 상한은 코드가 자른다


def test_RAG20_concept_split_failure_falls_back_to_answer_search(seeded, monkeypatch):
    _fusion_on(monkeypatch)

    def broken(p, prompt, m):
        if p == "tail_concepts":
            return "JSON 아님"
        return REAL(p, prompt, m)
    monkeypatch.setattr(fake, "respond", broken)
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    tails = [t for t in run.turns if t.kind in ("tail1", "tail2")]
    assert tails and all(t.meta["fusion"]["used"] is False and t.meta["fusion"]["reason"].startswith("split_failed") for t in tails)
    assert all(not t.fallback for t in tails)                               # 질문은 그대로 만들어진다


def test_RAG20_fused_search_merges_concept_ranks_with_rrf(monkeypatch):
    """개념마다 순위를 받아 1/(k+순위)를 더한다. 두 개념에 다 나온 청크가 위로 온다. 같은 점수는 (가장 좋은 순위, 처음 나온 순서)."""
    def h(cid, rank):
        return S.Hit(cid, cid.split("#")[0], 2, "TKT", "", "", None, [], rank, 0.0, None, None)
    lists = {"q1": [h("A#1", 1), h("B#1", 2), h("C#1", 3)], "q2": [h("C#1", 1), h("D#1", 2), h("B#1", 3)]}
    seen = []

    def fake_search(conn, aid, q, f, k, **kw):
        seen.append((q, k, kw.get("weak_query_for_bm25")))
        return [h(x.chunk_id, x.rrf_rank) for x in lists[q]]
    monkeypatch.setattr(S, "search", fake_search)
    out = S.fused_search(None, 1, ["q1", "q2"], S.Filters(), 2, per_query_k=3, weak_suffix="덧말")
    rk = settings()["search"]["rrf_k"]
    assert [x.chunk_id for x in out] == ["C#1", "B#1"]                     # C: 1/(k+3)+1/(k+1) > B: 1/(k+2)+1/(k+3) > A
    assert out[0].rrf_score == pytest.approx(1 / (rk + 3) + 1 / (rk + 1)) and out[0].rrf_rank == 1
    assert out[0].sources == [(0, 3), (1, 1)]
    assert seen == [("q1", 3, "q1 덧말"), ("q2", 3, "q2 덧말")]


# ------------------------------------------------------------------ RC-47: 공용 검색의 임베딩 모델 검사
def test_RC47_search_reports_query_model_and_no_mismatch(seeded):
    hits = S.search(seeded, seeded.aid, "대기열 재시도", S.Filters(tiers=[3]), 5)
    assert hits.query_model == settings()["corpus"]["embed_model"] and hits.embed_mismatch == 0
    assert any(h.vec_rank is not None for h in hits)


def test_RC47_vectors_of_other_model_are_excluded_from_vector_comparison(seeded, monkeypatch, caplog):
    """질의 모델과 다른 모델의 청크 벡터는 섞어 비교하지 않는다. BM25 쪽은 그대로 쓰고, 뺀 수를 남긴다(embed_model_mismatch)."""
    from app.service import embed_check
    monkeypatch.setattr(embed_check, "query_model", lambda: "other-embed-model")
    n_vec = seeded.execute("""SELECT count(*) FROM doc_chunks c JOIN company_docs d USING(doc_id)
                              WHERE d.tier=3 AND c.embedding IS NOT NULL AND d.is_active AND d.disclosure<>'internal'""").fetchone()[0]
    with caplog.at_level("WARNING", logger="rag.search"):
        hits = S.search(seeded, seeded.aid, "대기열 재시도", S.Filters(tiers=[3]), 5)
    assert hits and all(h.vec_rank is None for h in hits) and all(h.bm25_rank is not None for h in hits)
    assert hits.embed_mismatch == n_vec and hits.query_model == "other-embed-model"
    assert "embed_model_mismatch" in caplog.text


# ------------------------------------------------------------------ 후속 1: 1·2번·본 질문의 금지어는 공고의 코퍼스 판에서
def test_IV42_R11_basic_forbid_words_come_from_posting_corpus_version(seeded):
    words = S.posting_forbid_words(seeded, seeded.aid)
    want = sorted({w for (f,) in seeded.execute("""SELECT c.forbid FROM doc_chunks c JOIN company_docs d USING(doc_id)
                                                     JOIN corpus_versions cv ON cv.corpus_version=c.first_version
                                                     WHERE d.tier IN (1,2) AND cv.seq <= (SELECT seq FROM corpus_versions WHERE corpus_version='1110c')""").fetchall()
                   for w in f})
    assert words and words == want


def test_IV42_main_q1_q2_questions_mask_confidential_words(seeded, monkeypatch):
    word = S.posting_forbid_words(seeded, seeded.aid)[0]

    def leaky(p, prompt, m):
        out = REAL(p, prompt, m)
        if p in ("q1", "q2", "q_main"):
            d = json.loads(out)
            d["question"] = f"{word} 를 예로 들면 " + d["question"]
            return json.dumps(d, ensure_ascii=False)
        return out
    monkeypatch.setattr(fake, "respond", leaky)
    tb, ctx, run, _ = full(seeded, scripted(default=55))
    basic = [t for t in run.turns if t.kind in ("q1", "q2", "main") and not t.fallback]
    assert {t.kind for t in basic} >= {"q1", "q2", "main"}
    for t in basic:
        assert word not in t.question and t.checks.get("forbid_masked") is True, (t.kind, t.question)


# ------------------------------------------------------------------ 후속 2: 이미 고쳐 쓴 꼬리는 겹침 때문에 다시 고쳐 쓰지 않는다(FR-53)
def test_FR53_tail_is_rewritten_at_most_once_including_dedupe(seeded):
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    rows = seeded.execute("""SELECT item, count(*) FROM interview_llm_call WHERE session_id=%s AND purpose='q_rewrite' GROUP BY item""",
                          (run.session_id,)).fetchall()
    assert rows and max(n for _, n in rows) == 1
    tails = [t for t in run.turns if t.kind in ("tail1", "tail2")]
    assert any((t.checks.get("dedup") or {}).get("rewrite_skipped") == "fr53_already_fixed" for t in tails)


def test_FR53_dedupe_skips_rewrite_when_already_fixed(seeded, monkeypatch):
    ctx_tb, ctx, run = make(seeded, scripted())
    same = "처리 지연이 커질 때 가장 먼저 확인할 지표와 그 이유를 말씀해 주세요."
    run.turns.append(Turn(item=3, kind="tail1", track="tech", qid="x", question=same))
    run.next_item = 4
    called = []
    monkeypatch.setattr(ctx_tb, "_rewrite", lambda q, bad, tier, item: called.append(q) or "전혀 다른 각도로 데이터 파티션을 나누는 기준을 설명해 주세요.")
    q, info = ctx_tb._dedupe(same, 2, 4, None, forbid=[], tail={"ans": "대기열", "hid": set()}, rewrite_used=True)
    assert q == same and not called and info["rewrite_skipped"] == "fr53_already_fixed" and info["attempts"] == 0
    q2, info2 = ctx_tb._dedupe(same, 2, 4, None, forbid=[], tail={"ans": "대기열", "hid": set()})
    assert called and info2["rewrote"] is True and info2["resolved"] == "rewrite"


# ------------------------------------------------------------------ 11-23 계정주: 본 질문·재질문 상황 카드와 보충 질문도 금지어를 가린다(IV-42)
def test_IV42_main_situation_card_masks_confidential_words(seeded, monkeypatch):
    word = S.posting_forbid_words(seeded, seeded.aid)[0]

    def leaky(p, prompt, m):
        out = REAL(p, prompt, m)
        if p == "q_main":
            d = json.loads(out)
            d["situation"] = f"{word} 상황에서 " + (d.get("situation") or "처리량이 급증했다.")
            return json.dumps(d, ensure_ascii=False)
        return out
    monkeypatch.setattr(fake, "respond", leaky)
    tb, ctx, run, _ = full(seeded, scripted(default=55))
    mains = [t for t in run.turns if t.kind == "main" and not t.fallback]
    assert mains
    for t in mains:
        assert word not in (t.situation or "") and t.checks.get("card_forbid_masked") is True, (t.situation, t.checks)


def test_IV42_supplementary_question_masks_confidential_words(seeded, monkeypatch):
    word = S.posting_forbid_words(seeded, seeded.aid)[0]

    def leaky(p, prompt, m):
        if p == "q_supp":
            return json.dumps({"question": f"{word} 기준으로 보면 방금 답변의 근거를 조금 더 구체적으로 말씀해 주세요."}, ensure_ascii=False)
        return REAL(p, prompt, m)
    monkeypatch.setattr(fake, "respond", leaky)
    tb, ctx, run = make(seeded, scripted())
    orig = Turn(item=3, kind="main", track="tech", qid="o", question="처리 지연을 어떻게 줄였나요?", answer="캐시를 두고 대기열을 나눴습니다.", min_tier=3)
    run.turns.append(orig)
    run.next_item = 4
    v = tb._make_supp(orig)
    t = run.turns[-1]
    assert t.kind == "supp" and word not in v["question"] and word not in t.question and t.checks.get("forbid_masked") is True


# ------------------------------------------------------------------ 11-23 계정주: 벡터 검색은 정확한 거리 계산(HNSW 근사 색인을 쓰지 않음)
def test_RC_exact_vector_search_never_uses_hnsw_and_matches_exact_order(seeded):
    assert settings()["search"]["exact_vector"] is True
    sqls = []

    class Spy:
        def __init__(self, c):
            self.c = c

        def execute(self, q, *a, **k):
            sqls.append(q)
            return self.c.execute(q, *a, **k)

    f = S.Filters(tiers=[3], stage="2차")
    seeded.execute("SET enable_seqscan = off")          # 색인을 쓸 수 있으면 쓰도록 몰아도
    a = [h.chunk_id for h in S.search(Spy(seeded), seeded.aid, "처리 지연과 대기열", f, 10)]
    seeded.execute("RESET enable_seqscan")
    seeded.execute("SET enable_indexscan = off")        # 정확 계산만 가능한 상태
    b = [h.chunk_id for h in S.search(seeded, seeded.aid, "처리 지연과 대기열", f, 10)]
    seeded.execute("RESET enable_indexscan")
    assert a == b
    vec = [q for q in sqls if "<=>" in q]
    assert vec and all("+ 0" in q for q in vec)                                   # 정렬식이 색인을 받을 수 없는 꼴

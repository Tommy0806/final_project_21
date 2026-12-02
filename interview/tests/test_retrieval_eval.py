"""검색 평가 도구(tools/retrieval_eval.py)의 지표 계산과 평가 묶음(eval_set_v1.json)의 꼴을 본다. 데모 DB·Ollama 를 쓰지 않는다.
(시험 묶음 공통 conftest 의 session 고정물은 시험 DB 에 붙는다. 이 파일의 시험 자체는 DB 를 쓰지 않는다.)"""
import json
import math
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import retrieval_eval as RE  # noqa: E402

SET = ROOT / "data" / "retrieval_eval" / "eval_set_v1.json"
SCOPES = {"s2_main", "s2_tail1", "s2_tail2", "s1_units", "s0_jdcheck"}


def test_rag_eval_metrics_perfect_and_miss():
    assert RE.score(["a", "b"], {"a"}, 2) == {"recall": 1.0, "success": 1.0, "hit1": 1.0, "mrr": 1.0, "ndcg": 1.0, "precision": 0.5}
    assert RE.score(["x", "y"], {"a"}, 2) == {"recall": 0.0, "success": 0.0, "hit1": 0.0, "mrr": 0.0, "ndcg": 0.0, "precision": 0.0}


def test_rag_eval_metrics_second_rank_and_partial_recall():
    s = RE.score(["x", "a", "b", "y"], {"a", "b", "c"}, 3)
    assert s["recall"] == pytest.approx(2 / 3)
    assert s["hit1"] == 0.0 and s["success"] == 1.0
    assert s["mrr"] == pytest.approx(0.5)
    dcg = 1 / math.log2(3) + 1 / math.log2(4)
    idcg = 1 + 1 / math.log2(3) + 1 / math.log2(4)
    assert s["ndcg"] == pytest.approx(dcg / idcg)
    assert s["precision"] == pytest.approx(2 / 3)


def test_rag_eval_metrics_cut_at_k():
    # k 밖의 정답은 세지 않는다(MRR 도 @k)
    s = RE.score(["x", "y", "a"], {"a"}, 2)
    assert s["recall"] == 0.0 and s["mrr"] == 0.0 and s["ndcg"] == 0.0


def test_rag_eval_dedupe_and_aggregate():
    assert RE.dedupe(["D1", "D1", "D2", "D1", "D3"]) == ["D1", "D2", "D3"]
    a = RE.aggregate([RE.score(["a"], {"a"}, 1), RE.score(["x"], {"a"}, 1)])
    assert a["n"] == 2 and a["recall"] == 0.5 and a["mrr"] == 0.5
    assert RE.aggregate([]) == {"n": 0}


def test_rag_eval_sentence_split_is_deterministic():
    t = "첫 문장은 충분히 깁니다. 짧다. 두 번째 문장도 깁니다!\n세 번째 줄입니다? 첫 문장은 충분히 깁니다."
    assert RE.split_sentences(t, 4, 4) == ["첫 문장은 충분히 깁니다.", "두 번째 문장도 깁니다!", "세 번째 줄입니다?"]
    assert RE.split_sentences(t, 4, 2) == ["첫 문장은 충분히 깁니다.", "두 번째 문장도 깁니다!"]


def test_rag_eval_set_well_formed():
    data = json.loads(SET.read_text(encoding="utf-8"))
    cases = data["cases"]
    assert data["status"] == "draft-needs-owner-review"
    assert 30 <= len(cases) <= 60
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids)), "사례 ID 가 겹친다"
    errs = [e for c in cases for e in RE.validate_case(c)]
    assert not errs, errs
    assert {c["scope"] for c in cases} >= {"s2_main", "s2_tail1", "s2_tail2", "s1_units"}
    for c in cases:
        assert c["scope"] in SCOPES
        assert c["corpus_version"] == "1110c"
        assert c["gold_rule"] in data["rules"].values()     # 사례마다 적힌 규칙은 묶음의 규칙 목록에 있는 것 그대로
        assert isinstance(c["application_id"], int)
        # 정답 섹션은 정답 문서 안에 있어야 한다
        for ch in c.get("gold_chunk_ids") or []:
            assert ch.split("#", 1)[0] in c["gold_doc_ids"], (c["id"], ch)
        # 꼬리는 기밀 등급만, 본 질문은 tier 3 만, 1차·코딩은 tier 0 만(07a 한눈에 표)
        tiers = c["filters"].get("tiers")
        want = {"s2_main": [3], "s2_tail1": [2], "s2_tail2": [1], "s1_units": [0], "s0_jdcheck": [0]}[c["scope"]]
        assert tiers == want, (c["id"], tiers)


def test_rag_eval_set_has_real_queries_per_scope_where_recorded():
    data = json.loads(SET.read_text(encoding="utf-8"))
    real = {c["scope"] for c in data["cases"] if c["query_source"].startswith("real:")}
    assert {"s2_tail1", "s2_tail2", "s1_units", "s0_jdcheck"} <= real

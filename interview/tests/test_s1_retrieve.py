"""S1 3번 준비 검색의 관련 문서 따라가기(07a 2.3): 같은 질의·직군·레벨. 11-24 레벨 필터를 더했다."""
from app.rag import search as rag
from app.s1 import retrieve as RT


class _H:
    def __init__(self, cid, doc):
        self.chunk_id, self.doc_id, self.heading, self.text, self.tier = cid, doc, "h", "t", 3


def test_07a_2_3_follow_related_filters_by_job_family_and_applicant_level(monkeypatch):
    seen = []

    def fake_search(conn, aid, query, f, k, **kw):
        seen.append(f)
        return [_H(f"{f.doc_ids[0]}#1", f.doc_ids[0])]
    monkeypatch.setattr(rag, "search", fake_search)
    monkeypatch.setattr(RT, "_public_doc", lambda conn, rel: rel)
    monkeypatch.setattr(RT, "applicant_level", lambda conn, aid: "신입")
    sr = {"family": "BE", "hits": [{"doc_id": "UNT-A-01", "related": ["PRJ-TKT-3", "PUB-03"]}]}
    out = RT.follow_related(None, 1, sr, [{"weak_tags": ["경계값"]}], "가상 설명")
    assert out and all(f.level == "신입" and f.dept == "BE" and f.tiers == [3] for f in seen)


def test_07a_2_3_follow_related_without_known_level_does_not_filter_level(monkeypatch):
    seen = []
    monkeypatch.setattr(rag, "search", lambda conn, aid, q, f, k, **kw: (seen.append(f), [])[1])
    monkeypatch.setattr(RT, "_public_doc", lambda conn, rel: rel)
    monkeypatch.setattr(RT, "applicant_level", lambda conn, aid: None)
    RT.follow_related(None, 1, {"family": "FE", "hits": [{"doc_id": "UNT-A-02", "related": ["PRJ-PAY-3"]}]}, [], "")
    assert seen and seen[0].level is None

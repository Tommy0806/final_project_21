"""시험 모드 모범 답안(11-25 계정주): 평가와 같은 근거로 만들고, 3~10번도 외부 모델 경로로 보낸다(시험 모드 전용 R4 예외)."""
import contextlib

from app.llm import router
from app.service import orchestrator as O
from app.settings import settings
from test_s2_rule import full, scripted


class _Rd:
    def __init__(self):
        self.d = {}

    def set(self, k, v, nx=False, ex=None):
        if nx and k in self.d:
            return False
        self.d[k] = v
        return True

    def get(self, k):
        return self.d.get(k)


def _orch(conn):
    o = O.Orchestrator.__new__(O.Orchestrator)
    o.cfg, o.rd = settings(), _Rd()
    o.publish = lambda aid, ev: None
    o._db = lambda: contextlib.nullcontext(conn)
    return o


def test_sample_answers_use_the_same_basis_as_questions_and_evaluation(seeded, monkeypatch):
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    calls = []

    def fake_call(conn, session_id, item, purpose, prompt, min_tier, **kw):
        calls.append({"item": item, "prompt": prompt, "min_tier": min_tier, "pii": kw.get("pii")})
        return {"answer": "모범 답안입니다."}
    monkeypatch.setattr(router, "call", fake_call)
    o = _orch(seeded)
    by_kind = {t.kind: t for t in run.turns}
    tail = next(t for t in run.turns if t.kind in ("tail1", "tail2") and t.doc_ids)
    for t in (by_kind["q1"], by_kind["q2"], by_kind["main"], tail):
        o._sample_job(seeded.aid, run.session_id, t.item)
        assert o.rd.get(f"samplestate:{seeded.aid}:{t.item}") == "ready"
    q1, q2, main, tl = calls
    assert "resume_checklist" in q1["prompt"] and "talent_value" in q2["prompt"]
    assert "evidence" in main["prompt"] and "evidence" in tl["prompt"]
    first_chunk = seeded.execute("SELECT chunk_text FROM doc_chunks WHERE doc_id=%s ORDER BY ord LIMIT 1", (tail.doc_ids[0],)).fetchone()[0]
    assert first_chunk[:40] in tl["prompt"]                                     # 꼬리 평가 근거(기밀 포함)가 그대로 들어간다(시험 모드 예외)
    assert all(c["min_tier"] == 3 for c in calls)                               # 3~10번도 외부 모델 경로
    assert all(c["pii"] is not None for c in calls)                             # 개인정보 검사는 라우터가 한다(R5)


def test_sample_answer_is_never_made_for_real_applications_even_in_test_mode(seeded, monkeypatch):
    """R4 예외는 시험 지원 건 전용이다. 시험 모드여도 실제 지원 건이면 모델을 부르지 않는다(11-25)."""
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    calls = []
    monkeypatch.setattr(router, "call", lambda *a, **k: calls.append(a) or {"answer": "x"})
    seeded.execute("UPDATE applications SET is_test=false WHERE application_id=%s", (seeded.aid,))
    o = _orch(seeded)
    tail = next(t for t in run.turns if t.kind in ("tail1", "tail2"))
    o._sample_job(seeded.aid, run.session_id, tail.item)
    assert calls == [] and o.rd.get(f"samplestate:{seeded.aid}:{tail.item}") is None

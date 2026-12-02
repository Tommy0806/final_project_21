"""RAG-Fusion 꺼짐 vs 켜짐 비교(꼬리 검색·꼬리 질문). 실제 모델(LLM_FAKE 끔), LangSmith 추적 끔.
- 사례: data/remeasure_card8/8b 의 실제 측정 답변(지원자 역할 모델 v3, good). 꼬리 1 사례 = 본 질문 답변, 꼬리 2 사례 = 꼬리 1 답변.
- 같은 사례를 끈 상태 → 켠 상태로 한 번씩 돌린다(세션은 따로). 검색·질문 생성은 Toolbox 그대로(규칙판 경로).
- 꼬리 경로는 tier 1·2 라 모든 LLM 호출이 사내 모델(qwen3:8b)이다(R4). 판정도 사내 모델로 한다(기밀 글을 외부로 보내지 않는다).
사용(interview 폴더에서):
  python tools/fusion_compare/run_compare.py [--src data/remeasure_card8/8b] [--out data/fusion_compare/<오늘 날짜>] [case_ids...]
  끝나면 python tools/fusion_compare/summarize.py <out> 로 summary.md·summary.json 을 만든다.
주의: 시험 DB(tests/conftest.py 의 DB)에 측정용 공고(JP-T-GD)를 넣고 지운다. 데모 DB 는 쓰지 않는다. 자세한 것은 README.md."""
import argparse
import datetime
import json
import os
import pathlib
import random
import re
import sys
import time

os.environ["REAL_LLM"] = "1"
os.environ.pop("LLM_FAKE", None)
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ.pop("TRACE_TESTS", None)

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]                    # interview/
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(HERE))
os.chdir(ROOT)
import conftest  # noqa: E402  시험 DB·Redis, 추적 끔
import psycopg  # noqa: E402
import myseed  # noqa: E402  같은 폴더의 측정용 시드(공고 JP-T-GD)

assert os.environ.get("LLM_FAKE") != "1", "가짜 LLM 으로 측정하지 않는다"
assert os.environ["LANGSMITH_TRACING"] == "false"

from app.llm import router  # noqa: E402
from app.s2 import context  # noqa: E402
from app.s2.toolbox import Toolbox, Turn  # noqa: E402
from app.settings import settings  # noqa: E402

SRC = ROOT / "data" / "remeasure_card8" / "8b"
TITLES = {"BE": "백엔드 개발 신입 모집", "AI": "AI 개발 신입 모집", "FE": "프론트엔드 개발 신입 모집", "DATA": "데이터 개발 신입 모집", "EMB": "임베디드 개발 신입 모집"}
# (사례 ID, 파일, 직전 답변의 문항, 꼬리 종류)
CASES = [("c01", "s2_N24_agent_1.json", 3, "tail1"), ("c02", "s2_N24_agent_1.json", 6, "tail1"),
         ("c03", "s2_N25_agent_1.json", 3, "tail1"), ("c04", "s2_N25_agent_1.json", 6, "tail1"),
         ("c05", "s2_N26_agent_1.json", 5, "tail1"), ("c06", "s2_JP-EMB-01_구태현_agent_1.json", 7, "tail1"),
         ("c07", "s2_N26_agent_1.json", 7, "tail1"),
         ("c08", "s2_N24_agent_1.json", 4, "tail2"), ("c09", "s2_N25_agent_1.json", 4, "tail2"),
         ("c10", "s2_JP-EMB-01_구태현_agent_1.json", 8, "tail2")]

REL = """다음 회사 문서 섹션이 면접 답변 속 개념과 얼마나 관련 있는지 판정하세요.
<data name="concept">
{c}
</data>
<data name="section">
{d}
</data>
0 = 무관, 1 = 같은 분야지만 그 개념을 다루지 않음, 2 = 그 개념(같은 현상·원인·방법)을 직접 다룸.
JSON만: {{"score": 0}}"""

QUAL = """면접 꼬리 질문의 품질을 판정하세요.
<data name="prev_answer">
{a}
</data>
<data name="tail">
상황 카드: {card}
질문: {q}
</data>
<data name="evidence_situation">
{ev}
</data>
on_topic: 질문이 직전 답변의 내용(방법·판단)에서 이어지는가 (0 아님, 1 약하게, 2 분명히)
uses_evidence: 상황 카드·질문이 근거 상황의 현상을 다루는가 (0 아님, 1 일부, 2 분명히)
JSON만: {{"on_topic": 0, "uses_evidence": 0}}"""


def seed(c, fam):
    myseed.cleanup(c)                     # 다른 시험(JP-T-01)과 부딪치지 않게 따로 공고 코드(JP-T-GD)
    return myseed.seed(c, (fam[0], fam[1]), TITLES.get(fam[0], TITLES["BE"]))


def build(c, aid, rec, item, kind):
    ctx = context.build_ctx(c, aid)
    run = context.start_session(c, aid, ctx, agent=False)
    tb = Toolbox(c, run, ctx, lambda v: {"status": "ok", "text": ""}, ce_fn=lambda q, a: 0.9)
    by = {t["item"]: t for t in rec["turns"]}
    prev = by[item]
    chain_items = [item] if kind == "tail1" else [item - 1, item]
    for i, it in enumerate(chain_items):
        t = by[it]
        run.turns.append(Turn(item=3 + i, kind="main" if i == 0 else "tail1", track="tech", qid=f"x{i}", topic=prev["topic"],
                              depth=i, band=t.get("band") or "중", question=t["question"], situation=t.get("situation"),
                              answer=t["answer"], status="ok", asked=True, scored=True, evaluated=True,
                              score=float(t["score"]), ce=0.9, min_tier=3 if i == 0 else 2, doc_ids=[]))
    run.next_item = 3 + len(chain_items)
    run.cur_topic = prev["topic"]
    run.topic_order, run.used_topics = [prev["topic"]], [prev["topic"]]
    run.expected = {"action": "tail", "band": prev.get("band") or "중"}
    return tb, run, prev["answer"]


def one_arm(c, rec, item, kind, on: bool):
    cfg = settings()["s2"]["tail_fusion"]
    cfg["enabled"] = on
    aid = seed(c, rec["family"])
    tb, run, ans = build(c, aid, rec, item, kind)
    concepts = {}
    orig = tb._split_concepts

    def wrap(a, tier, it):
        t0 = time.time()
        qs = orig(a, tier, it)
        concepts.update(list=qs, ms=int((time.time() - t0) * 1000))
        return qs
    tb._split_concepts = wrap
    t0 = time.time()
    sc = tb.search_evidence("", kind)
    t_search = time.time() - t0
    cands = dict(run.cands)
    q = tb.write_question(kind, doc_ids=[x["doc_id"] for x in sc.get("candidates", [])[:2]] or None) if sc.get("ok") else sc
    total = time.time() - t0
    t = run.by_qid(q["question_id"]) if q.get("ok") else None
    calls = c.execute("""SELECT purpose, provider, model, route, latency_ms, fail_reason FROM interview_llm_call WHERE session_id=%s ORDER BY call_id""",
                      (run.session_id,)).fetchall()
    ev = []
    for d, v in cands.items():
        for cid in v["chunk_ids"]:
            r = c.execute("SELECT heading, chunk_text FROM doc_chunks WHERE chunk_id=%s", (cid,)).fetchone()
            ev.append({"doc_id": d, "chunk_id": cid, "rank": v["rank"], "heading": r[0], "text": r[1], "fusion": v.get("fusion")})
    sit = ""
    if t and t.doc_ids:
        sit = "\n".join(x["text"] for x in tb._chunks([t.doc_ids[0]], visibility=["situation"])[:3])
    out = {"on": on, "kind": kind, "answer": ans, "concepts": concepts, "search_s": round(t_search, 2), "total_s": round(total, 2),
           "evidence": ev, "question": t.question if t else None, "situation": t.situation if t else None,
           "fallback": t.fallback if t else True, "checks": t.checks if t else q, "timing": (t.meta.get("timing") if t else None),
           "fusion_meta": (t.meta.get("fusion") if t else None), "tail_doc_situation": sit,
           "calls": [list(x) for x in calls], "session_id": run.session_id}
    return out, tb


def judge(c, sid, prompt):
    try:
        return router.call(c, sid, 99, "measure_judge", prompt, 2, max_tokens=60)
    except Exception as e:  # noqa: BLE001
        return {"error": type(e).__name__}


def main():
    global SRC
    ap = argparse.ArgumentParser(description="꼬리 검색 RAG-Fusion 끔/켬 비교(사내 모델)")
    ap.add_argument("--src", default=str(SRC), help="측정 기록 폴더(s2_*_agent_1.json). 기본 data/remeasure_card8/8b")
    ap.add_argument("--out", default=str(ROOT / "data" / "fusion_compare" / datetime.date.today().isoformat()),
                    help="결과 폴더. 기본 data/fusion_compare/<오늘 날짜>")
    ap.add_argument("cases", nargs="*", help="돌릴 사례 ID(c01…). 비우면 전부")
    args = ap.parse_args()
    SRC = pathlib.Path(args.src)
    out_dir = pathlib.Path(args.out)
    (out_dir / "raw").mkdir(parents=True, exist_ok=True)
    want = set(args.cases)
    print("internal model:", settings()["llm"]["internal"]["model"], "fusion cfg:", settings()["s2"]["tail_fusion"], flush=True)
    with psycopg.connect(conftest.DB, autocommit=True) as c:
        c.execute("SELECT set_config('app.test_advance','on',false)")
        for cid, fname, item, kind in CASES:
            if want and cid not in want:
                continue
            dest = out_dir / "raw" / f"{cid}.json"
            if dest.exists():
                print(cid, "skip(있음)", flush=True)
                continue
            rec = json.loads((SRC / fname).read_text(encoding="utf-8"))
            off, _ = one_arm(c, rec, item, kind, False)
            on, tb = one_arm(c, rec, item, kind, True)
            settings()["s2"]["tail_fusion"]["enabled"] = False
            # 판정: 켠 쪽이 나눈 개념(같은 목록)으로 두 쪽 근거를 같이 본다. 근거 순서는 섞고 어느 쪽인지 알리지 않는다
            concepts = on["concepts"].get("list") or []
            sid = on["session_id"]
            chunks = {e["chunk_id"]: e for arm in (off, on) for e in arm["evidence"]}
            pairs = [(ci, ch) for ci in range(len(concepts)) for ch in chunks]
            random.Random(cid).shuffle(pairs)
            rel = {}
            for ci, ch in pairs:
                e = chunks[ch]
                rel[f"{ci}|{ch}"] = judge(c, sid, REL.format(c=concepts[ci], d=f"[{e['heading']}]\n{e['text'][:1500]}"))
            ans_rel = {ch: judge(c, sid, REL.format(c=off["answer"], d=f"[{chunks[ch]['heading']}]\n{chunks[ch]['text'][:1500]}")) for ch in chunks}
            qual = {}
            for arm in (off, on):
                if arm["question"]:
                    qual["on" if arm["on"] else "off"] = judge(c, sid, QUAL.format(a=arm["answer"], card=arm["situation"] or "(없음)", q=arm["question"],
                                                                               ev=arm["tail_doc_situation"] or "(없음)"))
            res = {"case": cid, "file": fname, "prev_item": item, "kind": kind, "family": rec["family"], "concepts": concepts,
                   "off": off, "on": on, "judge": {"concept_rel": rel, "answer_rel": ans_rel, "quality": qual}}
            dest.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
            print(cid, kind, "concepts", len(concepts), "off", off["total_s"], "s on", on["total_s"], "s", flush=True)
        myseed.cleanup(c)


if __name__ == "__main__":
    main()

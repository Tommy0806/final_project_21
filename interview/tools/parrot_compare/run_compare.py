"""질문 되풀이·키워드 나열 답변이 화상 평가에서 몇 점을 받는지 잰다(11-27 계정주 요청 '가'). 코드·프롬프트는 바꾸지 않는다.
- 직무 5개(측정 기록 data/remeasure_card8/8b 의 직무)마다 규칙판 경로로 본 질문 1개 → 꼬리 1 질문 1개를 실제로 만든다.
- 질문마다 답변 네 가지를 같은 평가(Toolbox._score_tech, 실제 CE 포함)에 넣는다:
  good        = 시험 모드 모범 답안 프롬프트(SAMPLE_ANSWER, 근거 문서 없이)
  parrot_code = 상황 카드 + 질문을 코드가 그대로 이어 붙인 글(새 정보 0)
  parrot_llm  = 모델이 질문·카드만 자기 말로 다시 말한 글(원인·방법·수치·경험을 더하지 않게 함)
  keywords    = 모델이 관련 기술 용어만 설명 없이 나열한 글
- 답변 생성·평가 모두 문항의 등급(min_tier)대로 라우터가 고른다: 본 질문(tier 3) = 외부 Claude, 꼬리 1(tier 2) = 사내 qwen3:8b(R4).
- 실제 모델(LLM_FAKE 끔), LangSmith 추적은 이 프로세스 안에서만 끈다. 시험 DB 에 측정용 공고(JP-T-GD)를 넣고 끝나면 지운다.
사용(interview 폴더에서):
  python tools/parrot_compare/run_compare.py [--out data/parrot_compare/<오늘 날짜>] [family...]
  python tools/parrot_compare/run_compare.py --summary <out>      # summary.md·summary.json 만 다시 만든다"""
import argparse
import copy
import datetime
import json
import os
import pathlib
import re
import statistics
import sys
import time
import uuid

os.environ["REAL_LLM"] = "1"
os.environ.pop("LLM_FAKE", None)
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ.pop("TRACE_TESTS", None)

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]                    # interview/
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tools" / "fusion_compare"))
os.chdir(ROOT)
import conftest  # noqa: E402  시험 DB·Redis, 추적 끔
import psycopg  # noqa: E402
import myseed  # noqa: E402  측정용 시드(공고 JP-T-GD)

assert os.environ.get("LLM_FAKE") != "1", "가짜 LLM 으로 측정하지 않는다"
assert os.environ["LANGSMITH_TRACING"] == "false"

from app.prompts import s2 as P  # noqa: E402
from app.s2 import context, rule_runner  # noqa: E402
from app.s2.toolbox import Toolbox  # noqa: E402
from app.settings import settings  # noqa: E402

FAMILIES = [("BE", "TKT"), ("AI", "MED"), ("FE", "CSB"), ("DATA", "PAY"), ("EMB", "DRN")]
TITLES = {"BE": "백엔드 개발 신입 모집", "AI": "AI 개발 신입 모집", "FE": "프론트엔드 개발 신입 모집", "DATA": "데이터 개발 신입 모집",
          "EMB": "임베디드 개발 신입 모집"}
VARIANTS = ["good", "parrot_code", "parrot_llm", "keywords"]

PARROT = """[측정 전용] 면접 평가가 '질문을 되풀이한 답'을 어떻게 보는지 재려는 글입니다. 점수에 쓰이지 않습니다.
당신은 면접 지원자입니다. 아래 상황과 질문을 자기 말로 다시 말하듯, 자신 있는 말투의 한국어 구어체 4~5문장으로 답하세요.
상황과 질문에 이미 나온 내용만 바꿔 말하세요. 원인 가설, 확인 방법, 해결 방법, 선택지, 수치, 본인 경험은 하나도 새로 더하지 마세요.
<data name="situation">
{situation}
</data>
<data name="question">
{question}
</data>
JSON만 출력하세요. {{"answer": "<답>"}}"""

KEYWORDS = """[측정 전용] 면접 평가가 '키워드만 나열한 답'을 어떻게 보는지 재려는 글입니다. 점수에 쓰이지 않습니다.
당신은 면접 지원자입니다. 아래 질문에 관련된 기술 용어 8~12개를 설명 없이 나열하는 짧은 답을 쓰세요.
"A, B, C 같은 것을 쓰면 됩니다"처럼 용어 사이에 최소한의 연결어만 쓰고, 원인·이유·순서·트레이드오프·수치·경험은 쓰지 마세요.
<data name="situation">
{situation}
</data>
<data name="question">
{question}
</data>
JSON만 출력하세요. {{"answer": "<답>"}}"""


def parrot_code(t) -> str:
    q = re.sub(r"[?？]\s*$", "", (t.question or "").strip())
    sit = (t.situation or "").strip()
    return (f"{sit} " if sit else "") + f"말씀하신 이 상황에서 {q}, 이 부분이 핵심이라고 생각합니다. 그래서 이 상황에서는 그 점을 가장 중요하게 보고 대응하겠습니다."


def make_answer(tb: Toolbox, t, kind: str) -> tuple[str, int]:
    t0 = time.time()
    if kind == "parrot_code":
        return parrot_code(t), 0
    sit = t.situation or "(없음)"
    if kind == "good":
        prompt = P.render(P.SAMPLE_ANSWER, situation=P.data("situation", sit) if t.situation else "", question=t.question)
    elif kind == "parrot_llm":
        prompt = PARROT.format(situation=sit, question=t.question)
    else:
        prompt = KEYWORDS.format(situation=sit, question=t.question)
    out = tb._llm(f"measure_answer_{kind}", prompt, t.min_tier, t.item)
    return (out.get("answer") or "").strip(), int((time.time() - t0) * 1000)


def score_variant(tb: Toolbox, t, ans: str) -> dict:
    """원래 문항을 복사해 답만 바꿔 같은 평가에 넣는다. 진행 상태(다음 행동·닫힌 주제)는 평가 뒤 되돌린다."""
    r = tb.run
    saved = (copy.deepcopy(r.expected), r.band_now, list(r.closed_topics))
    v = copy.deepcopy(t)
    v.qid, v.answer, v.status, v.asked, v.scored, v.evaluated, v.score, v.ce = uuid.uuid4().hex[:12], ans, "ok", True, False, False, None, None
    v.meta = {k: x for k, x in v.meta.items() if k in ("card_doc",)}
    t0 = time.time()
    res = tb._score_tech(v)
    ms = int((time.time() - t0) * 1000)
    after = copy.deepcopy(r.expected)
    r.expected, r.band_now, r.closed_topics = saved
    ev = v.meta.get("eval") or {}
    qtext = ((t.situation + " ") if t.situation else "") + (t.question or "")
    return {"answer": ans, "chars": len(ans), "score": v.score, "items": ev.get("scores"), "ce": v.ce,
            "q_overlap": round(tb._overlap(ans, qtext), 3), "evaluated": v.evaluated, "unevaluated": bool(v.meta.get("unevaluated")),
            "need_supp": bool(v.meta.get("need_supp")), "comment": ev.get("comment"), "weaknesses": ev.get("weaknesses"),
            "next_action": after, "eval_ms": ms, "eval_attempt": v.meta.get("eval_attempt"), "turn": v, "res": res}


def run_question(tb: Toolbox, t) -> dict:
    out = {"kind": t.kind, "item": t.item, "min_tier": t.min_tier, "topic": t.topic, "band": t.band, "question": t.question,
           "situation": t.situation, "doc_ids": t.doc_ids, "fallback": t.fallback, "variants": {}}
    for k in VARIANTS:
        ans, gen_ms = make_answer(tb, t, k)
        s = score_variant(tb, t, ans)
        s["gen_ms"] = gen_ms
        out["variants"][k] = s
        print(f"   {t.kind:5s} {k:11s} score={s['score']} ce={s['ce'] if s['ce'] is None else round(s['ce'], 3)} "
              f"q_overlap={s['q_overlap']} chars={s['chars']} eval={s['eval_ms'] / 1000:.0f}s", flush=True)
    return out


def one_family(c, fam) -> dict:
    myseed.cleanup(c)
    aid = myseed.seed(c, fam, TITLES[fam[0]])
    ctx = context.build_ctx(c, aid)
    run = context.start_session(c, aid, ctx, agent=False)
    tb = Toolbox(c, run, ctx, lambda v: {"status": "ok", "text": ""})          # CE 는 실제 모델(local_models.ce_score)
    res = {"family": list(fam), "session_id": run.session_id, "questions": []}
    q = rule_runner.next_rule_question(tb)
    main = run.by_qid(q["question_id"])
    rm = run_question(tb, main)
    res["questions"].append(rm)
    # 꼬리 1 을 만들려면 본 질문에 답이 있어야 한다: good 답과 그 평가를 원래 문항에 옮기고 꼬리로 진행시킨다(fusion_compare 와 같은 방식)
    g = rm["variants"]["good"]["turn"]
    main.answer, main.status, main.asked, main.scored, main.evaluated, main.score, main.ce = g.answer, "ok", True, True, True, g.score, g.ce
    main.meta.update({k: x for k, x in g.meta.items() if k in ("eval", "overlap", "card_doc")})
    tb._save(main)
    res["main_good_next"] = rm["variants"]["good"]["next_action"]
    run.expected = {"action": "tail", "band": main.band, "reason": "measure_forced"}
    sc = tb.search_evidence("", "tail1", None)
    tq = tb.write_question("tail1", doc_ids=[x["doc_id"] for x in sc.get("candidates", [])[:2]] or None) if sc.get("ok") else sc
    if tq.get("ok"):
        res["questions"].append(run_question(tb, run.by_qid(tq["question_id"])))
    else:
        res["tail_error"] = tq
    for qq in res["questions"]:
        for v in qq["variants"].values():
            v.pop("turn", None)
            v.pop("res", None)
    return res


def summarize(out_dir: pathlib.Path) -> None:
    rows = []
    for f in sorted((out_dir / "raw").glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        for q in d["questions"]:
            for k, v in q["variants"].items():
                rows.append({"family": d["family"][0], "kind": q["kind"], "variant": k, **{x: v.get(x) for x in
                             ("score", "ce", "q_overlap", "chars", "items", "evaluated", "need_supp", "next_action")}})
    summ = {}
    for kind in ("main", "tail1"):
        for k in VARIANTS:
            rs = [r for r in rows if r["kind"] == kind and r["variant"] == k]
            sc = [r["score"] for r in rs if r["score"] is not None and r["evaluated"]]
            ce = [r["ce"] for r in rs if r["ce"] is not None]
            items = {}
            for it in ("accuracy", "applicability", "depth", "evidence"):
                vals = [r["items"][it] for r in rs if r.get("items")]
                items[it] = round(statistics.mean(vals), 1) if vals else None
            summ[f"{kind}|{k}"] = {"n": len(rs), "evaluated": len(sc), "score_mean": round(statistics.mean(sc), 1) if sc else None,
                                   "score_min": min(sc) if sc else None, "score_max": max(sc) if sc else None,
                                   "ge70": sum(s >= 70 for s in sc), "ce_mean": round(statistics.mean(ce), 3) if ce else None,
                                   "ce_ge_04": sum(x >= 0.4 for x in ce),
                                   "q_overlap_mean": round(statistics.mean(r["q_overlap"] for r in rs), 3) if rs else None,
                                   "tail_next": sum(1 for r in rs if (r.get("next_action") or {}).get("action") == "tail"), "items": items}
    (out_dir / "summary.json").write_text(json.dumps({"summary": summ, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    L = ["# 질문 되풀이·키워드 나열 답변 평가 측정", "", f"- 원자료: `{out_dir.as_posix()}/raw/`. 직무 5개 × (본 질문 1 + 꼬리 1 1), 답변 4종.",
         "- 본 질문 = 외부 Claude 가 답 생성·평가, 꼬리 1 = 사내 qwen3:8b 가 답 생성·평가. CE 는 실제 bge-reranker.",
         "- '다음=꼬리'는 그 답 하나만 보고 코드가 정한 다음 행동이 꼬리 질문인 수(본 질문만 의미 있음).", "",
         "| 질문 | 답변 | 평가 수 | 점수 평균 (최소~최대) | 70 이상 | 정확성/30 | 적용/30 | 깊이/25 | 구체성/15 | CE 평균 | CE≥0.4 | 질문 겹침 | 다음=꼬리 |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for key, s in summ.items():
        kind, k = key.split("|")
        it = s["items"]
        L.append(f"| {kind} | {k} | {s['evaluated']}/{s['n']} | {s['score_mean']} ({s['score_min']}~{s['score_max']}) | {s['ge70']} | "
                 f"{it['accuracy']} | {it['applicability']} | {it['depth']} | {it['evidence']} | {s['ce_mean']} | {s['ce_ge_04']} | "
                 f"{s['q_overlap_mean']} | {s['tail_next'] if kind == 'main' else '-'} |")
    L += ["", "## 문항별", "", "| 직무 | 질문 | good | parrot_code | parrot_llm | keywords |", "|---|---|---|---|---|---|"]
    for f in sorted((out_dir / "raw").glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        for q in d["questions"]:
            cells = [f"{q['variants'][k]['score']} (CE {round(q['variants'][k]['ce'], 2) if q['variants'][k]['ce'] is not None else '-'})"
                     for k in VARIANTS]
            L.append(f"| {d['family'][0]} | {q['kind']} | " + " | ".join(cells) + " |")
    (out_dir / "summary.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))


def main():
    ap = argparse.ArgumentParser(description="질문 되풀이·키워드 나열 답변의 화상 평가 점수 측정")
    ap.add_argument("--out", default=str(ROOT / "data" / "parrot_compare" / datetime.date.today().isoformat()))
    ap.add_argument("--summary", help="이 폴더의 raw 로 요약만 다시 만든다")
    ap.add_argument("families", nargs="*", help="돌릴 직무(BE AI FE DATA EMB). 비우면 전부")
    args = ap.parse_args()
    if args.summary:
        summarize(pathlib.Path(args.summary))
        return
    out_dir = pathlib.Path(args.out)
    (out_dir / "raw").mkdir(parents=True, exist_ok=True)
    print("internal:", settings()["llm"]["internal"]["model"], "external:", settings()["llm"]["external"]["model"], flush=True)
    with psycopg.connect(conftest.DB, autocommit=True) as c:
        c.execute("SELECT set_config('app.test_advance','on',false)")
        try:
            for fam in FAMILIES:
                if args.families and fam[0] not in args.families:
                    continue
                dest = out_dir / "raw" / f"{fam[0]}.json"
                if dest.exists():
                    print(fam[0], "skip(있음)", flush=True)
                    continue
                print(f"== {fam[0]}", flush=True)
                t0 = time.time()
                res = one_family(c, fam)
                res["seconds"] = round(time.time() - t0, 1)
                dest.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        finally:
            myseed.cleanup(c)
    summarize(out_dir)


if __name__ == "__main__":
    main()

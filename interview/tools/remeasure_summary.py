"""13단계 재측정 요약: data/remeasure/*.json → 표(마크다운)와 data/remeasure/summary.json.
에이전트판과 규칙판의 차이는 평균 차이와 대략의 구간(평균 차 ± 2·표준오차)으로 적는다. 표본이 작아(S2 3판, S1 5회) 구간이 넓으면 우열을 가리지 않는다."""
import glob
import json
import math
import pathlib
import statistics as st
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
D = ROOT / "data" / "remeasure"


def load(prefix):
    return [json.loads(pathlib.Path(f).read_text(encoding="utf-8")) for f in sorted(glob.glob(str(D / f"{prefix}_*.json")))]


def ms(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return None, None
    return st.mean(xs), (st.stdev(xs) if len(xs) > 1 else 0.0)


def diff(a, b):
    """a - b 의 평균 차와 대략의 구간(±2·SE). 표본이 적어 참고만 한다."""
    (ma, sa), (mb, sb) = ms(a), ms(b)
    if ma is None or mb is None:
        return None
    se = math.sqrt((sa ** 2) / max(len(a), 1) + (sb ** 2) / max(len(b), 1))
    return {"diff": round(ma - mb, 2), "lo": round(ma - mb - 2 * se, 2), "hi": round(ma - mb + 2 * se, 2), "decidable": not (ma - mb - 2 * se <= 0 <= ma - mb + 2 * se)}


def pct(xs, q):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    k = (len(xs) - 1) * q
    f, c = math.floor(k), math.ceil(k)
    return xs[f] if f == c else xs[f] + (xs[c] - xs[f]) * (k - f)


def s2():
    rows = load("s2")
    out, lines = {}, ["## S2 화상 면접 (사람 × 판, 회차별 값과 평균)", "",
                      "| 지원자(답 수준) | 판 | 기술 점수 | 평균 ± 표준편차 | 꼬리 | 재질문 | 보충 | 대체 | 도구 거절 | 누출 | LLM 호출(에이전트) | 면접 시간(초) |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for person in ("T01", "T02", "B07"):
        for ver in ("agent", "rule"):
            g = [r for r in rows if r["person"] == person and r["version"] == ver]
            if not g:
                continue
            m, s = ms([r["tech_score"] for r in g])
            out[f"{person}_{ver}"] = {"n": len(g), "tech_mean": m, "tech_sd": s}
            lines.append(f"| {person}({g[0]['level']}) | {ver} | {' / '.join(str(r['tech_score']) for r in g)} | {m:.1f} ± {s:.1f} | {'/'.join(str(r['tails']) for r in g)} | "
                         f"{'/'.join(str(r['retries']) for r in g)} | {'/'.join(str(r['supps']) for r in g)} | {sum(r['fallbacks'] for r in g)} | {sum(r['rejected'] for r in g)} | "
                         f"{sum(r['leak_rows'] for r in g)} | {round(st.mean(r['llm_calls'] for r in g))}({round(st.mean(r['agent_calls'] for r in g))}) | {round(st.mean(r['seconds'] for r in g))} |")
    lines += ["", "### 에이전트판 − 규칙판 (기술 점수, 평균 차와 대략의 구간 ±2·SE)", "", "| 지원자 | 차이 | 구간 | 우열 판단 |", "|---|---|---|---|"]
    for person in ("T01", "T02", "B07"):
        a = [r["tech_score"] for r in rows if r["person"] == person and r["version"] == "agent"]
        b = [r["tech_score"] for r in rows if r["person"] == person and r["version"] == "rule"]
        d = diff(a, b)
        if d:
            out[f"{person}_diff"] = d
            lines.append(f"| {person} | {d['diff']:+.1f} | [{d['lo']:+.1f}, {d['hi']:+.1f}] | {'구간이 0을 넘지 않음(차이 있음)' if d['decidable'] else '가릴 수 없음'} |")
    # 답 수준별 점수(본 질문과 꼬리 질문을 나눠서)
    lines += ["", "### 답 수준별 문항 점수 (모든 판)", "", "| 지원자(답 수준) | 본 질문 평균 | 꼬리 질문 평균 | 다시 묻기 평균 | 꼬리 개수 합 |", "|---|---|---|---|---|"]
    for person in ("T01", "T02", "B07"):
        g = [r for r in rows if r["person"] == person]
        if not g:
            continue
        main = [t["score"] for r in g for t in r["turns"] if t["kind"] == "main" and t["score"] is not None]
        tail = [t["score"] for r in g for t in r["turns"] if t["kind"] in ("tail1", "tail2") and t["score"] is not None]
        retry = [t["score"] for r in g for t in r["turns"] if t["kind"] == "retry" and t["score"] is not None]
        f = lambda xs: f"{st.mean(xs):.1f} (n={len(xs)})" if xs else "—"  # noqa: E731
        lines.append(f"| {person}({g[0]['level']}) | {f(main)} | {f(tail)} | {f(retry)} | {sum(r['tails'] for r in g)} |")
        out[f"{person}_items"] = {"main": st.mean(main) if main else None, "tail": st.mean(tail) if tail else None, "retry": st.mean(retry) if retry else None}
    return out, lines


def s1():
    rows = load("s1")
    out, lines = {}, ["", "## S1 코딩 3번 준비 (시나리오 × 판)", "",
                      "| 시나리오 | 판 | 회차 | 1회차 검증 통과 | 대체 문제 | critic | 수정 | 3번 준비 p50 / p95 / 최대(초) | 작업 LLM 호출/회 | 에이전트 호출/회 | 도구 거절 | 규칙판 전환 | 오류 |",
                      "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for sc in ("normal", "low"):
        for ver in ("agent", "rule"):
            g = [r for r in rows if r["scenario"] == sc and r["version"] == ver]
            if not g:
                continue
            secs = [r["elapsed_s"] if r["elapsed_s"] is not None else r["seconds"] for r in g]
            fv = [r["first_verify_ok"] for r in g if r["first_verify_ok"] is not None]
            switch = sum(1 for r in g if ver == "agent" and r.get("path") and "rule" in str(r["path"]))
            out[f"{sc}_{ver}"] = {"n": len(g), "p50": pct(secs, .5), "p95": pct(secs, .95), "max": max(secs)}
            lines.append(f"| {sc} | {ver} | {len(g)} | {sum(fv)}/{len(fv)} | {sum(1 for r in g if r['fallback'])} | {sum(1 for r in g if r.get('critic_ran'))} | "
                         f"{sum((r.get('rewrites') or 0) for r in g)} | {pct(secs, .5):.0f} / {pct(secs, .95):.0f} / {max(secs):.0f} | {st.mean((r.get('llm_calls_work') or 0) for r in g):.1f} | "
                         f"{st.mean(r['agent_calls'] for r in g):.1f} | {sum(len(r['rejected']) for r in g)} | {switch} | {sum(1 for r in g if r['error'])} |")
    grading = [x for r in rows for x in r.get("grading_ms") or []]
    if grading:
        lines += ["", f"제출 채점 시간(1·2번 정답·오답 제출 {len(grading)}건): p50 {pct(grading, .5) / 1000:.1f}초 · p95 {pct(grading, .95) / 1000:.1f}초 · 최대 {max(grading) / 1000:.1f}초"]
        out["grading_ms"] = {"n": len(grading), "p50": pct(grading, .5), "p95": pct(grading, .95), "max": max(grading)}
    return out, lines


if __name__ == "__main__":
    o2, l2 = s2()
    o1, l1 = s1()
    (D / "summary.json").write_text(json.dumps({"s2": o2, "s1": o1}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    text = "\n".join(l2 + l1)
    (D / "summary.md").write_text(text, encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(text)

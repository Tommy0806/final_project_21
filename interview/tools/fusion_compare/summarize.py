"""raw/*.json → summary.json·summary.md (끔 vs 켬 나란히). LLM·DB 를 부르지 않는다.
사용: python tools/fusion_compare/summarize.py [결과 폴더]   (기본 data/fusion_compare/<오늘 날짜>)"""
import datetime
import json
import pathlib
import statistics as st
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
D = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "fusion_compare" / datetime.date.today().isoformat()
if not (D / "raw").is_dir():
    sys.exit(f"raw 폴더가 없다: {D / 'raw'}")
rows = []


def sc(x, k="score"):
    v = (x or {}).get(k)
    return v if isinstance(v, (int, float)) else None


for f in sorted((D / "raw").glob("c*.json")):
    r = json.loads(f.read_text(encoding="utf-8"))
    cs = r["concepts"]
    rel, arel, qual = r["judge"]["concept_rel"], r["judge"]["answer_rel"], r["judge"]["quality"]
    row = {"case": r["case"], "kind": r["kind"], "family": "/".join(r["family"]), "concepts": len(cs),
           "fusion_used": bool((r["on"]["fusion_meta"] or {}).get("used"))}
    off_docs = [e["chunk_id"] for e in r["off"]["evidence"]]
    on_docs = [e["chunk_id"] for e in r["on"]["evidence"]]
    row["same_evidence"] = sorted(off_docs) == sorted(on_docs)
    for arm in ("off", "on"):
        a = r[arm]
        chs = [e["chunk_id"] for e in a["evidence"]]
        best = []
        for ci in range(len(cs)):
            vals = [sc(rel.get(f"{ci}|{ch}")) for ch in chs]
            vals = [v for v in vals if v is not None]
            best.append(max(vals) if vals else 0)
        row[f"{arm}_coverage2"] = (sum(1 for b in best if b >= 2) / len(best)) if best else None     # 개념 중 근거가 직접 다룬 비율
        row[f"{arm}_concept_best_mean"] = (sum(best) / len(best)) if best else None
        av = [sc(arel.get(ch)) for ch in chs]
        av = [v for v in av if v is not None]
        row[f"{arm}_answer_rel"] = (sum(av) / len(av)) if av else None
        q = qual.get(arm) or {}
        ck = a["checks"] or {}
        row[f"{arm}_on_topic"] = sc(q, "on_topic")
        row[f"{arm}_uses_ev"] = sc(q, "uses_evidence")
        row[f"{arm}_fallback"] = bool(a["fallback"])
        row[f"{arm}_safe_frame"] = bool(ck.get("safe_frame"))
        row[f"{arm}_rewritten"] = bool(ck.get("fixed"))
        row[f"{arm}_card"] = bool(a["situation"])
        row[f"{arm}_total_s"] = a["total_s"]
        row[f"{arm}_search_s"] = a["search_s"]
        row[f"{arm}_question"] = a["question"]
    row["split_s"] = round((r["on"]["concepts"].get("ms") or 0) / 1000, 1)
    rows.append(row)


def mean(k, sub=None):
    xs = [r[k] for r in (sub or rows) if r.get(k) is not None]
    return round(st.mean(xs), 2) if xs else None


def cnt(k, sub=None):
    return sum(1 for r in (sub or rows) if r.get(k))


multi = [r for r in rows if r["fusion_used"]]
summary = {"n": len(rows), "fusion_used": len(multi), "same_evidence": cnt("same_evidence"), "arms": {}}
for arm in ("off", "on"):
    summary["arms"][arm] = {k: mean(f"{arm}_{k}") for k in ("coverage2", "concept_best_mean", "answer_rel", "on_topic", "uses_ev", "total_s", "search_s")}
    summary["arms"][arm].update({k: cnt(f"{arm}_{k}") for k in ("fallback", "safe_frame", "rewritten", "card")})
    summary["arms"][arm]["multi_only"] = {k: mean(f"{arm}_{k}", multi) for k in ("coverage2", "concept_best_mean", "answer_rel", "on_topic", "uses_ev", "total_s")}
summary["split_s_mean"] = mean("split_s")
(D / "summary.json").write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")

L = ["| 사례 | 종류 | 개념 | Fusion | 근거 같음 | 개념 직접(끔/켬) | 답변 관련(끔/켬) | 이어짐(끔/켬) | 근거 사용(끔/켬) | 안전틀(끔/켬) | 시간 s(끔/켬) |", "|" + "---|" * 11]
for r in rows:
    f = lambda k: "-" if r.get(k) is None else (f"{r[k]:.2f}" if isinstance(r[k], float) else str(r[k]))  # noqa: E731
    L.append(f"| {r['case']} | {r['kind']} | {r['concepts']} | {'예' if r['fusion_used'] else '아니오'} | {'예' if r['same_evidence'] else '아니오'} | "
             f"{f('off_coverage2')}/{f('on_coverage2')} | {f('off_answer_rel')}/{f('on_answer_rel')} | {f('off_on_topic')}/{f('on_on_topic')} | "
             f"{f('off_uses_ev')}/{f('on_uses_ev')} | {int(r['off_safe_frame'])}/{int(r['on_safe_frame'])} | {r['off_total_s']}/{r['on_total_s']} |")
(D / "summary.md").write_text("\n".join(L) + "\n\n```\n" + json.dumps(summary, ensure_ascii=False, indent=1) + "\n```\n", encoding="utf-8")
print("\n".join(L))
print(json.dumps(summary, ensure_ascii=False, indent=1))

"""⑥ 4b(data/remeasure_card5/4b) 와 ⑦ 8b(data/remeasure_card6/8b) 비교. 같은 하네스·같은 지원자·num_ctx 12288."""
import glob, json, pathlib, re, statistics, sys
sys.path.insert(0, ".")
sys.stdout.reconfigure(encoding="utf-8")
from app.s2 import checks
SAFE = re.compile(r"^'.*'라고 하셨는데, 그렇게 판단한 근거와 확인 방법을 설명해 주세요\.$|^방금 답변에서 판단한 근거와 확인 방법")
P = ["T01", "N24", "N25", "N26", "JP-EMB-01_구태현"]
def load(d):
    return {r["person"]: r for r in (json.loads(pathlib.Path(f).read_text(encoding="utf-8")) for f in glob.glob(d + "/s2_*.json"))}
sets = [("⑥ 4b", load("data/remeasure_card5/4b")), ("⑦ 8b", load("data/remeasure_card6/8b"))]
print("| 측정 | 모델 | 꼬리 | 안전 틀 | 예/아니오형 | 카드 붙음 | 카드 '회사…' | 꼬리 점수 평균 | 기술 점수 평균 | 사내 평가 실패 | 한 판 평균(초) |")
print("|---|---|---|---|---|---|---|---|---|---|---|")
for name, s in sets:
    tails = [t for p in P for t in s[p]["turns"] if t["kind"] in ("tail1", "tail2")]
    safe = sum(1 for t in tails if SAFE.search(t["question"] or "") or (t.get("checks") or {}).get("safe_frame"))
    yn = sum(1 for t in tails if checks.is_yes_no(t["question"] or ""))
    cards = [t["situation"] for t in tails if t.get("situation")]
    co = sum(1 for c in cards if any(w in c for w in checks.CARD_SOURCE_PHRASES))
    ts = [t["score"] for t in tails if t["score"] is not None]
    tech = sum(s[p]["tech_score"] for p in P) / len(P)
    fails = sum(c[3] for p in P for c in s[p]["calls"] if c[0] == "ollama" and c[1] == "eval")
    sec = sum(s[p]["seconds"] for p in P) / len(P)
    models = sorted({s[p].get("internal_model") or "?" for p in P})
    print(f"| {name} | {','.join(models)} | {len(tails)} | {safe} | {yn} | {len(cards)} | {co} | {sum(ts)/len(ts):.1f} | {tech:.1f} | {fails} | {sec:.0f} |")
print("\n| 지원자 | 4b 기술 | 8b 기술 | 4b 꼬리/안전 틀 | 8b 꼬리/안전 틀 | 4b 초 | 8b 초 |")
print("|---|---|---|---|---|---|---|")
for p in P:
    a, b = sets[0][1][p], sets[1][1][p]
    print(f"| {p} | {a['tech_score']:.2f} | {b['tech_score']:.2f} | {a['tails']}/{a['safe_frames']} | {b['tails']}/{b['safe_frames']} | {a['seconds']:.0f} | {b['seconds']:.0f} |")
print("\n사내 호출 시간(초, 중앙값)")
for name, s in sets:
    by = {}
    for p in P:
        for c in s[p]["calls"]:
            if c[0] == "ollama":
                by.setdefault(c[1], []).append(c)
    print(name, {k: (len(v), v[0][2:] if v else None) for k, v in by.items()})
print("\n==== ⑦ 8b 꼬리 질문")
s = sets[1][1]
for p in P:
    for t in s[p]["turns"]:
        if t["kind"] in ("tail1", "tail2"):
            ch = t.get("checks") or {}
            print(f"\n[{p} {t['item']} {t['kind']} 점수 {t['score']}] safe={ch.get('safe_frame')} flags={ch.get('code_flags')}→{ch.get('code_flags_after')} card_fixed={ch.get('card_fixed')}")
            if t.get("situation"): print("  카드:", t["situation"])
            print("  질문:", t["question"])

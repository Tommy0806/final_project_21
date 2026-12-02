import glob, json, pathlib, re, sys
sys.path.insert(0, ".")
sys.stdout.reconfigure(encoding="utf-8")
from app.s2 import checks
SAFE = re.compile(r"^'.*'라고 하셨는데, 그렇게 판단한 근거와 확인 방법을 설명해 주세요\.$|^방금 답변에서 판단한 근거와 확인 방법")
def load(dirs):
    out = {}
    for d in dirs:
        for f in glob.glob(d + "/s2_*.json"):
            r = json.loads(pathlib.Path(f).read_text(encoding="utf-8")); out[r["person"]] = r
    return out
sets = [("① 카드 전", load(["data/remeasure_family/4b", "data/remeasure_text"])), ("② 카드 1차", load(["data/remeasure_card/4b"])), ("③ 카드+끝말·고쳐쓰기", load(["data/remeasure_card2/4b"])), ("④ 카드 고쳐쓰기+이 상황 맞춤", load(["data/remeasure_card3/4b"])), ("⑤ 상황입니다 규칙 뺌+끝말 2차+방법 금지+num_ctx", load(["data/remeasure_card4/4b"])), ("⑥ 질문은 카드 상황에 대해", load(["data/remeasure_card5/4b"]))]
P = ["T01", "N24", "N25", "N26", "JP-EMB-01_구태현"]
print("| 측정 | 꼬리 | 안전 틀 | 예/아니오형(새 점검 기준) | 카드 붙음 | 카드 '회사에서' | 꼬리 점수 평균 | 기술 점수 평균 | 사내 평가 실패 |")
for name, s in sets:
    tails = [t for p in P for t in s[p]["turns"] if t["kind"] in ("tail1","tail2")]
    safe = sum(1 for t in tails if SAFE.search(t["question"] or "") or (t.get("checks") or {}).get("safe_frame"))
    yn = sum(1 for t in tails if checks.is_yes_no(t["question"] or ""))
    cards = [t["situation"] for t in tails if t.get("situation")]
    co = sum(1 for c in cards if any(w in c for w in checks.CARD_SOURCE_PHRASES))
    ts = [t["score"] for t in tails if t["score"] is not None]
    tech = sum(s[p]["tech_score"] for p in P) / len(P)
    fails = sum(c[3] for p in P for c in s[p]["calls"] if c[0] == "ollama" and c[1] in ("eval",))
    print(f"| {name} | {len(tails)} | {safe} | {yn} | {len(cards)} | {co} | {sum(ts)/len(ts):.1f} | {tech:.1f} | {fails} |")
print()
for p in P:
    print(p, [ (n, s[p]["tech_score"]) for n, s in sets])
print("\n==== ⑥ 꼬리 질문")
s = sets[5][1]
for p in P:
    for t in s[p]["turns"]:
        if t["kind"] in ("tail1","tail2"):
            ch = t.get("checks") or {}
            print(f"\n[{p} {t['item']} {t['kind']} 점수 {t['score']}] card={ch.get('card')} flags={ch.get('code_flags')}→{ch.get('code_flags_after')} fixed={ch.get('fixed')} safe={ch.get("safe_frame")} card_fixed={ch.get("card_fixed")} undangle={(ch.get("undangle") or {}).get("how")}")
            if t.get("situation"): print("  카드:", t["situation"])
            print("  질문:", t["question"])

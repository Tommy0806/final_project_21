import glob, json, pathlib, re, sys
sys.stdout.reconfigure(encoding="utf-8")
SAFE = re.compile(r"^'.*'라고 하셨는데, 그렇게 판단한 근거와 확인 방법을 설명해 주세요\.$|^방금 답변에서 판단한 근거와 확인 방법")
YN = re.compile(r"(수 있을까요|가능한가|있을까요|있는가|할까요|인가요|있나요|나요)\s*[?？]?\s*$")
def load(dirs):
    out = {}
    for d in dirs:
        for f in glob.glob(d + "/s2_*.json"):
            r = json.loads(pathlib.Path(f).read_text(encoding="utf-8")); out[r["person"]] = r
    return out
before = load(["data/remeasure_family/4b", "data/remeasure_text"]); after = load(["data/remeasure_card/4b"])
tot = {"b": [0,0,0,0], "a": [0,0,0,0,0]}
for p in ["T01", "N24", "N25", "N26", "JP-EMB-01_구태현"]:
    for k, r in (("b", before[p]), ("a", after[p])):
        tails = [t for t in r["turns"] if t["kind"] in ("tail1","tail2")]
        safe = sum(1 for t in tails if SAFE.search(t["question"] or "") or ((t.get("checks") or {}).get("safe_frame")))
        yn = sum(1 for t in tails if YN.search(t["question"] or ""))
        ts = [t["score"] for t in tails if t["score"] is not None]
        cards = sum(1 for t in tails if t.get("situation"))
        print(p, "전" if k=="b" else "후", "기술", r["tech_score"], "꼬리", len(tails), "안전틀", safe, "예/아니오형", yn, "카드", cards if k=="a" else "-", "꼬리평균", round(sum(ts)/len(ts),1) if ts else None, "시간", round(r["seconds"]))
        t_ = tot[k]; t_[0]+=len(tails); t_[1]+=safe; t_[2]+=yn; t_[3]+=r["tech_score"]
        if k=="a": t_[4]+=cards
print("합계 전", tot["b"], "후", tot["a"])
print("\n==== 카드 붙은 꼬리 / 빠진 이유")
for p, r in after.items():
    for t in r["turns"]:
        if t["kind"] in ("tail1","tail2"):
            ch = t.get("checks") or {}
            print(f"\n[{p} {t['item']} {t['kind']} 점수 {t['score']}] card={ch.get('card')} flags={ch.get('code_flags')}→{ch.get('code_flags_after')}")
            if t.get("situation"): print("  카드:", t["situation"])
            print("  질문:", t["question"])

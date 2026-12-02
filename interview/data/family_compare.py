import glob, json, pathlib, re, sys
sys.stdout.reconfigure(encoding="utf-8")
SAFE = re.compile(r"^'.*'라고 하셨는데, 그렇게 판단한 근거와 확인 방법을 설명해 주세요\.$|^방금 답변에서 판단한 근거와 확인 방법")
rows = []
for d, model in (("data/remeasure_family/4b", "4b"), ("data/remeasure_text", "4b"), ("data/remeasure_family/8b", "8b")):
    for f in sorted(glob.glob(d + "/s2_*.json")):
        r = json.loads(pathlib.Path(f).read_text(encoding="utf-8"))
        fam = (r.get("family") or ["BE", "TKT"])[0]
        tails = [t for t in r["turns"] if t["kind"] in ("tail1", "tail2")]
        safe = sum(1 for t in tails if SAFE.search(t.get("question") or ""))
        lat = {}
        for prov, purpose, n, nf, ms in r["calls"]:
            if prov == "ollama":
                lat[purpose] = (n, round(ms / n / 1000, 1))
        ts = [t["score"] for t in tails if t["score"] is not None]
        rows.append((fam, model, r["person"], r["tech_score"], len(tails), safe, round(sum(ts)/len(ts),1) if ts else None, round(r["seconds"]), lat, r.get("error")))
for x in sorted(rows):
    print(x)
for m in ("4b", "8b"):
    g = [x for x in rows if x[1] == m]
    print(m, "판", len(g), "꼬리", sum(x[4] for x in g), "안전틀", sum(x[5] for x in g), "기술평균", round(sum(x[3] for x in g)/len(g),1), "시간평균", round(sum(x[7] for x in g)/len(g)))

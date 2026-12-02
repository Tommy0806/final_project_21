"""꼬리 질문 보기: 재측정 결과 JSON 에서 꼬리 질문을 직전 질문·답변과 나란히 출력한다.
사용: python tools/tail_view.py data/remeasure_family/4b data/remeasure_family/8b"""
import glob
import json
import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
for d in sys.argv[1:]:
    for f in sorted(glob.glob(str(pathlib.Path(d) / "s2_*.json"))):
        r = json.loads(pathlib.Path(f).read_text(encoding="utf-8"))
        fam = r.get("family") or ["BE", "TKT"]
        print(f"\n######## {pathlib.Path(d).name} · {r['person']} · {fam[0]}/{fam[1]} · 사내 모델 {r.get('internal_model')} · 기술 {r['tech_score']} · 꼬리 {r['tails']} · {r['seconds']}초 · 오류 {r.get('error')}")
        ts = r["turns"]
        for i, t in enumerate(ts):
            if t["kind"] not in ("tail1", "tail2"):
                continue
            prev = ts[i - 1]
            print(f"\n--- {prev['item']}번 {prev['kind']} ({prev['topic']}, 점수 {prev['score']}) → {t['item']}번 {t['kind']} (점수 {t['score']})")
            print("[직전 질문]", (prev.get("question") or "")[:220])
            print("[직전 답]", (prev.get("answer") or "")[:380])
            print("[꼬리 질문]", t.get("question"))
            if t.get("based_on"):
                print("[출발 문장]", t["based_on"][:160])

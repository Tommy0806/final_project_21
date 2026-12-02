"""PDF 추출 정확도: fixtures/pdf 19건을 fixtures/pdf_expected 정답과 칸별로 대조한다(3단계 평가). 사용: python tools/pdf_eval.py [-v]"""
import glob
import json
import os
import sys

sys.path.insert(0, ".")
from app.ingest.pdf_parse import parse_pdf  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
SKIP = {"candidate_code", "as_of", "file_name", "file_sha256", "note", "warnings"}


def flat(prefix, v, out):
    if isinstance(v, dict):
        for k, x in v.items():
            if not prefix and k in SKIP:
                continue
            flat(f"{prefix}.{k}" if prefix else k, x, out)
    elif isinstance(v, list):
        out[f"{prefix}#len"] = len(v)
        for i, x in enumerate(v):
            flat(f"{prefix}[{i}]", x, out)
    else:
        out[prefix] = v


def norm(v):
    return v if not isinstance(v, str) else " ".join(v.split())


def main(verbose: bool):
    tot = ok = 0
    worst = []
    warn_ok = 0
    files = sorted(glob.glob(os.path.join(ROOT, "fixtures", "pdf", "*.pdf")))
    for f in files:
        name = os.path.basename(f)
        exp = json.load(open(os.path.join(ROOT, "fixtures", "pdf_expected", name.replace(".pdf", ".json")), encoding="utf-8"))
        got = parse_pdf(f, name)
        a, b = {}, {}
        flat("", exp, a)
        flat("", got, b)
        miss = [(k, a[k], b.get(k)) for k in a if norm(a[k]) != norm(b.get(k))]
        tot += len(a)
        ok += len(a) - len(miss)
        warn_ok += (len(exp.get("warnings") or []) == len(got["warnings"]))
        worst.append((len(miss), name, miss))
        print(f"{name:32s} {len(a) - len(miss):4d}/{len(a):4d} ({100 * (len(a) - len(miss)) / len(a):5.1f}%)  경고 정답 {len(exp.get('warnings') or [])} / 추출 {len(got['warnings'])}")
        if verbose:
            for k, e, g in miss[:12]:
                print(f"     ✗ {k}\n        정답: {str(e)[:90]!r}\n        추출: {str(g)[:90]!r}")
    print(f"전체 칸 일치 {ok}/{tot} = {100 * ok / tot:.1f}% · 경고 개수 일치 {warn_ok}/{len(files)}")


if __name__ == "__main__":
    main("-v" in sys.argv)

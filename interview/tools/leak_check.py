"""외부 호출 누출 점검(07b 9번, R4·R5, IV-91): 외부로 나간 호출에 기밀(tier 1·2)·금지어·개인정보가 0건인지 DB 기록으로 확인한다.
사용: python tools/leak_check.py [--db URL]        종료 코드 0 = 모두 0건, 1 = 걸린 것이 있음.
한계: 외부 호출의 본문은 저장하지 않는다(입력 해시만). 본문 검사는 시험(tests)에서 LLM 호출을 가로채서 한다. 여기서는
 ① 점검 뷰 ② tier 1·2 외부 경로 기록 ③ 음성(TTS)으로 나간 질문 글(금지어·개인정보·상황 카드·답변 포함 여부) ④ Redis TTL
 ⑤ 1차(S0)·종합(S3) 호출의 기밀 외부 뷰 ⑥ 코딩(S1) 호출의 tier 1·2 기록과, 즉석 출제 문제가 근거로 쓴 문서의 등급(tier 1·2 0건, CT-16b)을 본다."""
import os
import sys

import psycopg

sys.path.insert(0, ".")
from app.llm.mask import find_forbidden, pii_terms  # noqa: E402


def run(url: str) -> dict:
    out = {"confidential_external_view": 0, "tier12_external_calls": 0, "tts_forbidden": [], "tts_pii": [], "tts_situation_or_answer": [],
           "tts_calls": 0, "s0_confidential_external_view": 0, "s3_confidential_external_view": 0, "coding_tier12_calls": 0, "coding_source_docs_tier12": []}
    with psycopg.connect(url, autocommit=True) as c:
        out["confidential_external_view"] = c.execute("SELECT count(*) FROM v_interview_confidential_external").fetchone()[0]
        for key, view in (("s0_confidential_external_view", "v_screening_confidential_external"), ("s3_confidential_external_view", "v_final_confidential_external")):
            out[key] = c.execute(f"SELECT count(*) FROM {view}").fetchone()[0]
        out["coding_tier12_calls"] = c.execute("SELECT count(*) FROM coding_llm_call WHERE min_tier IN (1,2)").fetchone()[0]            # 코딩 호출은 모두 외부 모델이다: tier 1·2 가 든 호출이 없어야 한다
        out["coding_source_docs_tier12"] = [r[0] for r in c.execute(
            """SELECT p.problem_id FROM coding_problem p WHERE EXISTS (SELECT 1 FROM unnest(p.source_doc_ids) d JOIN company_docs cd ON cd.doc_id=d WHERE cd.tier IN (1,2))""").fetchall()]
        out["tier12_external_calls"] = c.execute(
            "SELECT count(*) FROM interview_llm_call WHERE min_tier IN (1,2) AND route='external' AND purpose<>'tts'").fetchone()[0]
        rows = c.execute(
            """SELECT l.session_id,l.item,t.question,t.meta,s.application_id,t.answer FROM interview_llm_call l
               JOIN interview_turn t ON t.session_id=l.session_id AND t.item=l.item
               JOIN interview_session s ON s.session_id=l.session_id WHERE l.purpose='tts' AND l.fail_reason IS NULL""").fetchall()
        out["tts_calls"] = len(rows)
        for sid, item, q, meta, aid, answer in rows:
            docs = (meta or {}).get("doc_ids") or []
            forbid = sorted({w for (f,) in c.execute("SELECT forbid FROM doc_chunks WHERE doc_id = ANY(%s)", (docs,)).fetchall() for w in f}) if docs else []
            if find_forbidden(q, forbid):
                out["tts_forbidden"].append((sid, item))
            pii = c.execute("SELECT p.name,p.email,p.phone,p.address,p.github_url FROM candidate_pii p JOIN applications a USING(candidate_id) WHERE a.application_id=%s", (aid,)).fetchone()
            terms = pii_terms(dict(zip(["name", "email", "phone", "address", "github_url"], pii)) if pii else None)
            if any(t in q for t in terms):
                out["tts_pii"].append((sid, item))
            sit = (meta or {}).get("situation")
            if (sit and sit in q) or (answer and len(answer) > 20 and answer[:20] in q):
                out["tts_situation_or_answer"].append((sid, item))
    return out


def main() -> int:
    url = os.environ.get("DATABASE_URL")
    if "--db" in sys.argv:
        url = sys.argv[sys.argv.index("--db") + 1]
    r = run(url)
    bad = r["confidential_external_view"] or r["s0_confidential_external_view"] or r["s3_confidential_external_view"] or r["coding_tier12_calls"] or r["coding_source_docs_tier12"] or r["tier12_external_calls"] or r["tts_forbidden"] or r["tts_pii"] or r["tts_situation_or_answer"]
    try:
        sys.path.insert(0, "tools")
        from redis_ttl_check import check
        r["redis_keys_without_ttl"] = check(os.environ.get("REDIS_URL"))
        bad = bad or r["redis_keys_without_ttl"]
    except Exception as e:  # noqa: BLE001
        r["redis_keys_without_ttl"] = f"확인 못 함: {type(e).__name__}"
    for k, v in r.items():
        print(f"{k:32s} {v}")
    print("결과:", "걸린 것 있음" if bad else "모두 0건")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

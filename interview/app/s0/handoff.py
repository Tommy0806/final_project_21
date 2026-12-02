"""S0 handoff(S0-50~53): 확정된 합격자만. 화상 1번(이력서 확인 목록)과 2번(인재상 결핍 가치)의 재료를 만든다.
- 입사후포부·성격 장단점으로 가상 문서(HyDE)를 쓰고 TAL-02 행동 지표와 비교해 근거가 가장 부족한 가치(결핍 가치)를 고른다. 이 두 칸은 1차 프롬프트에 넣지 않았던 것이다.
- 실패하면 결핍 가치 없이 저장하고 화상 2번은 인재상 일반 질문으로 간다(S0-52). 응시를 막지 않는다.
- 외부 LLM 에는 가린 글만 보낸다(R5). 개인정보·금지어 재검사를 통과한 글만 나간다."""
from __future__ import annotations

import json

import psycopg

from app.llm import router
from app.prompts import s0 as P
from app.rag import search as rag
from app.s0 import common, units as U


def run(conn: psycopg.Connection, application_id: int) -> dict:
    """합격 확정 직후 한 번. 이미 있으면 다시 만들지 않는다. 불합격자는 부르지 않는다(S0-50)."""
    st = conn.execute("SELECT status FROM applications WHERE application_id=%s", (application_id,)).fetchone()
    if not st or st[0] not in ("screen_passed", "coding_waiting", "coding", "interview", "report_ready"):
        return {"skipped": "not_passed"}
    if conn.execute("SELECT 1 FROM handoff WHERE application_id=%s", (application_id,)).fetchone():
        return {"skipped": "exists"}
    ex, blind = common.load_resume(conn, application_id)
    posting = common.posting_info(conn, application_id)
    flags: list[str] = []
    weak_value = weak_basis = hyde_doc = None
    # 1번 재료: 면접에서 확인할 점(이력서 항목, 가린 글)
    resume_text, _ = common.resume_block(ex, blind)
    check_in: list[str] = []
    try:
        out = router.call(conn, 0, None, "s0_handoff", P.HANDOFF.format(resume=P.data("resume", resume_text)), 3, pii=blind.terms, max_tokens=700,
                          screen_app=application_id, node="handoff_checkin")
        check_in = [str(x) for x in (out.get("check_in_list") or [])][:3]
    except (router.AuthError, router.LeakError):
        raise
    except Exception as e:  # noqa: BLE001
        flags.append(f"checkin_failed:{type(e).__name__}")
    # 2번 재료: 입사후포부·성격 → 가상 문서 → TAL-02 비교 → 결핍 가치
    wish = "\n".join(f"{k}: {blind.mask(v)}" for k, v in (("입사후포부", (ex.get('essays') or {}).get('입사후포부')), ("성격 장단점", (ex.get('essays') or {}).get('성격장단점'))) if v)
    if wish:
        try:
            out = router.call(conn, 0, None, "s0_hyde", P.HYDE.format(wish=wish), 3, pii=blind.terms, max_tokens=600, screen_app=application_id, node="hyde")
            hyde_doc = str(out.get("doc", "")).strip()
            if not hyde_doc or blind.leaked(hyde_doc):
                raise ValueError("hyde_empty_or_leak")
            scores = {}
            for hit in rag.search(conn, application_id, hyde_doc, rag.Filters(doc_ids=["TAL-02"], tiers=[0]), 5):
                scores[hit.chunk_id.split("#")[-1]] = hit.rrf_score                     # 가치 코드(OWN·COL·INT·CUS·GRW)별 가까움
            all_ids = [r[0] for r in conn.execute("SELECT sec FROM doc_chunks WHERE doc_id='TAL-02' ORDER BY ord").fetchall()]
            if all_ids:
                weak_value = min(all_ids, key=lambda v: scores.get(v, 0.0))             # 가장 가깝지 않은 가치 = 근거가 가장 부족한 가치
                weak_basis = ", ".join(f"{v} {scores.get(v, 0.0):.4f}" for v in all_ids)
        except (router.AuthError, router.LeakError):
            raise
        except Exception as e:  # noqa: BLE001  실패해도 저장한다: 결핍 가치 없이(S0-52)
            flags.append(f"hyde_failed:{type(e).__name__}")
            weak_value = weak_basis = None
    else:
        flags.append("no_wish_text")
    conn.execute(
        """INSERT INTO handoff(application_id,check_in_list,weak_value,weak_basis,hyde_doc,is_synthetic,llm_model,prompt_version,flags)
           VALUES(%s,%s,%s,%s,%s,false,%s,%s,%s) ON CONFLICT(application_id) DO NOTHING""",
        (application_id, json.dumps(check_in, ensure_ascii=False), weak_value, weak_basis, hyde_doc, "external", P.HANDOFF_VERSION, flags))
    return {"check_in": len(check_in), "weak_value": weak_value, "flags": flags}

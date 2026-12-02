"""S0 노드 함수 묶음(그래프가 부른다): ingest → split_store → sparse_check → qualify → retrieve → score. 노드마다 짧게 DB 를 연다."""
from __future__ import annotations

import json

import psycopg

from app.llm import router
from app.prompts import s0 as P
from app.s0 import common, qualify, retrieve, score, units as U
from app.settings import settings


def ingest(conn: psycopg.Connection, application_id: int) -> dict:
    """수정 마감 시점 제출본을 읽는다. 철회 건은 건너뛴다(APP-45: 철회 건의 LLM 호출 0건)."""
    r = conn.execute("SELECT status, withdrawn_at, purged_at FROM applications WHERE application_id=%s", (application_id,)).fetchone()
    if r is None or r[1] is not None or r[0] != "submitted" or r[2] is not None:
        return {"skip": True, "why": "withdrawn_or_not_submitted"}
    conn.execute("SELECT 1 FROM resumes WHERE application_id=%s", (application_id,))
    return {"skip": False}


def sparse_check(conn: psycopg.Connection, application_id: int) -> dict:
    """가린 지원서가 지나치게 비었는지만 판단한다. 결과는 담당자 알림에만 쓴다. 평가 경로와 입력을 바꾸지 않는다(S0-05, R6)."""
    ex, blind = common.load_resume(conn, application_id)
    text, _ = common.resume_block(ex, blind)
    sparse, reason = None, None
    try:
        if blind.leaked(text):
            raise ValueError("pii_in_text")
        out = router.call(conn, 0, None, "s0_sparse", P.SPARSE.format(resume=text), 3, pii=blind.terms, max_tokens=300, screen_app=application_id, node="sparse_check")
        sparse, reason = bool(out.get("sparse")), str(out.get("reason", ""))[:200]
    except (router.AuthError, router.LeakError):
        raise
    except Exception:  # noqa: BLE001  판단하지 못해도 평가는 그대로 간다
        sparse = None
    conn.execute("""INSERT INTO screening_filters(application_id,rule,passed,detail,sparse,sparse_reason) VALUES(%s,'sparse_check',%s,'{}',%s,%s)
                    ON CONFLICT(application_id,rule) DO UPDATE SET sparse=EXCLUDED.sparse, sparse_reason=EXCLUDED.sparse_reason, checked_at=now()""",
                 (application_id, None if sparse is None else not sparse, sparse, reason))
    if sparse:
        conn.execute("INSERT INTO admin_notifications(kind,application_id,body) VALUES('resume_sparse',%s,%s)", (application_id, "지원서가 많이 비어 있습니다(평가는 그대로 진행됩니다)"))
    return {"sparse": sparse}


def evaluate(conn: psycopg.Connection, application_id: int) -> int:
    """qualify → retrieve → score → 저장. 평가 입력에는 기재 부족·개정 번호·제출 시각이 들어가지 않는다."""
    ex, blind = common.load_resume(conn, application_id)
    posting = common.posting_info(conn, application_id)
    q = qualify.run(conn, application_id, ex, posting)
    level = q["eval_level"]
    include_pref = len(posting["levels"]) == 1 and level == "시니어"            # S0-09: 시니어(레벨 하나인 공고)만 우대 요건을 본다
    reqs = common.requirements(conn, posting["hrq_doc"], level, include_pref)
    ret = retrieve.run(conn, application_id, posting, level, reqs)
    resume_text, _ = common.resume_block(ex, blind)
    vals, allowed = score.build_blocks(conn, posting, level, reqs, ret, resume_text, {u["unit_id"]: u for u in ret["units"]})
    result = score.evaluate(conn, application_id, vals, allowed, resume_text, blind)
    fallbacks = list(ret["notes"])
    fallbacks += [f"summary:{u['field']}:original_fallback" for u in ret["units"] if u["status"] == "original_fallback"]
    return score.save(conn, application_id, posting, {r["id"]: r for r in reqs}, result, fallbacks)

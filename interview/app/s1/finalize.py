"""S1.finalize 의 LLM 부분: 3번 리뷰, 약점 요약 합본, 화상 시작 난이도 조정(CT-11·33·37, 계정주 11-17).
- 난이도는 3번 환산 점수 구간(40/80)으로 코드가 정한다. LLM 은 점수를 ±coding.band_adjust_max 점까지만 조정한다(코드가 상한을 자른다, R7).
- 리뷰·품질 평가·난이도 조정은 환산 점수와 등급에 들어가지 않는다(CT-11). 호출이 실패하면 점수 구간만으로 정하고 이유를 남긴다. 401·403 은 멈춘다.
- 코드 설명은 점수·등급·상향 신호·검색 질의에 쓰지 않고 이 난이도 판정에만 참고한다(CT-36)."""
from __future__ import annotations

import psycopg
from psycopg.types.json import Jsonb

from app.llm import router
from app.prompts import s1 as P
from app.s1 import grade as G
from app.s1 import review as RV
from app.s1 import sanitize as Z
from app.settings import settings


def cfg() -> dict:
    return settings()["coding"]


def review_missing(conn: psycopg.Connection, aid: int, sid: int, budget: RV.LlmBudget, flags: list[str]) -> None:
    """리뷰가 아직 없는 문항을 리뷰한다(보통 3번. 시간이 끝나 3번 준비를 못 한 경우에는 1·2번도)."""
    for att, slot in conn.execute("SELECT attempt_id, slot FROM coding_attempt WHERE session_id=%s ORDER BY slot", (sid,)).fetchall():
        if conn.execute("SELECT 1 FROM coding_review WHERE attempt_id=%s AND q3_status IN ('reviewed','no_submission')", (att,)).fetchone():
            continue
        try:
            RV.review_attempt(conn, aid, att, budget)
        except router.AuthError:
            raise
        except Exception as e:  # noqa: BLE001
            flags.append(f"review_failed:{slot}:{type(e).__name__}")


def merged_summary(conn: psycopg.Connection, sid: int) -> dict:
    """weakness_summary(1·2·3번 합본). 화상은 weak_tags 를 읽는다(CT-33)."""
    tags: list[str] = []
    algos: list[str] = []
    per: list[dict] = []
    for slot, summ, qe in conn.execute("""SELECT a.slot, r.summary, r.quality_eval FROM coding_attempt a JOIN coding_review r USING(attempt_id)
                                          WHERE a.session_id=%s AND r.q3_status IN ('reviewed','no_submission') ORDER BY a.slot, r.review_id DESC""", (sid,)).fetchall():
        if per and per[-1]["slot"] == slot:
            continue
        s = summ or {}
        tags += [t for t in s.get("weak_tags", []) if t not in tags]
        algos += [t for t in s.get("algorithms", []) if t not in algos]
        per.append({"slot": slot, "partial": s.get("partial"), "failed_groups": s.get("failed_groups", []), "quality": (qe or {}).get("level")})
    return {"weak_tags": tags, "algorithms": algos, "per_slot": per}


def band_result(conn: psycopg.Connection, aid: int, sid: int, grade: str, q3s: float | None, budget: RV.LlmBudget, flags: list[str]) -> dict:
    """난이도 판정. 돌려주는 값: {band, source, base_score, delta_asked, delta_applied, final_score, reason, clamped}."""
    base = q3s if q3s is not None else G.scaled(grade, 0.0)          # 3번을 풀지 못했으면 부분 점수 0 으로 환산한다
    if q3s is None:
        flags.append("band_from_start_score")
    delta, reason = None, None
    results, reviews, notes = [], [], []
    for att, slot in conn.execute("SELECT attempt_id, slot FROM coding_attempt WHERE session_id=%s ORDER BY slot", (sid,)).fetchall():
        f = RV.attempt_facts(conn, att)
        if f.get("submitted"):
            results.append(f"{slot}번: {f['partial']}점 · " + ", ".join(f"그룹{g['group']} {g['passed']}/{g['total']}" for g in f["groups"]))
            if f.get("note"):
                notes.append(f"{slot}번 설명: {Z.escape_tags(f['note'])[:cfg()['note_max_chars']]}")
        r = conn.execute("SELECT quality_eval, summary FROM coding_review WHERE attempt_id=%s AND q3_status='reviewed' ORDER BY review_id DESC LIMIT 1", (att,)).fetchone()
        if r:
            reviews.append(f"{slot}번: 품질 {((r[0] or {}).get('level'))} · {((r[0] or {}).get('reason'))}")
    try:
        budget.take("band")
        prompt = P.BAND.format(score=base, cap=cfg()["band_adjust_max"], results="\n".join(results) or "(제출 없음)", reviews="\n".join(reviews) or "(리뷰 없음)",
                               explain="\n".join(notes) or "(작성 안 함)")
        raw = router.call(conn, 0, None, "s1_band", prompt, 3, pii=RV.pii_of(conn, aid), max_tokens=300, meta={}, coding_app=aid, node="band")
        a = raw.get("adjust")
        delta = float(a) if isinstance(a, (int, float)) and not isinstance(a, bool) else None
        reason = str(raw.get("reason") or "")[:200]
        if delta is None:
            flags.append("band_llm_bad_format")
    except router.AuthError:
        raise
    except Exception as e:  # noqa: BLE001
        flags.append(f"band_llm_failed:{type(e).__name__}")
    out = G.band_adjusted(base, delta)
    out.update(source="score_band+llm" if delta is not None else "score_band", reason=reason)
    return out


def write_result(conn: psycopg.Connection, sid: int, state: dict, q3p: float | None, q3s: float | None, flags: list[str], band: dict, summary: dict, trace: dict, llm_calls: int) -> None:
    d = state["decision"]
    tr = {**(state.get("trace") or {}), "finalize": trace, "band": {k: band[k] for k in ("base_score", "delta_asked", "delta_applied", "final_score", "band", "clamped", "reason", "source")}}
    pt = state.get("trace") or {}
    conn.execute("""INSERT INTO coding_result(session_id,q1_partial,q2_partial,q3_base_grade,q3_grade,upgrade_reason,q3_partial,q3_scaled,score_table_version,fallback_flags,interview_band,band_source,
                                             weakness_summary,related_doc_ids,s1_llm_calls,hyde_variant,critic_ran,no_doc_evidence,s1_trace)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (session_id) DO NOTHING""",
                 (sid, state["q1"], state["q2"], d["base"], d["grade"], Jsonb(d["reason"]) if d["reason"] else None, q3p, q3s, cfg()["score_table"]["version"], flags, band["band"], band["source"],
                  Jsonb(summary), pt.get("related_doc_ids", []), llm_calls, pt.get("hyde_variant"), pt.get("critic_ran"), bool(pt.get("no_doc_evidence", False)), Jsonb(tr)))

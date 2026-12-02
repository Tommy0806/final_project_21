"""ADM-034 평가 결과 ① 코딩 테스트의 데이터(UI-260~268, CT-35, CT-11b, N89). 코드가 가진 기록으로 만들고 AI 가 새로 쓰지 않는다.
관리자만 본다: 등급, 케이스 판정(맞음·틀림·시간 초과·실행하지 않음), 정답 코드, 리뷰, 출제 이유. 지원자에게는 통과 수만 간다(CT-34)."""
from __future__ import annotations

from datetime import timedelta

import psycopg

from app.d import vocab as V
from app.s1 import session as S
from app.settings import settings

WARNING = "시험 판: 코딩 채점은 격리 컨테이너 없이 서버에서 지원자 코드를 그대로 실행합니다. 믿을 수 있는 사람만 응시하게 하세요."
STEP_NAMES = {"review": "S1.review_12 (1·2번 리뷰)", "hyde": "S1.hyde (가상 설명서)", "critic": "S1.critic (리뷰 보완)", "generate": "S1.generate (출제)", "editor": "S1.editor (수정)",
              "agent": "에이전트 호출", "band": "S1.finalize (화상 난이도 조정)"}


def cfg() -> dict:
    return settings()["coding"]


def grade_label(g: str | None) -> str | None:
    return cfg()["grade_labels"].get(g) if g else None


def _why(trace: dict | None, flags: list[str], llm_calls: int | None) -> dict | None:
    """"3번 · 이 문제가 나온 이유"(UI-266, CT-14b): 등급 · 유형 · 회사 맥락 · 출제 경로."""
    if not trace:
        return None
    tc = trace.get("type_choice") or {}
    steps = trace.get("steps") or []
    return {"grade_calc": trace.get("grade"), "path": trace.get("path"), "weak_types": tc.get("weak_types"), "used_types": tc.get("used_types"), "chosen_type": tc.get("type"), "reason": tc.get("reason"),
            "docs_used_for_type": tc.get("docs_used_for_type"), "docs_in_prompt": trace.get("docs_in_prompt"), "related_doc_ids": trace.get("related_doc_ids"),
            "retrieval": trace.get("retrieval"), "critic_ran": trace.get("critic_ran"), "critic_reason": trace.get("critic_reason"), "rewrites": trace.get("rewrites"),
            "fallback": [f for f in flags if f.startswith("fallback") or "timeout" in f or "failed" in f or "gap" in f], "llm_calls": llm_calls, "llm_by_node": trace.get("llm_by_node"),
            "rejected": [x for x in steps if x.get("step") == "rejected"], "band": trace.get("band"), "elapsed_s": trace.get("elapsed_s"), "steps": steps}


def detail(conn: psycopg.Connection, aid: int) -> dict:
    sess = conn.execute("SELECT session_id, status, started_at, ended_at, deadline_at, minutes FROM coding_session WHERE application_id=%s AND deadline_at IS NOT NULL ORDER BY session_id DESC LIMIT 1", (aid,)).fetchone()
    if not sess:
        return {"recorded": False, "warning": WARNING}
    sid, status, started, ended, deadline, minutes = sess
    res = conn.execute("""SELECT q3_scaled, q3_grade, q3_base_grade, upgrade_reason, q1_partial, q2_partial, q3_partial, fallback_flags, interview_band, band_source, s1_trace, s1_llm_calls, weakness_summary
                          FROM coding_result WHERE session_id=%s""", (sid,)).fetchone()
    finished = res is not None
    slots, table = [], []
    for attempt_id, slot, pid, ver, lang, reason in conn.execute("SELECT attempt_id, slot, problem_id, version, language, assigned_reason FROM coding_attempt WHERE session_id=%s ORDER BY slot", (sid,)).fetchall():
        prob = conn.execute("SELECT title, statement, answer_python, answer_java, grade, type, origin FROM coding_problem WHERE problem_id=%s AND version=%s", (pid, ver)).fetchone()
        title, statement, ans_py, ans_jv, pgrade, ptype, origin = prob
        subs = conn.execute("""SELECT s.submission_id, s.submitted_at, s.language, s.code, s.note, s.note_suspect, s.group_scores, s.partial_score, s.case_verdicts, s.auto, j.status, j.cases_skipped, j.elapsed_ms
                               FROM coding_submission s LEFT JOIN coding_grading_jobs j USING(submission_id) WHERE s.attempt_id=%s ORDER BY s.submission_id""", (attempt_id,)).fetchall()
        items = []
        for x in subs:
            vs = sorted(x[8] or [], key=lambda v: v["case_no"])
            items.append({"id": x[0], "at": x[1].isoformat(), "language": x[2], "code": x[3], "note": x[4], "note_suspect": x[5], "groups": S._with_skipped(x[6], x[8]), "score": float(x[7]) if x[7] is not None else None,
                          "auto": x[9], "status": x[10], "elapsed_ms": x[12], "verdicts": [v["verdict"] for v in vs],
                          "counts": {k: sum(1 for v in vs if v["verdict"] == k) for k in ("pass", "wrong", "timeout", "skipped", "error", "compile_error")}})
        last = next((i for i in reversed(items) if i["status"] == "done"), None)
        revs = [{"kind": x[0], "rubric": x[1], "summary": x[2], "quality": x[3], "explain_opinion": x[4]} for x in conn.execute(
            "SELECT q3_status, rubric_opinions, summary, quality_eval, explain_opinion FROM coding_review WHERE attempt_id=%s ORDER BY review_id", (attempt_id,)).fetchall()]
        reviewed = next((r for r in reversed(revs) if r["kind"] in ("reviewed", "no_submission")), None)
        qstate = "ready" if reviewed else ("missing" if (finished or status != "active") and slot == 3 else "pending")             # CT-11b: 만드는 중 / 만들어지지 않음
        marks = []
        if reason.startswith("fallback"):
            marks.append("회사 맥락 없는 대체 문제")
        if any(i["note_suspect"] for i in items):
            marks.append("코드 설명 경고")
        if any(i["auto"] for i in items):
            marks.append("자동 제출")
        gs = (last or {}).get("groups") or []
        row = {"slot": slot, "problem_id": pid, "title": title, "grade": pgrade, "grade_label": grade_label(pgrade), "type": ptype, "type_name": V.ALGO_NAME_OF.get(ptype, ptype), "origin": origin, "language": lang,
               "submissions": len(items), "passed": sum(g["passed"] for g in gs), "total": sum(g["total"] for g in gs) or 100, "groups": gs, "quality_state": qstate,
               "quality": ((reviewed or {}).get("quality") or {}).get("level"), "marks": marks}
        table.append(row)
        last_note = next((i for i in reversed(items) if i["note"]), None)
        slots.append({**row, "statement": statement, "answers": {"python": ans_py, "java": ans_jv}, "assigned_reason": reason, "submissions_detail": items, "last": last,
                      "note": last_note["note"] if last_note else None, "note_suspect": bool(last_note and last_note["note_suspect"]), "reviews": revs,
                      "quality_reason": ((reviewed or {}).get("quality") or {}).get("reason"), "rubric": (reviewed or {}).get("rubric") or [], "explain_opinion": (reviewed or {}).get("explain_opinion"),
                      "review_summary": (reviewed or {}).get("summary")})
    end = ended or deadline
    wait = (deadline - (started + timedelta(minutes=minutes))).total_seconds() if deadline else 0
    solve_min = max(0, round(((end - started).total_seconds() - max(wait, 0)) / 60)) if started and end else None
    calls = [{"node": r[0], "step": STEP_NAMES.get(r[0], r[0]), "provider": r[1], "model": r[2], "ms": r[3], "fail": r[4]} for r in conn.execute(
        "SELECT node, provider, model, latency_ms, fail_reason FROM coding_llm_call WHERE application_id=%s ORDER BY call_id", (aid,)).fetchall()]
    out = {"recorded": True, "finished": finished, "session_status": status, "warning": WARNING, "table": table, "slots": slots, "solve_minutes": solve_min, "llm_calls_table": calls}
    if res:
        trace = res[10] or {}
        gate = conn.execute("SELECT min_q3 FROM gate_coding_by_grade WHERE grade=%s", (res[1],)).fetchone()
        q1, q2 = (float(res[4]) if res[4] is not None else None), (float(res[5]) if res[5] is not None else None)
        out.update(q3_scaled=float(res[0]) if res[0] is not None else None, q3_grade=res[1], q3_grade_label=grade_label(res[1]), q3_base_grade=res[2], upgrade_reason=res[3], q1=q1, q2=q2,
                   avg=round((q1 + q2) / 2, 2) if q1 is not None and q2 is not None else None, q3_partial=float(res[6]) if res[6] is not None else None, fallback_flags=res[7], band=res[8], band_source=res[9],
                   gate=float(gate[0]) if gate else None, why=_why(trace, res[7], res[11]), weakness_summary=res[12],
                   prep={"elapsed_s": trace.get("elapsed_s"), "cap_s": cfg()["slot3_wait_seconds"], "llm_calls": res[11], "llm_cap": cfg()["s1_llm_cap"], "path": trace.get("path"), "summaries": trace.get("summaries"),
                         "hyde_text": trace.get("hyde_text"), "queries": (trace.get("retrieval") or {}).get("queries"), "top10": (trace.get("retrieval") or {}).get("top10"), "agent": trace.get("agent")})
    return out

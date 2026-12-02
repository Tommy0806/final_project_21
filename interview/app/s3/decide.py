"""최종 결정(ADM-042, S3-70~S3-79): 사람이 정하고(R1), 코드가 쌓는다(R10). 발표일에 마지막 결정으로 확정한다.
- 열리는 조건: 전형 마감 지남 + 응시 중 없음 + 순위 확정 패스 끝(S3-70). 조건 전 결정은 거절한다.
- 결정은 합격·불합격·보류. 바꿀 때마다 새 행이 쌓이고 결정 당시의 순위·예비 여부·사유가 함께 남는다(S3-73).
- 보고서가 최신이 아니면 거절한다(S3-75). 발표일 뒤에는 거절한다(DECISION_WINDOW_CLOSED).
- 발표일에 system:final_expired 가 마지막 결정으로 확정한다. 합격 → 최종 합격, 그 밖(불합격·보류·미결정) → 최종 불합격. 합격 취소는 없다(S3-74).
- 모집 인원을 넘는 합격도 저장한다. 경고만 보인다(S3-77a)."""
from __future__ import annotations

import json

import psycopg

from app.s3 import judge

DECISIONS = ("pass", "fail", "hold")
GRAPH_VERSION = "s3-1"
ERRORS = {"POSTING_EVAL_INCOMPLETE": "아직 공고 평가가 끝나지 않았습니다", "POSTING_RANK_NOT_FINAL": "순위 확정이 아직 끝나지 않았습니다",
          "DECISION_STALE_REPORT": "보고서가 바뀌었습니다. 새로고침한 뒤 다시 결정해 주세요", "DECISION_WINDOW_CLOSED": "결정 기간이 끝났습니다"}


class DecisionError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(ERRORS.get(code, code))
        self.code = code


def decide(conn: psycopg.Connection, application_id: int, decision: str, decided_by: int, reason: str | None, report_id: int, *,
           phase: str = "S3", graph_version: str = GRAPH_VERSION) -> int:
    """담당자 결정 하나를 쌓는다. phase·graph_version 이 다르면 무시하고 기록만 한다(S3-75)."""
    if phase != "S3" or graph_version != GRAPH_VERSION:
        conn.execute("INSERT INTO admin_notifications(kind,application_id,body) VALUES('job_failed',%s,%s)", (application_id, f"결정 요청 무시: phase={phase} graph_version={graph_version}"))
        raise DecisionError("PHASE_OR_VERSION_MISMATCH")
    if decision not in DECISIONS:
        raise ValueError("decision")
    app = conn.execute("SELECT status FROM applications WHERE application_id=%s", (application_id,)).fetchone()
    if app is None or app[0] != "report_ready":
        raise DecisionError("POSTING_EVAL_INCOMPLETE")                                  # 보고서가 있는 평가 완료 건만 결정 대상이다
    rk = conn.execute("""SELECT position, preliminary, preliminary_reason FROM v_final_ranking WHERE application_id=%s""", (application_id,)).fetchone()
    sess = conn.execute("SELECT interview_session_id FROM final_report WHERE report_id=%s", (report_id,)).fetchone()
    cs = conn.execute("SELECT s.session_id FROM coding_session s WHERE s.application_id=%s ORDER BY s.session_id DESC LIMIT 1", (application_id,)).fetchone()
    try:
        return conn.execute(
            """INSERT INTO final_decisions(application_id,decision,decided_by,interview_session_id,coding_session_id,reason,report_id,
                 rank_at_decision,preliminary_at_decision,preliminary_reason_at_decision) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING decision_id""",
            (application_id, decision, decided_by, sess[0] if sess else None, cs[0] if cs else None, reason, report_id,
             rk[0] if rk else None, rk[1] if rk else None, json.dumps({"reason": rk[2] if rk else None}, ensure_ascii=False))).fetchone()[0]
    except psycopg.errors.RaiseException as e:
        code = str(e).split("\n")[0].strip()
        for k in ERRORS:
            if k in code:
                raise DecisionError(k) from e
        raise


def posting_status(conn: psycopg.Connection, posting: str) -> dict:
    s = conn.execute("""SELECT closed, active_examinees, target_count, evaluated_count, rank_final, close_at, announce_at, now() >= announce_at
                        FROM v_posting_eval_status WHERE posting_code=%s""", (posting,)).fetchone()
    return {"closed": s[0], "active_examinees": s[1], "target": s[2], "evaluated": s[3], "rank_final": s[4], "close_at": s[5], "announce_at": s[6],
            "open": bool(s[0] and s[1] == 0 and s[4]), "read_only": bool(s[7])}


def latest_decisions(conn: psycopg.Connection, posting: str) -> dict[int, dict]:
    rows = conn.execute(
        """SELECT DISTINCT ON (d.application_id) d.application_id, d.decision, d.reason, d.decided_at, d.actor FROM final_decisions d
           JOIN applications a USING(application_id) WHERE a.posting_code=%s AND d.actor IS NULL ORDER BY d.application_id, d.decided_at DESC, d.decision_id DESC""", (posting,)).fetchall()
    return {r[0]: {"decision": r[1], "reason": r[2], "at": r[3]} for r in rows}


def board(conn: psycopg.Connection, posting: str) -> dict:
    """ADM-042 화면: 한 공고의 결정판. 화면은 뷰만 읽는다(S3-03)."""
    st = posting_status(conn, posting)
    head = conn.execute("SELECT headcount, title FROM job_postings WHERE posting_code=%s", (posting,)).fetchone()
    last = latest_decisions(conn, posting)
    rows = conn.execute(
        """SELECT k.application_id, k.position, k.preliminary, k.preliminary_reason, k.q3_scaled, k.q3_grade, k.tech_score, k.gate_pass, k.conclusion, k.report_id,
                  k.rank_source, k.status, f.conclusion_reason, (SELECT p.name FROM candidate_pii p JOIN applications a USING(candidate_id) WHERE a.application_id=k.application_id)
           FROM v_final_ranking k JOIN final_report f USING(report_id) WHERE k.posting_code=%s ORDER BY k.position""", (posting,)).fetchall()
    items = []
    for (aid, pos, prelim, preason, q3, grade, tech, gate, concl, rid, src, status, creason, name) in rows:
        items.append({"application_id": aid, "position": pos, "preliminary": bool(prelim), "preliminary_reason": preason, "q3_scaled": float(q3) if q3 is not None else None,
                      "q3_grade": grade, "tech_score": float(tech) if tech is not None else None, "gate_pass": bool(gate), "conclusion": concl, "report_id": rid,
                      "rank_source": src, "name": name or "(삭제됨)", "decision": (last.get(aid) or {}).get("decision"), "decision_reason": (last.get(aid) or {}).get("reason"),
                      "ai_note": ("AI 의견 없음" if concl is None else None), "conclusion_reason": creason, "final_status": status})
    decided = [i for i in items if i["decision"]]
    counts = {"pass": sum(1 for i in items if i["decision"] == "pass"), "hold": sum(1 for i in items if i["decision"] == "hold"),
              "undecided": sum(1 for i in items if not i["decision"])}
    q = head[0] if head else None
    warn = f"합격으로 고른 인원({counts['pass']}명)이 모집 인원({q}명)보다 많습니다. 저장은 됩니다." if q and counts["pass"] > q else None
    return {"posting": posting, "title": head[1] if head else None, "status": st, "headcount": q, "counts": counts, "warning": warn, "items": items,
            "decided_n": len(decided)}


# ------------------------------------------------------------------ 발표일 확정(system:final_expired)
def finalize_announced(conn: psycopg.Connection, graphs) -> int:
    """발표일 신호: 발표일이 지난 건마다 S3 그래프를 expire 재개 값으로 재개한다(graphs: S3Graphs, 반드시 넘긴다).
    확정(합격 → 최종 합격, 그 밖 → 최종 불합격)은 그래프의 save_final_decision 노드가 한다(R2). 여러 번 돌려도 같다."""
    n = 0
    for (aid,) in conn.execute("SELECT application_id FROM v_final_due").fetchall():
        n += 1 if graphs.expire(aid) else 0
    return n


def finalize_one(conn: psycopg.Connection, application_id: int) -> int:
    """한 건을 발표일 확정한다. S3 그래프의 save_final_decision 노드만 부른다(expire 신호, R2). 발표일 전이거나 이미 확정이면 0."""
    row = conn.execute("SELECT posting_code, last_decision FROM v_final_due WHERE application_id=%s", (application_id,)).fetchone()
    if not row:
        return 0
    last = row[1]
    final = "final_pass" if last == "pass" else "final_fail"
    with conn.transaction():
        conn.execute("INSERT INTO final_decisions(application_id,decision,actor,reason) VALUES(%s,%s,'system:final_expired',%s)",
                     (application_id, "pass" if last == "pass" else "fail", "발표일 확정" + ("" if last else " (미결정 → 불합격)") + (" (보류 → 불합격)" if last == "hold" else "")))
        conn.execute("UPDATE applications SET status=%s, end_status=%s WHERE application_id=%s AND status='report_ready'", (final, final, application_id))
    return 1


# ------------------------------------------------------------------ 순위 확정 신호(전형 마감 뒤)
def rank_finalize_due(conn: psycopg.Connection, meta: dict | None, graphs) -> list[str]:
    """전형 마감 + 응시 중 없음 + 대기 요청 없음 + 확정 판 없음인 공고에 확정 패스를 돌린다(공고 순위 그래프 thread rank:{posting}).
    대기 요청 처리와 확정은 그 그래프의 finalize 노드가 한다. graphs(S3Graphs)는 반드시 넘긴다."""
    done = []
    for (code,) in conn.execute("SELECT posting_code FROM v_posting_eval_status WHERE closed AND active_examinees=0 AND NOT rank_final AND target_count>0").fetchall():
        graphs.rank(code, "final")
        done.append(code)
    return done


def retry_missing_reports(conn: psycopg.Connection, graphs) -> int:
    """면접이 끝났는데 보고서가 없는 지원 건(S3 가 실패했던 건)을 다시 만든다."""
    n = 0
    for (aid,) in conn.execute(
            """SELECT a.application_id FROM applications a WHERE a.status='interview' AND a.purged_at IS NULL
               AND EXISTS(SELECT 1 FROM interview_session s WHERE s.application_id=a.application_id AND s.status='finished')
               AND NOT EXISTS(SELECT 1 FROM final_report r WHERE r.application_id=a.application_id)""").fetchall():
        try:
            judge.make_report(conn, aid, graphs)
            n += 1
        except Exception:  # noqa: BLE001  다음 주기에 다시 시도한다
            continue
    return n

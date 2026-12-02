"""시험 모드 '다음 날짜로 넘기기'(OP-09·OP-09a, UI-236, DB-52·DB-57, N84).
- test_mode 가 켜져 있을 때만 연다(꺼져 있으면 API 는 404, DB 는 TEST_MODE_OFF 로 기록을 거부한다).
- 한 번에 한 단계: 그 공고의 다음 날짜가 '지금'이 되도록 날짜 7개를 같은 시간만큼 앞당긴다(간격 유지). 이미 정해진 보관 기한(그 공고 지원 건의 retain_until)도 같은 만큼 당겨 시계가 함께 간 것과 같게 한다.
- 날짜를 옮기는 트랜잭션 안에서 app.test_advance=on 을 켜고 test_clock_advances 에 기록한다(행위자 test:advance). 날짜 변경과 기록은 함께 남거나 함께 없다.
- 이 모듈은 상태를 바꾸지 않는다(R2). 날짜를 옮긴 뒤 평소 예약 작업과 같은 signals.daily 를 한 번 부르고, 그 결과 요약만 기록에 채운다.
- 앞 단계 작업이 아직 끝나지 않았으면(1차 평가 대기·채점 대기·보고서 대기) 넘기지 않는다."""
from __future__ import annotations

import json
from typing import Callable

import psycopg
from psycopg.types.json import Jsonb

from app.settings import settings

ACTOR = "test:advance"
DATES = ("apply_until", "edit_until", "screen_start_at", "screen_due_at", "exam_from", "close_at", "announce_at")
STEPS = [("edit_until", "수정 마감"), ("screen_start_at", "1차 평가 시작"), ("screen_due_at", "1차 확정"), ("close_at", "전형 마감"),
         ("announce_at", "발표 확정"), ("final_notice", "최종 안내"), ("retention", "보관 기한 삭제")]
LABEL = dict(STEPS)


class AdvanceRefused(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def enabled() -> bool:
    return bool(settings()["test_mode"])


def _targets(conn: psycopg.Connection, code: str) -> tuple[str, list[tuple[str, object]], object]:
    s = settings()["schedule"]
    row = conn.execute(f"""SELECT status, {', '.join(DATES)}, announce_at + make_interval(days => %s), now() FROM job_postings WHERE posting_code=%s""",
                       (s["final_notice"] - s["announce"], code)).fetchone()
    if not row:
        raise LookupError("공고를 찾을 수 없습니다")
    d = dict(zip(DATES, row[1:8]))
    ret = conn.execute("SELECT min(retain_until) FROM applications WHERE posting_code=%s AND purged_at IS NULL AND retain_until > now()", (code,)).fetchone()[0]
    at = {"edit_until": d["edit_until"], "screen_start_at": d["screen_start_at"], "screen_due_at": d["screen_due_at"], "close_at": d["close_at"],
          "announce_at": d["announce_at"], "final_notice": row[8], "retention": ret}
    return row[0], [(k, at[k]) for k, _ in STEPS], row[9]


def next_step(conn: psycopg.Connection, code: str) -> dict | None:
    """다음에 올 날짜 단계(아직 오지 않은 것 중 가장 이른 것). 게시하지 않은 공고·남은 날짜가 없는 공고는 None."""
    status, targets, now = _targets(conn, code)
    if status != "open":
        return None
    order = {k: i for i, (k, _) in enumerate(STEPS)}
    future = sorted(((t, order[k], k) for k, t in targets if t is not None and t > now))
    if not future:
        return None
    t, _, k = future[0]
    return {"step": k, "label": LABEL[k], "at": t}


def busy(conn: psycopg.Connection, code: str) -> tuple[str, str] | None:
    """앞 단계 작업이 아직 끝나지 않았는가(OP-09a). 끝나지 않았으면 (코드, 화면 문구)."""
    if conn.execute("SELECT 1 FROM v_screen_start_due WHERE posting_code=%s LIMIT 1", (code,)).fetchone():
        return "S0_RUNNING", "1차 평가가 끝난 뒤에 넘길 수 있습니다"
    if conn.execute("""SELECT 1 FROM coding_grading_jobs j JOIN coding_submission s USING(submission_id) JOIN coding_attempt a USING(attempt_id)
                       JOIN coding_session cs USING(session_id) JOIN applications ap ON ap.application_id=cs.application_id
                       WHERE ap.posting_code=%s AND j.status IN ('queued','running') LIMIT 1""", (code,)).fetchone():
        return "GRADING_RUNNING", "코딩 채점이 끝난 뒤에 넘길 수 있습니다"
    if conn.execute("""SELECT 1 FROM applications a WHERE a.posting_code=%s AND a.status='interview' AND a.purged_at IS NULL
                       AND EXISTS(SELECT 1 FROM interview_session s WHERE s.application_id=a.application_id AND s.status='finished')
                       AND NOT EXISTS(SELECT 1 FROM final_report r WHERE r.application_id=a.application_id) LIMIT 1""", (code,)).fetchone():
        return "REPORT_RUNNING", "종합 보고서가 만들어진 뒤에 넘길 수 있습니다"
    return None


def _dates(conn: psycopg.Connection, code: str) -> dict:
    row = conn.execute(f"SELECT {', '.join(DATES)} FROM job_postings WHERE posting_code=%s", (code,)).fetchone()
    return {k: (v.isoformat() if v is not None else None) for k, v in zip(DATES, row)}


def _summary(result) -> dict:
    return json.loads(json.dumps(result, default=str, ensure_ascii=False))


def advance(conn: psycopg.Connection, code: str, admin_id: int, run_daily: Callable[[psycopg.Connection], dict]) -> dict:
    """한 단계 넘긴다. conn 은 autocommit 접속이어야 한다(날짜 이동은 자체 트랜잭션, 날짜 작업은 그 뒤에 돈다)."""
    if not enabled():
        raise AdvanceRefused("TEST_MODE_OFF", "시험 모드에서만 날짜를 넘길 수 있습니다")
    if not conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (f"test_clock:{code}",)).fetchone()[0]:
        raise AdvanceRefused("ADVANCE_RUNNING", "이 공고의 날짜 넘기기가 이미 진행 중입니다")
    try:
        nxt = next_step(conn, code)
        if nxt is None:
            raise AdvanceRefused("NOTHING_TO_ADVANCE", "넘길 날짜가 없습니다")
        why = busy(conn, code)
        if why:
            raise AdvanceRefused(*why)
        with conn.transaction():
            conn.execute("SELECT set_config('app.test_advance','on',true)")              # 날짜 변경 예외(DB-52)와 기록(TEST_MODE_OFF)은 이 트랜잭션 안에서만 열린다
            before = _dates(conn, code)
            delta = conn.execute("SELECT %s::timestamptz - now()", (nxt["at"],)).fetchone()[0]
            conn.execute(f"UPDATE job_postings SET {', '.join(f'{c} = {c} - %(d)s::interval' for c in DATES)} WHERE posting_code=%(p)s", {"d": delta, "p": code})
            moved = conn.execute("""UPDATE applications SET retain_until = retain_until - %s::interval
                                    WHERE posting_code=%s AND purged_at IS NULL AND retain_until IS NOT NULL""", (delta, code)).rowcount
            after = _dates(conn, code)
            adv = conn.execute("""INSERT INTO test_clock_advances(posting_code,step,shifted_by,dates_before,dates_after,actor,admin_account_id)
                                  VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING advance_id""",
                               (code, nxt["step"], delta, Jsonb(before), Jsonb({**after, "retain_until_moved": moved}), ACTOR, admin_id)).fetchone()[0]
        try:
            result = _summary(run_daily(conn))                                            # 평소와 같은 날짜 작업(상태 변경은 그래프 노드가 한다, R2)
        except Exception as e:  # noqa: BLE001  기록에 실패를 남기고 그대로 알린다
            conn.execute("UPDATE test_clock_advances SET job_result=%s WHERE advance_id=%s", (Jsonb({"error": str(e)[:500]}), adv))
            raise
        conn.execute("UPDATE test_clock_advances SET job_result=%s WHERE advance_id=%s", (Jsonb(result), adv))
        return {"advance_id": adv, "posting_code": code, "step": nxt["step"], "label": nxt["label"], "shifted_by_seconds": delta.total_seconds(),
                "dates_before": before, "dates_after": after, "job_result": result, "next": next_step(conn, code)}
    finally:
        conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (f"test_clock:{code}",))


def shift_to(conn: psycopg.Connection, code: str, t_plus_days: float, admin_id: int, *, note: str = "studio_prep") -> dict:
    """'지금 = 접수 마감 + t_plus_days 일'이 되게 날짜 7개를 같은 시간만큼 옮긴다(LangGraph Studio 준비 도구용, tools/studio_prep.py at).
    advance() 와 같은 길(시험 모드 검사·공고 잠금·app.test_advance 트랜잭션·test_clock_advances 기록)을 쓰되, 한 단계가 아니라 임의의 T+일로 옮기고
    날짜 작업(signals.daily)은 돌리지 않는다: Studio 에서 그래프를 손으로 하나씩 돌리기 위해서다(상태는 바꾸지 않는다, R2).
    기록의 step 은 옮긴 뒤 이미 지난 가장 늦은 날짜 단계(없으면 다음에 올 단계)이고, dates_after.mode 에 'shift_to' 와 T+일을 남긴다.
    그 공고 지원 건의 보관 기한(retain_until)·철회 시각(withdrawn_at)도 같은 만큼 옮긴다."""
    if not enabled():
        raise AdvanceRefused("TEST_MODE_OFF", "시험 모드에서만 공고 날짜를 옮길 수 있습니다")
    if not conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (f"test_clock:{code}",)).fetchone()[0]:
        raise AdvanceRefused("ADVANCE_RUNNING", "이 공고의 날짜 넘기기가 이미 진행 중입니다")
    try:
        cur = conn.execute("SELECT now() - apply_until FROM job_postings WHERE posting_code=%s", (code,)).fetchone()
        if not cur:
            raise LookupError("공고를 찾을 수 없습니다")
        with conn.transaction():
            conn.execute("SELECT set_config('app.test_advance','on',true)")              # advance() 와 같은 예외 창(DB-52)
            before = _dates(conn, code)
            delta = conn.execute("SELECT make_interval(secs => %s) - %s::interval", (float(t_plus_days) * 86400, cur[0])).fetchone()[0]
            conn.execute(f"UPDATE job_postings SET {', '.join(f'{c} = {c} - %(d)s::interval' for c in DATES)} WHERE posting_code=%(p)s", {"d": delta, "p": code})
            moved = conn.execute("""UPDATE applications SET retain_until = retain_until - %s::interval
                                    WHERE posting_code=%s AND purged_at IS NULL AND retain_until IS NOT NULL""", (delta, code)).rowcount
            conn.execute("UPDATE applications SET withdrawn_at = withdrawn_at - %s::interval WHERE posting_code=%s AND withdrawn_at IS NOT NULL", (delta, code))
            after = _dates(conn, code)
            _, targets, now = _targets(conn, code)
            passed = [k for k, t in targets if t is not None and t <= now]
            upcoming = sorted((t, k) for k, t in targets if t is not None and t > now)
            step = passed[-1] if passed else (upcoming[0][1] if upcoming else STEPS[-1][0])
            adv = conn.execute("""INSERT INTO test_clock_advances(posting_code,step,shifted_by,dates_before,dates_after,actor,admin_account_id,job_result)
                                  VALUES(%s,%s,%s,%s,%s,%s,%s,%s) RETURNING advance_id""",
                               (code, step, delta, Jsonb(before),
                                Jsonb({**after, "retain_until_moved": moved, "mode": "shift_to", "t_plus_days": float(t_plus_days), "by": note}),
                                ACTOR, admin_id, Jsonb({"skipped": "날짜 작업은 돌리지 않음(shift_to)"}))).fetchone()[0]
        return {"advance_id": adv, "posting_code": code, "step": step, "shifted_by_seconds": delta.total_seconds(),
                "dates_before": before, "dates_after": after}
    finally:
        conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (f"test_clock:{code}",))


def daily_runner(orch) -> Callable[[psycopg.Connection], dict]:
    """운영 예약 작업(celery_app.daily_task)과 같은 묶음 함수에 같은 그래프를 넘긴다."""
    from app.jobs import signals
    r = orch.runner
    return lambda c: signals.daily(c, orch.rd, graphs=r.s3, notice=r.notice_g, s0=r.s0, s1=r.s1, close=r.close_g, s2=r)

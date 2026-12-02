"""OP-08(N52): 날짜가 지났는데 처리가 끝나지 않은 공고를 관리자 화면에 "처리 지연"으로 보인다. 읽기만 한다(상태를 바꾸지 않는다, R2).
- 날짜가 지나고 유예(ops.delay_grace_minutes, R8)가 더 지나도 그 날짜의 작업이 남은 건이 있으면 지연이다.
  날짜 작업은 주기(jobs.tick_seconds)마다 돌므로 날짜 직후의 잠깐은 지연으로 보지 않는다.
- 보는 것: 1차 평가 시작(T+7)·1차 확정(T+14)·전형 마감(T+35)·발표일 확정(T+42)·보고서 생성·안내 발송.
- 표에 쓰지 않는다(지연은 기록에서 계산한다). 담당자 알림 종류를 늘리지 않는다."""
from __future__ import annotations

import psycopg

from app.graph.close_graph import NO_SHOW_FROM
from app.settings import settings

LABEL = "처리 지연"

# (이름, 남은 건 수를 공고별로 세는 SQL). %(g)s = 유예 분, %(nsf)s = 불참 처리 대상 상태, %(mx)s = 안내 재시도 최대 횟수
CHECKS = [
    ("1차 평가 시작", """SELECT v.posting_code, count(*) FROM v_screen_start_due v JOIN job_postings p USING(posting_code)
                          WHERE now() >= p.screen_start_at + make_interval(mins => %(g)s) GROUP BY 1"""),
    ("1차 확정", """SELECT v.posting_code, count(*) FROM v_screen_due v JOIN job_postings p USING(posting_code)
                     WHERE now() >= p.screen_due_at + make_interval(mins => %(g)s) GROUP BY 1"""),
    ("전형 마감(불참 처리)", """SELECT a.posting_code, count(*) FROM applications a JOIN job_postings p USING(posting_code)
                               WHERE a.status = ANY(%(nsf)s) AND a.purged_at IS NULL AND p.close_at IS NOT NULL
                                 AND now() >= p.close_at + make_interval(mins => %(g)s) GROUP BY 1"""),
    ("보고서 생성", """SELECT a.posting_code, count(DISTINCT a.application_id) FROM applications a JOIN interview_session s USING(application_id)
                        WHERE a.status='interview' AND a.purged_at IS NULL AND s.status='finished'
                          AND NOT EXISTS(SELECT 1 FROM final_report r WHERE r.application_id=a.application_id)
                          AND now() >= coalesce(s.ended_at, s.started_at) + make_interval(mins => %(g)s) GROUP BY 1"""),
    ("발표일 확정", """SELECT v.posting_code, count(*) FROM v_final_due v
                        WHERE now() >= v.announce_at + make_interval(mins => %(g)s) GROUP BY 1"""),
    ("안내 발송", """SELECT a.posting_code, count(DISTINCT a.application_id) FROM applications a
                      WHERE a.purged_at IS NULL AND (
                        EXISTS(SELECT 1 FROM v_notice_due v WHERE v.application_id=a.application_id AND now() >= v.scheduled_at + make_interval(mins => %(g)s))
                        OR EXISTS(SELECT 1 FROM applicant_notice n WHERE n.application_id=a.application_id AND n.status IN('pending','failed')
                                  AND n.attempts < %(mx)s AND now() >= n.scheduled_at + make_interval(mins => %(g)s)))
                      GROUP BY 1"""),
]


def posting_delays(conn: psycopg.Connection) -> dict[str, list[dict]]:
    """공고 코드 → [{step, count}]. 지연이 없는 공고는 빠진다."""
    args = {"g": int(settings()["ops"]["delay_grace_minutes"]), "nsf": list(NO_SHOW_FROM), "mx": int(settings()["notices"]["max_attempts"])}
    out: dict[str, list[dict]] = {}
    for step, sql in CHECKS:
        for code, n in conn.execute(sql, args).fetchall():
            if n:
                out.setdefault(code, []).append({"step": step, "count": int(n)})
    return out


def view(delays: list[dict] | None) -> dict | None:
    """화면 표시 값: {label: "처리 지연", text: "1차 확정 3건 · 안내 발송 1건"}. 지연이 없으면 None."""
    if not delays:
        return None
    return {"label": LABEL, "steps": delays, "text": " · ".join(f"{d['step']} {d['count']}건" for d in delays)}

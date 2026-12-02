"""결과 안내(DB-TRD 5절·6절): 응시 안내·1차 불합격·최종 합격·최종 불합격을 사이트 알림 + 이메일로 보낸다.
- 보내는 것은 안내 그래프(notice_graph)의 코드 노드다(R2). 예약 작업은 신호(그래프 시작)만 보낸다. LLM 은 쓰지 않는다.
- 문구는 템플릿 파일(config/notice_templates.yaml, OP-15)의 고정 틀이다. 코드에는 문구가 없다.
- 같은 안내는 두 번 나가지 않는다(UNIQUE). 시각이 지난 건만 대상이다(v_notice_due). 여러 번 돌아도 결과가 같다.
- 시험 모드에서는 이메일을 지원자 주소로 보내지 않고 환경변수 NOTICE_TEST_TO 로만 보낸다(redirected=true).
  그 값이 없으면 보내지 않고 'skipped'(이유 기록)로 둔다. 가짜로 성공 처리하지 않는다.
- SMTP 값은 환경변수(SMTP_HOST·SMTP_PORT·SMTP_USER·SMTP_PASSWORD·SMTP_FROM)에서만 읽는다. 없으면 failed 로 기록하고 관리자 알림을 보낸다."""
from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage
from functools import lru_cache

import psycopg
import yaml

from app.settings import ROOT, settings

STAGE = {"exam_invite": "coding", "screen_fail": "screen", "final_pass": "final", "final_fail": "final"}
ACTOR = {"exam_invite": "system:auto_invite", "screen_fail": "system:auto_notice", "final_pass": "system:auto_notice", "final_fail": "system:auto_notice"}


@lru_cache
def templates() -> dict:
    """안내 4종·사이트 알림 문구(OP-15). 문구는 템플릿 파일(settings notices.templates_file)에만 있다. 코드에 문구를 두지 않는다."""
    with open(ROOT / settings()["notices"]["templates_file"], encoding="utf-8") as f:
        return yaml.safe_load(f)


def _fill(text: str, **kw) -> str:
    return text.format(company=templates()["company"], **kw)


def subject(kind: str) -> str:
    return _fill(templates()["notices"][kind]["subject"])


def body(kind: str) -> str:
    return _fill(templates()["notices"][kind]["body"])


def site_text(key: str, **kw) -> str:
    """사이트 알림 문구(지원 현황 화면). 키는 템플릿 파일의 site 아래 이름."""
    return _fill(templates()["site"][key], **kw)


KINDS = tuple(STAGE)
SUBJECT = {k: subject(k) for k in KINDS}                                # 읽기 편하게 펼친 값(템플릿 파일에서 만든다)
BODY = {k: body(k) for k in KINDS}


class MailError(RuntimeError):
    pass


def _smtp_send(to: str, subject: str, body: str) -> None:
    host, port = os.environ.get("SMTP_HOST"), int(os.environ.get("SMTP_PORT") or 587)
    user, pw, sender = os.environ.get("SMTP_USER"), os.environ.get("SMTP_PASSWORD"), os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USER")
    if not (host and sender):
        raise MailError("SMTP_NOT_CONFIGURED")
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    msg.set_content(body)
    with smtplib.SMTP(host, port, timeout=20) as s:
        s.starttls(context=ssl.create_default_context())
        if user and pw:
            s.login(user, pw)
        s.send_message(msg)


_sender = _smtp_send


def set_sender(fn) -> None:
    """시험에서 메일 발송기를 바꾼다(실제로 보내지 않고 받는 주소·내용을 기록). 운영 코드는 부르지 않는다."""
    global _sender
    _sender = fn or _smtp_send


def due_applications(conn: psycopg.Connection) -> list[int]:
    """안내 신호를 보낼 지원 건: 시각이 지난 안내가 있거나(v_notice_due), 다시 보낼 안내(pending·failed, 횟수 남음)가 있는 건. 읽기만 한다."""
    mx = settings()["notices"]["max_attempts"]
    return [r[0] for r in conn.execute(
        """SELECT application_id FROM v_notice_due
           UNION SELECT application_id FROM applicant_notice WHERE status IN('pending','failed') AND attempts<%s
           ORDER BY 1""", (mx,)).fetchall()]


def create_due(conn: psycopg.Connection, application_id: int) -> int:
    """지원 건 하나의 시각이 지난 안내 행을 만든다(pending). UNIQUE 가 중복을 막는다. 안내 그래프 노드만 부른다(R2)."""
    n = 0
    for aid, kind, channel, at in conn.execute("SELECT application_id, kind, channel, scheduled_at FROM v_notice_due WHERE application_id=%s",
                                               (application_id,)).fetchall():
        n += conn.execute(
            """INSERT INTO applicant_notice(application_id,kind,stage,sent_by,channel,scheduled_at,status,body)
               VALUES(%s,%s,%s,%s,%s,%s,'pending',%s) ON CONFLICT ON CONSTRAINT notice_once DO NOTHING""",
            (aid, kind, STAGE[kind], ACTOR[kind], channel, at, body(kind))).rowcount
    return n


def deliver(conn: psycopg.Connection, notice_id: int) -> str:
    row = conn.execute("""SELECT n.application_id, n.kind, n.channel, n.attempts, a.candidate_id, a.is_test
                          FROM applicant_notice n JOIN applications a USING(application_id) WHERE n.notice_id=%s AND n.status IN('pending','failed')""",
                       (notice_id,)).fetchone()
    if not row:
        return "none"
    aid, kind, channel, attempts, cand, is_test = row
    if channel == "site":                                              # 사이트 알림: 행이 곧 알림이다(지원 현황 화면이 읽는다)
        conn.execute("UPDATE applicant_notice SET status='sent', sent_at=now(), attempts=attempts+1, fail_reason=NULL WHERE notice_id=%s", (notice_id,))
        return "sent"
    test_mode = bool(settings()["test_mode"])
    redirected, to = False, None
    if test_mode:
        redirected = True
        to = os.environ.get(settings()["notices"]["test_redirect_env"])
        if not to:
            conn.execute("""UPDATE applicant_notice SET status='skipped', sent_at=now(), redirected=true, fail_reason='시험 모드: 받는 주소(NOTICE_TEST_TO)가 없어 보내지 않음'
                            WHERE notice_id=%s""", (notice_id,))
            return "skipped"
    else:
        r = conn.execute("SELECT email FROM candidate_pii WHERE candidate_id=%s", (cand,)).fetchone()
        to = r[0] if r else None
    try:
        if not to:
            raise MailError("NO_RECIPIENT")
        _sender(to, subject(kind), body(kind))
    except Exception as e:  # noqa: BLE001
        conn.execute("UPDATE applicant_notice SET status='failed', attempts=attempts+1, fail_reason=%s, redirected=%s WHERE notice_id=%s",
                     (f"{type(e).__name__}: {str(e)[:150]}", redirected, notice_id))
        if attempts + 1 >= settings()["notices"]["max_attempts"]:      # 재시도를 다 썼으면 담당자에게 알린다(삭제 보류, DB-TRD 6절)
            conn.execute("INSERT INTO admin_notifications(kind,application_id,body) VALUES('notice_failed',%s,%s)", (aid, f"{kind} 이메일 발송 실패: {type(e).__name__}"))
        return "failed"
    conn.execute("UPDATE applicant_notice SET status='sent', sent_at=now(), attempts=attempts+1, fail_reason=NULL, redirected=%s, sent_to=%s WHERE notice_id=%s",
                 (redirected, to, notice_id))
    return "sent"


def send_for(conn: psycopg.Connection, application_id: int) -> dict:
    """지원 건 하나: 안내 행 만들기 → 보내기(실패한 것은 최대 횟수까지 다시). 안내 그래프(app/graph/notice_graph.py)의 코드 노드만 부른다(R2).
    예약 작업은 due_applications 로 대상을 찾아 그 그래프를 시작할 뿐이다."""
    created = create_due(conn, application_id)
    out = {"created": created, "sent": 0, "failed": 0, "skipped": 0}
    mx = settings()["notices"]["max_attempts"]
    for (nid,) in conn.execute("SELECT notice_id FROM applicant_notice WHERE application_id=%s AND status IN('pending','failed') AND attempts<%s ORDER BY notice_id",
                               (application_id, mx)).fetchall():
        out[deliver(conn, nid).replace("none", "skipped")] += 1
    return out

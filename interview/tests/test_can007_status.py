"""지원 현황(CAN-007): 다음 할 일 문구, 철회 버튼 조건(active), 코딩 결과 보기(coding_done), 알림을 누르면 갈 곳(href), 공통 머리글."""
import pathlib

from test_accounts_apps import env  # noqa: F401
from test_applications import start_test, submit_min
from test_notice_retention import set_status

WEB = pathlib.Path(__file__).resolve().parent.parent / "app" / "web"


def card(c):
    return c.get("/api/me/applications").json()["items"][0]


def test_UI114_UI159b_card_flags_follow_the_status(env):
    c, db = env.c, env.db
    start_test(c)
    aid = submit_min(c)
    a = card(c)
    assert a["active"] is True and a["coding_done"] is False                                    # 접수 완료: 철회할 수 있고 코딩 결과는 없다
    db.execute("UPDATE job_postings SET apply_until=now()-interval '15 days', edit_until=now()-interval '9 days', screen_start_at=now()-interval '8 days', "
               "screen_due_at=now()-interval '1 day', exam_from=now()-interval '1 day', close_at=now()+interval '20 days', announce_at=now()+interval '27 days' WHERE posting_code='JP-T-01'")
    set_status(db, aid, "coding_waiting")
    a = card(c)
    assert a["next"]["title"] == "다음 할 일: 2차 응시 (코딩 테스트 + AI 화상면접)" and a["next"]["button"]["label"] == "응시하기"   # 와이어프레임 문구
    assert a["coding_done"] is False
    set_status(db, aid, "coding")                                                               # 코딩을 마치고 화상 대기
    a = card(c)
    assert a["coding_done"] is True and a["active"] is True
    set_status(db, aid, "final_fail")
    a = card(c)
    assert a["active"] is False                                                                 # 끝난 지원은 철회 버튼이 없다(서버도 ALREADY_ENDED 로 막는다)
    assert c.post(f"/api/site/applications/{aid}/withdraw").status_code == 409


def test_UI134_notifications_carry_where_to_go(env):
    c, db = env.c, env.db
    start_test(c)
    aid = submit_min(c)
    set_status(db, aid, "coding_waiting")
    items = c.get("/api/me/notifications").json()["items"]
    first = next(x for x in items if x["text"].startswith("1차 서류에 합격했습니다"))
    pid = db.execute("SELECT public_id FROM job_postings WHERE posting_code='JP-T-01'").fetchone()[0]
    assert first["href"] == f"/me/results/{pid}" and "JP-" not in first["href"]                  # 누르면 1차 결과 화면으로(UI-134), 공고 코드 없음


def test_CAN007_page_uses_shared_header_and_real_withdraw_with_confirm():
    html = (WEB / "me_applications.html").read_text(encoding="utf-8")
    assert "await header()" in html and '<header class="hd">' not in html                       # 공통 머리글(위 메뉴 + 알림·내 정보·지원 현황·로그아웃)
    assert "confirm(" in html and "/withdraw" in html and "disabled title=\"이 판에서는" not in html    # 확인 창을 거쳐 철회(UI-114)
    assert "notifications/read" in html and "코딩 결과 보기" in html
    assert "알림 저장 표가 아직 없어" not in html
    js = (WEB / "static" / "site.js").read_text(encoding="utf-8")
    for k in ("about", "careers", "benefits", "process", "faq"):
        assert f'["{k}",' in js                                                                  # 머리글 메뉴는 홈의 구역으로 간다


def test_UI114_withdraw_confirm_shows_the_purge_date(env):
    """철회 확인 창의 삭제일: 1차 평가 전이면 1차 확정일 + fail_days, 코딩·화상 단계면 철회일 + withdraw_days(보관 규칙과 같다)."""
    import datetime as dt
    from app.settings import settings
    c, db = env.c, env.db
    r = settings()["retention"]
    start_test(c)
    aid = submit_min(c)
    db.execute("UPDATE job_postings SET screen_due_at=now()+interval '19 days' WHERE posting_code='JP-T-01'")      # 시험 공고는 날짜 일부만 있다. 실제 공고는 7개가 다 있다
    due = db.execute("SELECT screen_due_at FROM job_postings WHERE posting_code='JP-T-01'").fetchone()[0]
    assert dt.datetime.fromisoformat(card(c)["purge_on_withdraw"]) == due + dt.timedelta(days=r["fail_days"])
    set_status(db, aid, "coding_waiting")
    got = dt.datetime.fromisoformat(card(c)["purge_on_withdraw"])
    now = db.execute("SELECT now()").fetchone()[0]
    assert abs((got - (now + dt.timedelta(days=r["withdraw_days"]))).total_seconds()) < 60
    set_status(db, aid, "final_fail")
    assert card(c)["purge_on_withdraw"] is None                                                 # 끝난 지원은 철회 대상이 아니다


def test_CAN004_me_page_uses_server_active_flag_and_purge_date():
    html = (WEB / "me.html").read_text(encoding="utf-8")
    assert "find((x) => x.active)" in html and '["불합격", "철회"]' not in html                  # 문구 맞추기 대신 서버의 진행 중 여부
    assert "purge_on_withdraw" in html and "에 삭제됩니다" in html

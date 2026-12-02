"""채용 홈(CAN-001, UI-101~104): 구역 5개와 위 메뉴, 공고 카드에 필요한 값(직무·인원·남은 일수·구분), 공고 코드 노출 0건, 진행 중인 지원 표시."""
import json
import pathlib
import re

import pytest

from conftest import posting_unlocked
from test_accounts_apps import env  # noqa: F401
from test_applications import start_test, submit_min

WEB = pathlib.Path(__file__).resolve().parent.parent / "app" / "web"


def mine(env):
    """시험 공고(JP-T-01) 카드. 공개 식별자로 찾는다(공고 코드는 응답에 없다)."""
    pid = env.db.execute("SELECT public_id FROM job_postings WHERE posting_code='JP-T-01'").fetchone()[0]
    items = env.c.get("/api/site/postings").json()["items"]
    return next(x for x in items if x["id"] == pid), items


def test_UI101_home_has_menu_and_the_five_areas_with_jeongdol_only():
    html = (WEB / "home.html").read_text(encoding="utf-8")
    for anchor, label in (("about", "회사 소개"), ("careers", "채용 공고"), ("benefits", "복지"), ("process", "채용 절차"), ("faq", "자주 묻는 질문")):
        assert f'href="#{anchor}"' in html and f'id="{anchor}"' in html and label in html, anchor          # 위 메뉴 → 같은 페이지의 해당 구역
    for need in ("미션", "목표", "가치", "연혁", "recruit@", "02-000-0000", "로그인", "회원가입"):
        assert need in html, need                                                                          # 회사 소개(목표·가치·연혁), 담당자 연락처, 로그인·회원가입
    assert "정돌테크" in html and "모아테크" not in html and "새벽소프트" not in html
    assert len(re.findall(r'<div class="bcard">', html)) == 6                                              # 복지 카드 6개
    assert len(re.findall(r"<details><summary>", html)) == 5                                               # 자주 묻는 질문 5개
    assert 'class="step"' in html and html.count('class="step"') == 4                                      # 채용 절차 4단계


def test_UI102_103_posting_cards_carry_phase_days_left_headcount_and_family_without_codes(env):
    db = env.db
    posting_unlocked(db, "UPDATE job_postings SET headcount=2 WHERE posting_code='JP-T-01'")      # 시험 준비: 게시한 공고의 모집 인원은 잠긴다(0014)
    card, items = mine(env)
    assert card["phase"] == "open" and card["open"] is True and card["days_left"] == 5                    # 접수 중: "n일 남음"
    assert card["headcount"] == 2 and card["family_name"] == "백엔드" and card["levels"] == ["신입"]
    assert card["title"] == "백엔드 개발 신입 모집"                                                         # 공고 코드가 아니라 제목(N64)
    assert "JP-" not in json.dumps(items, ensure_ascii=False)                                              # 응답에 공고 코드 0건
    # 접수 마감 ~ 발표일: 서류 심사 중(지원 버튼 없음)
    db.execute("UPDATE job_postings SET apply_until=now()-interval '1 day', announce_at=now()+interval '30 days' WHERE posting_code='JP-T-01'")
    card, _ = mine(env)
    assert card["phase"] == "screening" and card["open"] is False and card["days_left"] is None
    # 발표일 뒤: 지난 공고
    db.execute("UPDATE job_postings SET announce_at=now()-interval '1 day' WHERE posting_code='JP-T-01'")
    card, _ = mine(env)
    assert card["phase"] == "past"
    # 게시 시각이 아직 오지 않았으면 접수 예정
    db.execute("UPDATE job_postings SET apply_until=now()+interval '5 days', announce_at=now()+interval '47 days', published_at=now()+interval '1 day' WHERE posting_code='JP-T-01'")
    card, _ = mine(env)
    assert card["phase"] == "upcoming"


def test_UI103_one_card_per_posting_and_split_postings_are_separate_cards(env):
    items = env.c.get("/api/site/postings").json()["items"]
    n = env.db.execute("SELECT count(*) FROM job_postings WHERE status='open'").fetchone()[0]
    assert len(items) == n and len({x["id"] for x in items}) == n                                          # 카드 수 = 게시된 공고 수


def test_UI104_active_application_flag_blocks_applying_to_another_posting(env):
    c = env.c
    start_test(c)
    assert c.get("/api/me/applications").json()["items"] == []
    aid = submit_min(c)
    items = c.get("/api/me/applications").json()["items"]
    assert len(items) == 1 and items[0]["active"] is True                                                  # 진행 중인 지원이 있다 → 화면은 "이미 진행 중인 지원이 있습니다"
    assert c.post("/api/site/applications/drafts", json={"posting_code": "JP-BE-01"}).status_code == 409   # 서버도 막는다
    assert c.post(f"/api/site/applications/{aid}/withdraw").status_code == 200
    assert c.get("/api/me/applications").json()["items"][0]["active"] is False                             # 철회하면 다시 지원할 수 있다


def test_UI112_home_js_sends_guests_to_login_and_back_and_hides_apply_button_unless_open():
    html = (WEB / "home.html").read_text(encoding="utf-8")
    assert '/login?next=' in html and '"/jobs/" + a.dataset.apply + "/apply"' in html                      # 로그인한 뒤 지원서 화면으로 돌아온다
    assert 'p.phase === "open" ?' in html                                                                  # 접수 중일 때만 지원하기 버튼
    assert "이미 진행 중인 지원이 있습니다" in html and "공고를 불러오지 못했습니다" in html and "다시 시도" in html
    assert "지난 공고" in html and "더보기" in html
    assert "const SHOW = 3;" in html and "RANK = { open: 0, upcoming: 1, screening: 2 }" in html          # 처음엔 3개, 접수 중인 공고가 앞

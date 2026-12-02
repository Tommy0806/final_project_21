"""지원서 화면(CAN-005) 와이어프레임 구성: ①~④ 구역, PDF 카드 강조·직접 작성·다시 올리기, 구역마다 카드와 오른쪽 위 '+ 추가', 동의 전 제출 꺼짐, 수정 기한 문구."""
import pathlib

from test_accounts_apps import env  # noqa: F401

WEB = pathlib.Path(__file__).resolve().parent.parent / "app" / "web"


def test_CAN005_page_follows_the_wireframe():
    html = (WEB / "apply.html").read_text(encoding="utf-8")
    js = (WEB / "static" / "apply.js").read_text(encoding="utf-8")
    for t in ("① 이력서 PDF 올리기 (최대 50쪽)", "② 인적사항 (필수)", "③ 학력 · 수상 · 경력 · 자격증 · 교육 · 기술 · 프로젝트", "④ 자기소개서 · 증명사진 · 외부 AI 처리 동의"):
        assert t in html, t
    assert "#c_pdf{border:2px solid" in html and 'id="manual"' in html and "직접 작성" in html               # PDF 카드 강조, 직접 작성 링크
    assert '"다시 올리기"' in js                                                                             # 읽은 뒤에는 다시 올리기
    assert 'class="sec"' in js and "data-add" in js and "비어 있습니다(선택 항목)" in js                      # 구역마다 카드, 오른쪽 위 + 추가
    assert "외부 AI 처리에 동의해야 지원할 수 있습니다" in js and '$("submit").disabled = !ok' in js            # 동의 전에는 제출이 꺼진다
    assert "지원서는 1차 평가 시작 하루 전(" in js and "p.edit_until" in js


def test_CAN005_postings_api_gives_edit_deadline_without_codes(env):
    items = env.c.get("/api/site/postings").json()["items"]
    mine = next(x for x in items if x["title"] == "백엔드 개발 신입 모집")
    assert mine["edit_until"] and "JP-" not in str(items)

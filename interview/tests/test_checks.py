"""꼬리 질문 코드 점검(FR-77 ⑤): 빈칸이 채워지지 않은 자리표시와 정답 유출 표현은 지원자에게 나가지 않는다."""
import pytest

from app.s2 import checks

ANS = "저는 멱등 키를 두고 중복 요청을 처리 이력으로 걸러내며 재시도에는 지수 백오프를 쓰겠습니다."


@pytest.mark.parametrize("q", [
    "~한 상황이라면, 현재 설계하신 중복 방지 방식이 재전송에도 누락을 막아 줄지 확인하시겠습니까?",
    "…한 상황이라면 어떻게 대응하시겠습니까?",
    "요청이 ... 늘어난 상황에서 어떻게 대응하시겠습니까?",
    "<상황>이라면 어떻게 하시겠습니까?",
    "○○가 몰린 상황에서 무엇을 먼저 확인하시겠습니까?",
])
def test_FR77_placeholders_are_flagged(q):
    assert "placeholder" in checks.code_checks(q, answer=ANS, based_on=None, hidden_numbers=set())


@pytest.mark.parametrize("q", [
    "실제 원인인 메모리 기반 대기열의 특징을 반영하고 있는지 확인하셨나요?",
    "정답은 무엇이라고 보십니까?",
])
def test_FR77_answer_leaks_are_flagged(q):
    assert "answer_leak" in checks.code_checks(q, answer=ANS, based_on=None, hidden_numbers=set())


def test_FR77_normal_question_passes_and_placeholder_is_rewritten_or_safe_framed():
    ok = "요청량이 두 배로 늘어 대기열이 밀리는 상황이라면, 재시도 간격은 어떻게 정하시겠습니까?"
    assert checks.code_checks(ok, answer=ANS, based_on=None, hidden_numbers=set()) == []
    bad = "~한 상황이라면, 중복 방지 방식이 재전송에도 누락을 막을지 확인하시겠습니까?"
    q, chk = checks.finalize_tail(bad, answer=ANS, based_on=None, premise=None, forbid=[], hid_nums=set(),
                                  shorten=lambda q, n: None, rewrite=lambda q, flags: None)   # 고쳐 쓰기 실패 → 안전 틀
    assert "~" not in q and chk["safe_frame"] is True and "placeholder" in chk["code_flags"]
    q2, chk2 = checks.finalize_tail(bad, answer=ANS, based_on=None, premise=None, forbid=[], hid_nums=set(),
                                    shorten=lambda q, n: None, rewrite=lambda q, flags: "재전송이 겹치는 상황이라면 중복 방지는 어떻게 보장하시겠습니까?")
    assert q2.startswith("재전송이 겹치는") and chk2["fixed"] is True and chk2["safe_frame"] is False   # 고쳐 쓰기 성공

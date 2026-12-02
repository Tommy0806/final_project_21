"""끝말 점검 보강과 고쳐 쓰기 이유 설명(계정주 11-19 결정, FR-77 ⑤·IV-12 '예/아니오 질문 금지').
- 측정(4b·8b)에서 걸러지지 않고 실제로 나간 끝말을 걸러 낸다. 의문사가 있으면 열린 질문이라 걸지 않는다.
- 고쳐 쓰기 모델에는 코드 이름(yes_no) 대신 무엇을 어떻게 고칠지 문장으로 넘긴다."""
import pytest

from app.prompts import s2 as P
from app.s2 import checks

LEAKED = [  # 측정에서 실제로 나간 질문(그대로)
    "승인 시각을 기준으로 중복 결제를 판단하는 방식이, 정산 화면의 매출 오류와 같은 문제를 방지할 수 있을까요?",
    "복합키와 후보키로 매칭되지 않는 거래는 필드별 가중치를 적용해 후보로 올릴 수 있을까요?",
    "Redis 장애 시 선점 정보 유실 시 결제 승인 사용자만 DB에 성공하는 방식은 다른 시나리오에서도 동일하게 적용 가능한가?",
    "승인 시각 기준으로 중복 결제를 판단하는 방식이 판매 시점의 공정성 문제를 해결할 수 있는가?",
    "Redis 장애 시 결제 승인 사용자만 DB에 성공하는 방식은 다른 시나리오에도 적용 가능하나?",
    "이 상황에서 중복된 작업이 누락 없이 처리되도록 설계하셨는데, 실제로는 같은 영상을 여러 번 다시 받아들이는 문제가 발생하지 않았나요?",   # 11-19 2차
    "이 상황에서 배포 전 평가 데이터와 실제 트래픽 데이터를 비교해 보신 적이 있으신가요?",
    "재시도 정책의 한계를 알고 계신가요?",
    "이처럼 데이터가 모두 도착했지만 처리 지연이 발생한 상황에서, 직전 답변에 '실제 삽입된 행을 트랜잭션 안에서 반영한다'고 하셨는데 이를 어떻게 구현할지 고민해 보셨나요?",   # 11-20: 의문사가 안긴 마디 안에만 있다
    "어떤 순서로 원인을 좁힐지 정해 두셨나요?",
    "이 방식이 왜 맞는지 검토해 보셨나요?",
]
OPEN = [
    "이 상황에서 캐시 만료 타이밍과 배치 실행 시간의 상관관계를 어떻게 검증할 수 있을까요?",
    "재시도가 몰릴 때 줄일 수 있는 방법에는 어떤 것이 있을까요?",
    "이 상황에서 원인을 어떤 순서로 좁히시겠습니까?",
    "그 판단의 근거와 확인 방법을 설명해 주세요.",
    "그때 왜 재시도 횟수를 늘리지 않았나요?",
    "그때 어떤 지표를 먼저 확인하셨나요?",
    "두 가지 방법 중 무엇을 먼저 시도해 보셨나요?",
    "어떻게 구현할지 정할 때, 무엇을 기준으로 삼으셨나요?",                                    # 안긴 마디 밖에도 의문사가 있다
]


@pytest.mark.parametrize("q", LEAKED)
def test_FR77_yes_no_endings_seen_in_measurement_are_caught(q):
    assert checks.is_yes_no(q) and "yes_no" in checks.code_checks(q, answer="", based_on=None, hidden_numbers=set())


@pytest.mark.parametrize("q", OPEN)
def test_FR77_open_questions_with_wh_word_pass(q):
    assert not checks.is_yes_no(q) and "yes_no" not in checks.code_checks(q, answer="", based_on=None, hidden_numbers=set())


def test_FR77_original_endings_still_caught_even_with_wh_word():
    """기존 8개 끝말은 그대로 엄격하게 건다(의문사 예외 없음)."""
    assert checks.is_yes_no("어떤 방식이 더 맞나요?") and checks.is_yes_no("이 방법이 가능합니까? 그렇다면 됩니까?")


def test_FR77_rewrite_prompt_explains_reasons_in_words():
    text = checks.explain(["yes_no", "no_quote"])
    prompt = P.render(P.REWRITE, question="방지할 수 있을까요?", reasons=text, limit="110")
    assert "예/아니오로 답할 수 있는 질문" in prompt and "어떻게 확인하시겠습니까?" in prompt
    assert "지원자가 하지 않은 말" in prompt
    assert "yes_no" not in prompt and "no_quote" not in prompt                    # 코드 이름은 넘기지 않는다
    assert set(checks.REASON_TEXT) >= {"yes_no", "not_a_question", "no_quote", "source_phrase", "answer_leak", "placeholder", "hanja", "internal_number"}

"""서버 안 모델 시험: NLI 라벨 순서(IV-43/FR-77), CE 입력(FR-81). 모델을 실제로 올린다."""
import pytest

from app.s2 import local_models


def test_FR77_nli_label_order_is_read_from_model_config():
    prem = "저는 대기열을 선택했고 재시도에는 지수 백오프를 씁니다."
    ent = local_models.nli(prem, "지원자는 대기열을 택했다.")
    con = local_models.nli(prem, "지원자는 대기열을 택하지 않았다.")
    neu = local_models.nli(prem, "지원자는 프론트엔드 개발자다.")
    assert ent["entailment"] > 0.6                      # 함의 ≥ 0.6 통과
    assert con["contradiction"] >= 0.3                  # 모순 ≥ 0.3 탈락
    assert neu["neutral"] > neu["entailment"] and neu["neutral"] > neu["contradiction"]
    assert sum(ent.values()) == pytest.approx(1.0, abs=1e-4)


def test_FR81_ce_is_probability_and_orders_relevance():
    s = "서비스에서 요청이 몰릴 때 응답이 늦어지고 일부 작업이 중복 처리되는 상황입니다."
    q = "이 상황에서 원인을 어떻게 좁히고 어떤 순서로 대응하시겠습니까?"
    # 실제 면접 답변 길이(여러 문장). CE 는 아주 짧은 답에는 관련성을 낮게 준다(0.05 안팎) — 실측 기록.
    good = local_models.ce_score(s + " " + q, (
        "먼저 지표로 병목 구간을 좁힙니다. 요청 대기열 길이와 처리 지연, 재시도 횟수를 구간별로 보고, 같은 작업이 중복 처리되는지 "
        "멱등 키 기준으로 확인합니다. 원인이 대기열 소비 속도라면 소비자 수와 배치 크기를 조정하고, 재시도 폭주라면 지수 백오프와 "
        "상한을 둡니다. 변경 뒤에는 같은 부하에서 지연 분포가 줄었는지 p95 기준으로 비교해 확인합니다."))
    bad = local_models.ce_score(s + " " + q, "오늘 점심은 김치찌개를 먹었습니다.")
    assert 0.0 <= bad < good <= 1.0                     # 이중 시그모이드 회귀 방지
    assert good > 0.4 > bad

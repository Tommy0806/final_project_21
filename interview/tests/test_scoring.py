"""IV-20·21·24·50·57 단위 시험 (LLM·DB 없음)."""
import pytest

from app.s2.scoring import apply_last_item_rule, near_line, next_action, tech_score


def na(**kw):
    base = dict(kind="main", depth=0, score=80, ce=0.9, band="중", topic_retried=False, items_left=5)
    base.update(kw)
    return next_action(**base)


def test_IV20_pass_goes_deeper_and_band_up():
    r = na()
    assert r["action"] == "tail" and r["band"] == "상"
    assert na(band="상")["band"] == "상"  # 상은 그대로


def test_IV20_pass_but_ce_low_retries_once_then_new_topic():
    assert na(ce=0.2)["action"] == "retry"
    assert na(ce=0.2, topic_retried=True)["action"] == "new_topic"


def test_IV20_mid_goes_new_topic_band_kept():
    r = na(score=55)
    assert r["action"] == "new_topic" and r["band"] == "중"


def test_IV20_low_main_retries_with_lower_band_unless_ha():
    assert na(score=30) == {"action": "retry", "band": "하", "reason": "low_main"}
    assert na(score=30, band="하")["band"] == "하"
    assert na(score=30, topic_retried=True)["action"] == "new_topic"


def test_IV20_tail2_always_new_topic_and_tail_never_lowers_band():
    assert na(kind="tail2", depth=2, score=95)["action"] == "new_topic"
    r = na(kind="tail1", depth=1, score=20)
    assert r["action"] == "new_topic" and r["band"] == "중"


def test_IV20_no_depth_three():
    assert na(kind="tail2", depth=2)["action"] != "tail"
    assert na(kind="tail1", depth=2, score=90)["action"] != "tail"


def test_IV21_last_item_continues_depth():
    act = na(score=55, items_left=1)
    assert apply_last_item_rule(act, items_left=1, can_tail=True, tail_allowed_by_score=True)["action"] == "tail"
    assert apply_last_item_rule(act, items_left=2, can_tail=True, tail_allowed_by_score=True)["action"] == "new_topic"
    assert apply_last_item_rule(act, items_left=1, can_tail=True, tail_allowed_by_score=False)["action"] == "new_topic"


def test_IV24_near_line_display_only():
    assert near_line(65) and near_line(74) and not near_line(64) and not near_line(75)


def test_IV50_max_path_is_100():
    rows = [dict(score=100, band="상", kind=k) for k in
            ["main", "tail1", "tail2", "main", "tail1", "tail2", "main", "tail1"]]
    assert tech_score(rows)["tech_score"] == pytest.approx(100.0, abs=0.01)


def test_IV50_same_scores_same_result_no_bonus_term():
    rows = [dict(score=70, band="중", kind="main"), dict(score=60, band="중", kind="tail1")]
    a, b = tech_score(rows), tech_score(list(rows))
    assert a == b
    expected = (0.7 * 0.8 * 1.0 + 0.6 * 0.8 * 1.3) / 10.1 * 100
    assert a["tech_score"] == pytest.approx(expected, abs=0.01)


def test_IV56_unevaluated_counts_zero_and_marks_provisional():
    r = tech_score([dict(score=None, band="중", kind="main", evaluated=False), dict(score=80, band="중", kind="main")])
    assert r["provisional"] is True and r["rows"][0]["score"] == 0.0

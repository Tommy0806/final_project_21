"""점수·분기·난이도: 모두 코드가 계산한다(IV-50, IV-20). 기준값은 설정에서만 읽는다(R8).
이 모듈에는 LLM·DB 호출이 없다(단위 시험 대상)."""
from __future__ import annotations

from app.settings import settings

BANDS = ["하", "중", "상"]


def band_up(b: str) -> str:
    return BANDS[min(BANDS.index(b) + 1, 2)]


def band_down(b: str) -> str:
    return BANDS[max(BANDS.index(b) - 1, 0)]


def depth_key(kind: str) -> str:
    return {"main": "main", "retry": "retry", "tail1": "tail1", "tail2": "tail2"}[kind]


def tech_score(rows: list[dict]) -> dict:
    """기술 점수 = Σ(답변 점수/100 × B × D) ÷ 10.1 × 100. 가산 항 없음(R3, N35·N51).
    rows: {score|None, band, kind, evaluated(bool)}. 미평가는 0으로 세고 provisional 을 올린다."""
    s = settings()["s2"]
    total, provisional, out = 0.0, False, []
    for r in rows:
        ok = r.get("evaluated", True) and r.get("score") is not None
        if not ok:
            provisional = True
        sc = float(r["score"]) if ok else 0.0
        b, d = s["weights_B"][r["band"]], s["weights_D"][depth_key(r["kind"])]
        total += sc / 100 * b * d
        out.append({"kind": r["kind"], "band": r["band"], "B": b, "D": d, "score": sc, "evaluated": ok})
    return {"tech_score": round(total / s["max_path_sum"] * 100, 2), "provisional": provisional, "rows": out}


def near_line(score: float) -> bool:
    lo, hi = settings()["s2"]["near_line"]
    return lo <= score <= hi  # 표시만. 분기는 표 그대로(IV-24, N48)


def next_action(*, kind: str, depth: int, score: float, ce: float | None, band: str, topic_retried: bool,
                items_left: int) -> dict:
    """분기 표(5.4, IV-20·21). kind: main|retry|tail1|tail2. 돌려주는 값:
    {action: tail|retry|new_topic, band: 다음 문항의 난이도, reason}"""
    s = settings()["s2"]
    p, f, ce_min = s["pass_score"], s["fail_score"], s["ce_min"]
    can_tail = depth < s["max_tail_depth"]
    if kind == "tail2":
        return {"action": "new_topic", "band": band, "reason": "tail2_done"}
    if score >= p:
        if ce is not None and ce >= ce_min and can_tail:
            return {"action": "tail", "band": band_up(band), "reason": "pass"}
        if ce is not None and ce < ce_min and not topic_retried and kind in ("main", "retry"):
            return {"action": "retry", "band": band, "reason": "ce_low"}
        return {"action": "new_topic", "band": band, "reason": "ce_low_after_retry" if ce is not None and ce < ce_min else "no_depth"}
    if score >= f:
        mid = {"action": "new_topic", "band": band, "reason": "mid"}
    elif kind in ("main", "retry") and not topic_retried:
        return {"action": "retry", "band": band_down(band), "reason": "low_main"}
    else:
        mid = {"action": "new_topic", "band": band, "reason": "low_no_retry"}
    return mid


def apply_last_item_rule(act: dict, *, items_left: int, can_tail: bool, tail_allowed_by_score: bool) -> dict:
    """IV-21: 남은 문항이 하나면 다른 주제로 넘어가지 않고 깊이를 이어 간다(꼬리가 허락될 때만)."""
    if items_left == 1 and act["action"] == "new_topic" and can_tail and tail_allowed_by_score:
        return {"action": "tail", "band": act["band"], "reason": "last_item_depth"}
    return act

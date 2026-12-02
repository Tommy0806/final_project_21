"""S1.grade: 1·2번 부분 점수 → 3번 기본 등급 + 경계 상향, 환산 점수(4.2절, CT-10·17·23·24). 코드만 한다. LLM·검색 호출 0건(CT-10)."""
from __future__ import annotations

from app.settings import settings

ORDER = ["L1", "L2", "L3", "L4", "L5"]


def cfg() -> dict:
    return settings()["coding"]


def base_grade(avg: float) -> str:
    """등급 표(설정 coding.grade_bands): 평균이 기준 이상인 첫 등급."""
    for lo, g in cfg()["grade_bands"]:
        if avg >= lo:
            return g
    return "L1"


def next_threshold(grade: str) -> float | None:
    """한 칸 위 등급의 기준선(평균)."""
    bands = {g: lo for lo, g in cfg()["grade_bands"]}
    i = ORDER.index(grade)
    return float(bands[ORDER[i + 1]]) if i + 1 < len(ORDER) else None


def upgrade_signal(attempts: list[dict]) -> tuple[bool, list[dict]]:
    """CT-17 상향 신호. attempts: [{slot, partial, verdicts:[{case_no, group, verdict}], kills:{case_no:[wrong index]}, wrong_kind:{index:kind}}] (100점 미만인 문항만 본다).
    ① 실패가 모두 그룹 1에만 있다 ② 실패 케이스가 오답 코드 하나가 걸러지는 케이스 안에 모두 들어가고 그 오답이 사소한 실수(minor)다. 실패에 시간 초과가 섞이면 인정하지 않는다(조기 중단으로 건너뛴 것도 시간 초과)."""
    reasons: list[dict] = []
    wrong = [a for a in attempts if a["partial"] < 100.0]
    if not wrong:
        return False, []
    for a in wrong:
        fails = [v for v in a["verdicts"] if v["verdict"] != "pass"]
        if not fails or any(v["verdict"] in ("timeout", "skipped", "compile_error") for v in fails):
            return False, []
        ok1 = all(v["group"] == 1 for v in fails)
        ok2 = False
        sets = [set(a["kills"].get(v["case_no"], [])) for v in fails]
        common = set.intersection(*sets) if sets and all(sets) else set()
        if common and any(a["wrong_kind"].get(i) == "minor" for i in common):
            ok2 = True
        if not (ok1 or ok2):
            return False, []
        reasons.append({"slot": a["slot"], "rule": "group1_only" if ok1 else "minor_wrong_code"})
    return True, reasons


def decide(q1: float, q2: float, attempts: list[dict] | None = None) -> dict:
    """돌려주는 값: {avg, base, grade, upgraded, reason}. 평균이 다음 등급 기준선보다 margin 이내로 낮고 상향 신호가 있으면 한 칸만 올린다. 내리는 조정은 없다."""
    avg = round((q1 + q2) / 2.0, 2)
    base = base_grade(avg)
    grade, upgraded, reason = base, False, None
    nxt = next_threshold(base)
    if nxt is not None and attempts is not None and 0 < nxt - avg <= cfg()["upgrade_margin"]:
        sig, rs = upgrade_signal(attempts)
        if sig:
            grade, upgraded, reason = ORDER[ORDER.index(base) + 1], True, {"avg": avg, "next_threshold": nxt, "signals": rs}
    return {"avg": avg, "base": base, "grade": grade, "upgraded": upgraded, "reason": reason}


def scaled(grade: str, p: float) -> float:
    """q3_scaled = 시작 점수(등급) + 40 × p / 100. p = 3번 부분 점수(0~100)."""
    t = cfg()["score_table"][grade]
    return round(t["start"] + cfg()["scale_span"] * p / 100.0, 2)


def gate(conn, grade: str) -> float:
    """추천 기준(gate)은 gate_coding_by_grade 한 곳에서 읽는다(R8)."""
    return float(conn.execute("SELECT min_q3 FROM gate_coding_by_grade WHERE grade=%s", (grade,)).fetchone()[0])


def band(score: float) -> str:
    """화상 시작 난이도: 3번 환산 점수(0~100)를 상·중·하로 나눈다(계정주 11-17). 경계값은 설정 coding.band_cuts 에서 읽는다(R8). 미만/이상: 하 < low <= 중 < high <= 상."""
    cuts = cfg()["band_cuts"]
    return "하" if score < cuts["low"] else ("중" if score < cuts["high"] else "상")


def band_adjusted(score: float, delta: float | None) -> dict:
    """LLM 조정 적용(계정주 11-17, B안): LLM 이 환산 점수를 ±coding.band_adjust_max 점까지만 조정한다. 상한은 여기서 코드가 막는다(R7, 프롬프트로 막지 않는다).
    돌려주는 값: {base_score, delta_asked, delta_applied, final_score, band, clamped}. 최종 점수는 0~100 안이다."""
    cap = float(cfg()["band_adjust_max"])
    asked = 0.0 if delta is None else float(delta)
    applied = max(-cap, min(cap, asked))
    final = max(0.0, min(100.0, round(score + applied, 2)))
    return {"base_score": score, "delta_asked": asked, "delta_applied": applied, "final_score": final, "band": band(final), "clamped": applied != asked}

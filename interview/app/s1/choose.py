"""3번 유형 고르기(CT-14·14a·14b·15, 07a 2.4). 코드만 한다(LLM 없음). 유형은 등급별 허용표 안에서만 고른다(CT-01).
- 틀린 문제(100점 미만, 상향 신호가 있는 문제 제외)가 있으면: 검색된 설명서의 유형 ∩ 허용표 − 1·2번 유형(약점과 가까운 새 유형).
- 틀린 유형과 검색 상위 3의 유형이 하나도 안 겹치면 critic 1회가 필요하다(CT-15). 그 경로는 허용표에서 인접 유형을 고르고 '단위 코드 보강 필요 유형'으로 기록한다.
- 1·2번을 모두 맞혔으면 1·2번 유형을 빼고 허용표에서 고른다. 검색 문서는 지문 상황에만 쓴다(CT-14a, N90).
- '인접'의 정의가 TRD 에 없어(인접 표 없음), 검색이 올린 유형을 인접으로 본다. 같은 입력이면 같은 유형이 나오도록 지원 건 번호로 고정해 고른다."""
from __future__ import annotations

import psycopg

from app.s1 import session as S


def wrong_types(attempts: list[dict], signal_slots: set[int]) -> list[str]:
    """틀린 문제의 유형. attempts: [{slot, partial, type}]."""
    return sorted({a["type"] for a in attempts if a["partial"] < 100.0 and a["slot"] not in signal_slots})


def critic_needed(attempts: list[dict], signal_slots: set[int], top_types: list[str]) -> tuple[bool, str]:
    """CT-15: 1·2번이 모두 100점이면 생략(N91). 틀린 유형과 상위 3 유형이 하나도 안 겹칠 때만 1회."""
    wt = wrong_types(attempts, signal_slots)
    if not wt:
        return False, "1·2번 모두 100점(또는 상향 신호) → 생략"
    if set(wt) & set(top_types):
        return False, "틀린 유형과 상위 3 유형이 겹침 → 생략"
    return True, f"틀린 유형 {wt} 와 상위 3 유형 {sorted(top_types)} 가 겹치지 않음"


def _stable(options: list[str], aid: int) -> str:
    opts = sorted(options)
    return opts[aid % len(opts)]


def pick_type(conn: psycopg.Connection, aid: int, grade: str, attempts: list[dict], signal_slots: set[int], top_types: list[str] | None, critic_ran: bool) -> dict:
    allowed = S.allowed_types(conn, grade)
    used = {a["type"] for a in attempts}
    wt = wrong_types(attempts, signal_slots)
    pool_free = sorted(allowed - used) or sorted(allowed)                       # 허용표에서 1·2번 유형을 뺀 것(비면 허용표 전체)
    rec = {"weak_types": wt, "used_types": sorted(used), "allowed_count": len(allowed), "top_types": sorted(top_types or []), "docs_used_for_type": False, "critic_ran": critic_ran}
    if not wt:
        rec.update(type=_stable(pool_free, aid), reason="약점 없음 → 허용표(1·2번 유형 제외)")
        return rec
    cands = sorted((set(top_types or []) & allowed) - used)
    if cands and not critic_ran:
        rec.update(type=_stable(cands, aid), reason="검색된 설명서 유형 ∩ 허용표 − 1·2번 유형", docs_used_for_type=True, candidates=cands)
        return rec
    gap = sorted(set(wt) - set(top_types or []))
    rec.update(type=_stable(pool_free, aid), reason=("critic 경로: 허용표에서 인접 유형(필요 유형의 근거 없음)" if critic_ran else "검색 유형이 허용표 밖이거나 1·2번과 같아 허용표에서 고름"),
               unit_code_gap_types=gap if critic_ran else [])
    return rec

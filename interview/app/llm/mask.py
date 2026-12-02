"""가리기(R5)와 금지어 검사(NF-02). 외부 LLM 에는 가린 글만 나간다."""
from __future__ import annotations

import re

SAFE_WORD = "해당 시스템"


def pii_terms(row: dict | None) -> list[str]:
    """candidate_pii 한 행에서 가릴 낱말을 뽑는다(이름·이메일·전화·주소·성별 등)."""
    if not row:
        return []
    out: list[str] = []
    for k in ("name", "email", "phone", "address", "github_url"):
        v = row.get(k)
        if v:
            out.append(str(v))
    return [t for t in out if len(t) >= 2]


def mask_pii(text: str, terms: list[str]) -> str:
    for t in sorted(set(terms), key=len, reverse=True):
        text = text.replace(t, "[지원자 정보]")
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[이메일]", text)
    text = re.sub(r"\b01[016789][- ]?\d{3,4}[- ]?\d{4}\b", "[전화]", text)
    return text


def find_forbidden(text: str, forbid: list[str]) -> list[str]:
    low = text.lower()
    return [w for w in forbid if w and w.lower() in low]


def mask_forbidden(text: str, forbid: list[str]) -> str:
    """코드가 '해당 시스템' 으로 가린다(FR-77 ③)."""
    for w in sorted(set(forbid), key=len, reverse=True):
        if w:
            text = re.sub(re.escape(w), SAFE_WORD, text, flags=re.I)
    return text

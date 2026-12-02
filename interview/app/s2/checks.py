"""질문 점검(FR-53, FR-77, IV-12, IV-41~44). 판정은 코드가 한다.
- 1·2번과 본 질문: 금지어 + 글자 수만(IV-42). CE 로 질문을 검사하지 않는다.
- 꼬리 질문: 문서 ID 지움 → NLI → 금지어 → 줄이기 → 코드 점검 → (고쳐 쓰기 1회) → 안전 틀 → 최종 가림."""
from __future__ import annotations

import re
from typing import Callable

from app.llm.mask import find_forbidden, mask_forbidden
from app.s2 import local_models
from app.settings import settings

# 문서 ID(예: UNT-A12, PRJ-MED-2, ISS-TKT-03#s1). 경계는 ASCII 로만 본다: \b·\w 는 한글도 글자로 쳐서
# 'UNT-A12을'·'PRJ-MED-2는' 처럼 조사가 붙으면 ID 가 안 지워지거나 일부('-2')가 남았다(11-22 수정).
DOC_ID = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2,5}(?:-[A-Z0-9]{1,6}){1,3}(?:#[A-Za-z0-9_]+)?(?![A-Za-z0-9_])")
SOURCE_PHRASES = ["근거 문서", "문서에 따르면", "문서에서", "사내 사례", "사내", "회사에서는", "저희 사례", "저희 회사", "내부 자료"]
# 상황 카드에만 더 거는 출처 표현(계정주 11-19: 카드에 "회사에서 있었던 일"이라고 밝히지 않는다)
CARD_SOURCE_PHRASES = ["회사에서", "회사의", "회사가", "당사", "저희"]                    # '회사의'는 11-19 2차, '회사가'는 11-20 측정에서 빠져나감
# 정답·원인을 알려 주는 말(숨김 섹션의 내용이 질문으로 새는 것). 지원자는 회사의 실제 원인을 모른다.
ANSWER_LEAK = ["실제 원인", "진짜 원인", "정답은", "회사의 원인", "실제로는 원인"]
# 카드에만 더 거는 원인 단정(11-20 측정: "…의존하기 시작했기 때문입니다"). 카드는 현상·영향·제약만 쓴다.
# "오류 때문에 혼란을 겪었습니다"처럼 영향을 말하는 '때문에'는 걸지 않고, 문장을 원인으로 맺는 꼴만 건다.
CARD_CAUSE = re.compile(r"때문(입니다|이었습니다|이다|이었다|인 것으로|으로\s*(보|확인|밝혀|추정))")
# 빈칸을 채우지 않고 나간 자리표시(작은 모델이 프롬프트의 예시 글자를 그대로 베끼는 경우)
PLACEHOLDER = re.compile(r"~|…|\.{3}|[○□◯]|OOO|XXX|xx+|<[^<>]{1,30}>|\{[^{}]{1,30}\}|\[[^\[\]]{1,12}\]\s*(?:한|인|이)\s*상황")
HANJA = re.compile(r"[一-鿿]")
YES_NO_END = re.compile(r"(입니까|인가요|하나요|할까요|맞나요|됩니까|없나요|있나요)\s*[?？]?\s*$")
# 계정주 11-19 추가: 측정에서 실제로 걸러지지 않고 나간 끝말. "어떤 방법이 있을까요?"처럼 의문사가 있으면 열린 질문이라 걸지 않는다.
YES_NO_END_EXTRA = re.compile(r"(있을까요|볼까요|될까요|가능할까요|가능한가|가능하나|있는가|있나|되나요|않았나요|않나요|있으신가요|계신가요|아시나요|셨나요)\s*[?？]?\s*$"
                              r"|적이\s*있")                                            # 11-19 2차: '발생하지 않았나요', '해 보신 적이 있으신가요' / 11-20: '고민해 보셨나요'
WH_WORD = re.compile(r"어떻게|어떤|어떠|무엇|무슨|뭐|왜|어느|얼마나|언제|어디|누가|누구|몇")
_EMBED_END = re.compile(r"[가-힣]*([가-힣])지(?=[\s,]|$)")


def _embedded(prev: str) -> bool:
    """'할지·될지·하는지·인지·했던지'처럼 물음을 안은 마디의 끝인가('늘리지 않았나요'의 '-지'는 아니다)."""
    return prev in "는은인던을" or (0xAC00 <= ord(prev) <= 0xD7A3 and (ord(prev) - 0xAC00) % 28 == 8)   # 받침 ㄹ


def _open_wh(q: str) -> bool:
    """안긴 마디('어떻게 구현할지 고민해 보셨나요')의 의문사를 빼고도 의문사가 남는가. 남아야 열린 질문이다."""
    out, last = [], 0
    for m in _EMBED_END.finditer(q):
        if _embedded(m.group(1)):
            head = q[last:m.end()]
            cut = max(head.rfind(","), head.rfind(". "))
            out.append(head[:cut + 1] if cut >= 0 else "")
            last = m.end()
    out.append(q[last:])
    return bool(WH_WORD.search("".join(out)))


def is_yes_no(question: str) -> bool:
    """예/아니오로 답할 수 있는 질문인가(끝말 점검)."""
    q = question.strip()
    return bool(YES_NO_END.search(q) or (YES_NO_END_EXTRA.search(q) and not _open_wh(q)))


def strip_doc_ids(text: str) -> str:
    return DOC_ID.sub("", text).replace("  ", " ").strip()


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s)


def quote_present(based_on: str, answer: str, min_len: int = 4, ratio: float = 0.7) -> bool:
    """인용 확인(4글자 70%): based_on 의 4글자 조각 가운데 70% 이상이 답변에 있어야 한다."""
    b, a = _norm(based_on), _norm(answer)
    if len(b) < min_len:
        return False
    grams = {b[i:i + min_len] for i in range(len(b) - min_len + 1)}
    return sum(g in a for g in grams) / len(grams) >= ratio


def code_checks(question: str, *, answer: str, based_on: str | None, hidden_numbers: set[str]) -> list[str]:
    """⑤ 코드 점검. 걸린 항목 이름 목록(빈 목록 = 통과)."""
    bad: list[str] = []
    if any(p in question for p in SOURCE_PHRASES):
        bad.append("source_phrase")
    if any(p in question for p in ANSWER_LEAK):
        bad.append("answer_leak")
    if PLACEHOLDER.search(question):
        bad.append("placeholder")
    if HANJA.search(question):
        bad.append("hanja")
    if not re.search(r"[?？]|요\s*$|까\s*$|오\s*$|세요", question):
        bad.append("not_a_question")
    if is_yes_no(question):
        bad.append("yes_no")
    if any(n in question for n in hidden_numbers):
        bad.append("internal_number")
    if based_on is not None and not quote_present(based_on, answer):
        bad.append("no_quote")
    return bad


def card_checks(card: str, *, forbid: list[str], hidden_numbers: set[str]) -> tuple[str | None, dict]:
    """꼬리 질문의 상황 카드 점검(계정주 11-19: 꼬리에도 상황 카드). 질문과 같은 방어를 건다.
    문서 ID 지움 → 금지어 가림 → 출처 표현·정답 암시·자리표시·한자·사내 수치가 남으면 카드를 빼고 질문만 낸다."""
    chk: dict = {"card": None}
    s = strip_doc_ids(card or "").strip()
    if not s:
        return None, chk
    if find_forbidden(s, forbid):
        s = mask_forbidden(s, forbid)
        chk["card_forbid_masked"] = True
    bad = []
    if any(p in s for p in SOURCE_PHRASES + CARD_SOURCE_PHRASES):
        bad.append("source_phrase")
    if any(p in s for p in ANSWER_LEAK) or CARD_CAUSE.search(s):
        bad.append("answer_leak")
    if PLACEHOLDER.search(s):
        bad.append("placeholder")
    if HANJA.search(s):
        bad.append("hanja")
    if any(n in s for n in hidden_numbers):
        bad.append("internal_number")
    if bad:
        chk["card"] = {"dropped": bad}
        return None, chk
    chk["card"] = {"len": len(s)}
    return s, chk


# 고쳐 쓰기 모델에 넘길 걸린 이유(코드 이름 대신 무엇을 어떻게 고칠지). 계정주 11-19: 코드 이름만 넘기면 끝말만 살짝 바꿔 다시 걸렸다.
REASON_TEXT = {
    "yes_no": "예/아니오로 답할 수 있는 질문입니다. '어떻게 확인하시겠습니까?', '왜 그렇게 판단하십니까?', '무엇을 먼저 보시겠습니까?'처럼 방법·이유·대상을 묻는 질문으로 바꾸세요.",
    "not_a_question": "질문 문장이 아닙니다. 물음표로 끝나는 질문이나 '설명해 주세요'로 끝나는 요청으로 바꾸세요.",
    "no_quote": "지원자가 하지 않은 말을 한 것처럼 붙였습니다. 직전 답변에 있던 내용만 가리키거나, 지원자가 말했다고 단정하지 마세요.",
    "source_phrase": "출처를 밝히는 말(사내, 문서에서, 회사에서, 당사, 저희 등)이 있습니다. 그 말을 빼고 일반적인 상황으로 쓰세요.",
    "dangling_situation": "질문이 '이 상황'을 가리키지만 화면에 상황 설명이 없습니다. '이 상황에서'를 빼고, 필요한 상황은 질문 안에 짧게 넣거나 직전 답변의 내용을 가리키세요.",
    "answer_leak": "원인이나 정답을 알려 주는 말이 있습니다. 지원자가 스스로 좁히도록 묻기만 하세요.",
    "placeholder": "빈칸이나 기호(~, …, ○)로 내용을 대신했습니다. 실제 내용을 쓰세요.",
    "hanja": "한자가 있습니다. 한글로만 쓰세요.",
    "internal_number": "회사 내부 수치가 있습니다. 수치를 빼고 '크게 늘었다'처럼 쓰세요.",
}


SITUATION_REF = re.compile(r"(?<![가-힣])(이|위|이런|이러한|위의)\s*상황")              # '그 상황'은 직전 답변을 가리킬 수 있어 뺀다
LEAD_SITUATION = re.compile(r"^\s*(이|위|이런|이러한)\s*상황(에서|이라면|일 때|에)\s*,?\s*")


def refers_to_card(question: str) -> bool:
    """질문이 화면의 상황 카드를 가리키는가('이 상황에서' 등)."""
    return bool(SITUATION_REF.search(question or ""))


def strip_lead_situation(question: str) -> str:
    """맨 앞의 '이 상황에서,'만 코드로 지운다(고쳐 쓰기를 이미 쓴 질문용)."""
    return LEAD_SITUATION.sub("", question or "", count=1).strip()


def explain(flags: list[str]) -> str:
    return "\n".join(f"- {REASON_TEXT.get(f, f)}" for f in flags) or "- (이유 없음)"


def hidden_numbers(texts: list[str]) -> set[str]:
    """숨김 섹션에 나온 두 자리 이상 수치(사내 수치). 질문에 나오면 걸린다."""
    out: set[str] = set()
    for t in texts:
        out.update(re.findall(r"\d{2,}(?:[.,]\d+)?\s?(?:%|ms|초|분|건|대|개|배)", t))
    return {x.strip() for x in out}


def safe_frame(answer: str, limit: int) -> str:
    """답변 인용 안전 틀 질문: 판단 근거와 확인 방법만 묻는다."""
    tpl = "'{q}'라고 하셨는데, 그렇게 판단한 근거와 확인 방법을 설명해 주세요."
    quote = answer.strip().replace("\n", " ")
    for n in range(min(len(quote), 40), 3, -2):
        s = tpl.format(q=quote[:n])
        if len(s) <= limit:
            return s
    return "방금 답변에서 판단한 근거와 확인 방법을 설명해 주세요."


def finalize_basic(question: str, *, limit: int, forbid: list[str], shorten: Callable[[str, int], str | None]) -> tuple[str, dict]:
    """1·2번·본 질문: 금지어(가림)와 글자 수. 넘으면 같은 경로 모델로 1회 줄이고 그래도 넘으면 한도를 낮춰 한 번 더(IV-12)."""
    chk: dict = {"path": "basic", "shortened": 0}
    q = strip_doc_ids(question)
    if len(q) > limit:
        for lim in (limit, int(limit * 0.8)):
            s = shorten(q, lim)
            chk["shortened"] += 1
            if s and len(s) <= limit and not is_yes_no(s):
                q = strip_doc_ids(s)
                break
    if find_forbidden(q, forbid):
        chk["forbid_masked"] = True
        q = mask_forbidden(q, forbid)
    chk["len"] = len(q)
    chk["ok"] = len(q) <= limit
    return q, chk


def finalize_tail(question: str, *, answer: str, based_on: str | None, premise: str | None, forbid: list[str],
                  hid_nums: set[str], shorten: Callable[[str, int], str | None],
                  rewrite: Callable[[str, list[str]], str | None], card: str | None = None) -> tuple[str, dict]:
    s = settings()["s2"]
    limit = s["q_max_chars"]
    chk: dict = {"path": "tail", "nli": None, "fixed": False, "safe_frame": False}
    q = strip_doc_ids(question)                                            # ①
    seen = f"{card} {answer}" if card else answer                          # 지원자가 들은 것(상황 카드) + 말한 것(답변)
    nli_res = local_models.nli(seen, premise) if premise else None         # ②
    if nli_res is None:
        chk["nli"] = "skipped"                                             # IV-43: 검사 생략 기록으로 진행
    else:
        chk["nli"] = nli_res
        if nli_res["contradiction"] >= s["nli"]["contradict"] and nli_res["entailment"] < s["nli"]["entail"]:
            chk["nli_verdict"] = "contradiction"
            q, chk["safe_frame"] = safe_frame(answer, limit), True
            return mask_forbidden(q, forbid), chk
    if find_forbidden(q, forbid):                                          # ③ (LLM 고쳐 쓰기는 rewrite 경로가 대신한다)
        q = mask_forbidden(q, forbid)
        chk["forbid_masked"] = True
    if len(q) > limit:                                                     # ④
        s2 = shorten(q, limit)
        q = strip_doc_ids(s2) if s2 else q
    bad = code_checks(q, answer=answer, based_on=based_on, hidden_numbers=hid_nums)   # ⑤
    chk["code_flags"] = bad
    if bad:
        fixed = rewrite(q, bad)
        chk["fixed"] = True
        if fixed:
            q = strip_doc_ids(mask_forbidden(fixed, forbid))
            bad2 = code_checks(q, answer=answer, based_on=None, hidden_numbers=hid_nums)
            chk["code_flags_after"] = bad2
            bad = bad2
        if bad or not fixed:
            q, chk["safe_frame"] = safe_frame(answer, limit), True
    if len(q) > limit:                                                     # ⑥
        q = safe_frame(answer, limit)
        chk["safe_frame"] = True
    q = mask_forbidden(q, forbid)
    chk["len"], chk["ok"] = len(q), len(q) <= limit
    return q, chk

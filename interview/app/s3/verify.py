"""S3 verify(S3-30, 6.5절): V1~V10 을 코드로 검사한다. LLM 출력은 이 검사를 지난 뒤에만 저장된다(S3-02).
돌려주는 값: (정리된 judge, 결과). 결과의 retry 에 사유가 있으면 호출자가 한 번만 다시 요청한다. 재요청 뒤에도 남은 위반은 항목을 버리거나 결론을 자동 보류한다."""
from __future__ import annotations

import re

from app.s3.load import valid_ref_ids
from app.settings import settings
from app.s3.schemas import FinalJudge, Point, TalentItem

NUM = re.compile(r"\d")
DECISION_WORDS = re.compile(r"(합격|불합격|점수|등급|추천)")
RECOMMEND_WORD = re.compile(r"추천")
CORRECT_WORDS = re.compile(r"(정확(하|합|했)|틀렸|틀린|오답|정답|맞(다|습니다|았)|옳(다|습니다))")
EMOTION_WORDS = re.compile(r"(감정|표정|불안|긴장|떨렸|떨리|두려|기쁨|슬픔|화가|침착한 표정|자신감 있는 어조)")
PROBLEM_NO = re.compile(r"(문제\s*\d|\d\s*번\s*문제|[A-Z]\d{1,2}\s*번)")


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def _items(j: FinalJudge):
    for p in j.tech_strengths:
        yield "tech_strengths", p
    for p in j.tech_weaknesses:
        yield "tech_weaknesses", p
    for n in j.nontech:
        yield "nontech", n


def _texts(j: FinalJudge) -> list[tuple[str, str]]:
    """V3·V6 이 보는 글 칸(결론 칸·확인 질문은 따로)."""
    out = [(f"{sec}.{i}", it.text) for sec in ("tech_strengths", "tech_weaknesses", "nontech")
           for i, it in enumerate(getattr(j, sec))]
    out += [(f"contradictions.{i}", t) for i, t in enumerate(j.contradictions)]
    out += [("overall", j.overall), ("conclusion_reason", j.conclusion_reason)]
    return out


def verify(j: FinalJudge, ctx: dict, *, retried: bool) -> tuple[FinalJudge, dict]:
    ok_ids = valid_ref_ids(ctx)
    answers = {t["id"]: _norm(t.get("answer", "")) for t in ctx["turns"] if t["text_included"]}
    tails = {t["id"] for t in ctx["turns"] if t["kind"] in ("tail1", "tail2")}
    talent_ids = {t["id"] for t in ctx["talent"]}
    algo_ok = set(ctx["algo_keys"])
    dropped: list[dict] = []
    retry: list[str] = []
    forced_hold: str | None = None

    def drop(sec: str, idx: int, why: str) -> None:
        dropped.append({"section": sec, "index": idx, "why": why})

    # V1·V2: 항목 단위 — 어기면 그 항목을 버린다
    def keep(sec: str, idx: int, it) -> bool:
        if isinstance(it, TalentItem) and it.talent_id not in talent_ids:
            drop(sec, idx, "V2:talent_id"); return False
        for r in it.refs:
            if r.id not in ok_ids.get(r.src, set()):
                drop(sec, idx, f"V2:ref {r.src}:{r.id}"); return False
            if r.quote and r.src == "turn" and _norm(r.quote) not in answers.get(r.id, ""):
                drop(sec, idx, "V1:quote"); return False
        if sec != "nontech" and not it.refs:
            drop(sec, idx, "V2:no_refs"); return False                       # 항목마다 근거 1개 이상(6.4절)
        return True

    for sec in ("tech_strengths", "tech_weaknesses", "nontech"):
        lst = getattr(j, sec)
        setattr(j, sec, [it for i, it in enumerate(lst) if keep(sec, i, it)])

    # V9: resume_match 가 일치·낮음이면 이력서 인용 1개 이상. 아니면 그 대조 문구만 버린다
    for sec in ("tech_strengths", "tech_weaknesses"):
        for p in getattr(j, sec):
            if p.resume_match in ("일치", "이력서보다 낮음") and not any(r.src == "resume" and r.quote for r in p.refs):
                p.resume_match = None
                dropped.append({"section": sec, "why": "V9:resume_quote"})

    # V8: 코딩 근거 항목 — 문제 번호가 글에 없고 algo_types 가 키 목록 안
    for sec in ("tech_strengths", "tech_weaknesses"):
        keep_list = []
        for i, p in enumerate(getattr(j, sec)):
            coding = bool(p.algo_types) or any(r.src == "coding" for r in p.refs)
            if coding and (PROBLEM_NO.search(p.text) or any(a not in algo_ok for a in p.algo_types)):
                retry.append("V8")
                if retried:                                                     # 재요청 뒤에도 어기면 그 항목을 버린다
                    drop(sec, i, "V8:coding_item")
                    continue
            keep_list.append(p)
        setattr(j, sec, keep_list)

    # V3: 글 칸에 숫자·점수·등급·합불 낱말이 없다. 추천 낱말은 결론 칸에만
    bad_text: set[str] = set()
    for name, txt in _texts(j):
        body = txt or ""
        if name == "conclusion_reason":
            body = RECOMMEND_WORD.sub("", body)
        if NUM.search(body) or DECISION_WORDS.search(RECOMMEND_WORD.sub("", body) if name == "conclusion_reason" else body):
            bad_text.add(name)
    if bad_text:
        retry.append("V3")
    # V4: 꼬리 문항에 대한 정답 판단이 없다
    for name, it in [(f"{s}.{i}", it) for s in ("tech_strengths", "tech_weaknesses") for i, it in enumerate(getattr(j, s))]:
        if any(r.id in tails for r in it.refs) and CORRECT_WORDS.search(it.text):
            bad_text.add(name)
            retry.append("V4")
    # V6: 금지어·감정 낱말
    for name, txt in _texts(j) + [(f"followup.{i}", q) for i, q in enumerate(j.followup_questions)]:
        if any(w and w.lower() in (txt or "").lower() for w in ctx["forbid"]) or EMOTION_WORDS.search(txt or ""):
            bad_text.add(name)
            retry.append("V6")

    # 재요청이 이미 끝났는데도 남은 위반은 그 칸을 버린다(항목이면 항목을, 총평이면 비운다)
    if retried:
        retry = [r for r in retry if r == "V5/V7"]
    if bad_text and retried:
        for sec in ("tech_strengths", "tech_weaknesses", "nontech"):
            kept = []
            for i, it in enumerate(getattr(j, sec)):
                if f"{sec}.{i}" in bad_text:
                    drop(sec, i, "V3/V4/V6:after_retry")
                else:
                    kept.append(it)
            setattr(j, sec, kept)
        j.contradictions = [t for i, t in enumerate(j.contradictions) if f"contradictions.{i}" not in bad_text]
        if "overall" in bad_text:
            j.overall = ""
        if "conclusion_reason" in bad_text:
            forced_hold = "결론 이유에 사용할 수 없는 표현"
        j.followup_questions = [q for i, q in enumerate(j.followup_questions) if f"followup.{i}" not in bad_text]
        retry = []

    # V5: 결론 근거 2개 이상, 추천 ← 강점·"드러남", 비추천 ← 약점·"근거 없음"
    concl = j.conclusion
    if concl is not None:
        why = None
        lo, hi = settings()["s3"]["followup_questions"]
        if len({(r.src, r.id) for r in j.conclusion_refs if r.id in ok_ids.get(r.src, set())}) < settings()["s3"]["min_conclusion_refs"]:
            why = "근거 2개 미만"
        elif concl == "recommend" and not (j.tech_strengths and (not j.nontech or any(n.label == "드러남" for n in j.nontech))):
            why = "추천의 근거(강점·드러남) 부족"
        elif concl == "not_recommend" and not (j.tech_weaknesses or any(n.label == "근거 없음" for n in j.nontech)):
            why = "비추천의 근거(약점·근거 없음) 부족"
        # V7: 추가 면접이면 확인 질문 2~3개
        elif concl == "extra_interview" and not lo <= len(j.followup_questions) <= hi:
            why = "추가 면접의 확인 질문이 2~3개가 아님"
        if why:
            if retried:
                forced_hold = forced_hold or why
            else:
                retry.append("V5/V7")
    # V10: 추천이면 gate_pass. 재요청 없이 자동 보류
    gate_fail = concl == "recommend" and not ctx["gate_pass"]
    if gate_fail:
        forced_hold = "점수 기준 미충족"
        retry = [r for r in retry if r != "V5/V7"]

    auto_hold = forced_hold is not None
    if auto_hold:
        j.conclusion = None
    if not j.tech_strengths and not j.tech_weaknesses:                         # S3-31: 항목이 모두 비면 결론은 NULL
        j.conclusion, auto_hold, forced_hold = None, False, None
    return j, {"retry": sorted(set(retry)), "dropped": dropped, "auto_hold": auto_hold, "hold_reason": forced_hold}

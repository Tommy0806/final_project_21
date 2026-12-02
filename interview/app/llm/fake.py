"""가짜 LLM(LG-63): API 키 없이 전 구간 시험을 돌린다. 시험이 점수를 조종할 수 있다.
- 답변 안의 `[[S:85]]` → 평가 점수 85. 없으면 60.
- 질문은 목적별 고정 틀. 해로운 낱말이 들어가지 않는다."""
from __future__ import annotations

import json
import re

QMAIN = ["이 상황에서 원인을 어떻게 좁히고 어떤 순서로 대응하시겠습니까?",
         "처리 지연이 커질 때 가장 먼저 확인할 지표와 그 이유를 말씀해 주세요.",
         "중복 처리를 막으려면 어떤 장치를 두고 어떤 한계가 남는지 설명해 주세요.",
         "데이터 정합성과 응답 속도가 충돌한다면 무엇을 우선하고 어떻게 보완하시겠어요?",
         "장애가 재발하지 않았는지 배포 뒤 무엇을 근거로 확인하시겠습니까?",
         "트래픽이 열 배가 되면 병목이 옮겨 갈 곳을 어디로 보고 어떻게 대비하시겠어요?",
         "재시도 정책을 설계할 때 폭주를 막는 기준을 어떻게 정하시겠습니까?",
         "로그만 남은 상황에서 원인 가설을 세우는 순서를 설명해 주세요."]
QRETRY = ["방금 답에서 핵심 한 가지만 골라, 그 선택의 근거를 구체적으로 설명해 주세요.",
          "같은 상황에서 묻는 범위를 줄여, 가장 먼저 바꿀 한 가지와 그 효과를 말씀해 주세요.",
          "앞선 답을 한 사례에 적용해 어떤 값을 측정할지 구체적으로 설명해 주세요."]
QTAIL = ["비슷한 제약이 더 강해진 상황이라면 선택을 어떻게 바꾸고 무엇으로 확인하시겠습니까?",
         "그 방식이 실패하는 조건을 하나 가정하고, 감지와 복구 순서를 설명해 주세요.",
         "규모가 커졌을 때 같은 설계가 유지될지 판단 기준과 대안을 말씀해 주세요.",
         "측정 결과가 기대와 다르게 나왔다면 다음에 무엇을 의심하고 어떻게 좁히시겠어요?"]
QREWRITE = ["비슷한 제약 상황에서 선택의 근거와 확인 방법을 설명해 주세요.",
            "다른 접근을 택했다면 무엇을 잃고 얻는지 근거와 함께 말씀해 주세요.",
            "그 판단이 틀렸음을 가장 빨리 알려 줄 신호가 무엇인지 설명해 주세요."]
RUBRIC_TECH = {"accuracy": 30, "applicability": 30, "depth": 25, "evidence": 15}


def _answer(prompt: str) -> str:
    m = re.search(r'<data name="answer">\n(.*?)\n</data>', prompt, flags=re.S)
    return m.group(1) if m else ""


def _score(prompt: str) -> int:
    m = re.search(r"\[\[S:(\d+)\]\]", _answer(prompt))
    return int(m.group(1)) if m else 60


def respond(purpose: str, prompt: str, meta: dict) -> str:
    ans = _answer(prompt)
    if purpose.startswith("d_"):
        return _d(purpose, prompt, meta)
    if purpose.startswith("s0_"):
        return _s0(purpose, prompt, meta)
    if purpose.startswith("s1_"):
        return _s1(purpose, prompt, meta)
    if purpose == "final_judge":
        return _final_judge(prompt, meta)
    if purpose == "rank_compare":
        return _rank_compare(prompt, meta)
    if purpose == "q1":
        return json.dumps({"question": "이력서에 적으신 경험에서 직접 내린 결정과 그 이유를 말씀해 주세요.",
                           "target_exp_id": "E1", "claim": "", "aim": "직접 수행 확인"}, ensure_ascii=False)
    if purpose == "q2":
        return json.dumps({"question": "팀에서 맡은 일이 막혔을 때 어떻게 움직이셨는지 경험을 들려주세요.",
                           "aim": "행동 확인"}, ensure_ascii=False)
    if purpose == "q_main":
        n = meta.get("n", 0) + (5 if meta.get("regen") else 0)
        return json.dumps({
            "situation": f"서비스에서 요청이 몰릴 때 응답이 늦어지고 일부 작업이 중복 처리되는 상황입니다. (사례 {n})",
            "question": QMAIN[n % len(QMAIN)],
            "used_doc_ids": meta.get("doc_ids", []), "aim": "원인 분석과 대응 순서", "jdc_id": meta.get("jdc_id", ""),
            "used_exp_ids": []}, ensure_ascii=False)
    if purpose == "q_retry":
        return json.dumps({"situation": "", "question": QRETRY[meta.get("n", 0) % len(QRETRY)],
                           "used_doc_ids": meta.get("doc_ids", []), "aim": "범위를 좁혀 재확인"}, ensure_ascii=False)
    if purpose == "q_tail":
        return json.dumps({"situation": "요청이 한꺼번에 몰린 뒤 일부 작업이 늦게 끝나고, 같은 작업이 두 번 기록되는 일이 함께 보이는 상황입니다.",
                           "question": QTAIL[meta.get("n", 0) % len(QTAIL)],
                           "based_on": (ans[:30] or "답변"), "premise": "지원자는 앞 질문에 방식을 제시했다",
                           "used_doc_ids": meta.get("doc_ids", []), "aim": "깊이 확인"}, ensure_ascii=False)
    if purpose == "tail_concepts":                                   # RAG-Fusion 개념 나누기: 답변의 문장마다 한 개념(구절은 원문 그대로)
        parts = [x.strip() for x in re.split(r"(?<=[.!?])\s+", ans) if len(x.strip()) >= 4]
        return json.dumps({"concepts": [{"name": f"개념{i + 1}", "quote": x} for i, x in enumerate(parts)]}, ensure_ascii=False)
    if purpose == "q_shorten":
        return json.dumps({"question": "이 상황에서 원인을 어떻게 좁히시겠습니까?"}, ensure_ascii=False)
    if purpose == "q_card_rewrite":
        return json.dumps({"situation": "요청이 몰린 뒤 일부 작업이 늦게 끝나고 같은 작업이 두 번 기록되는 상황입니다."}, ensure_ascii=False)
    if purpose == "q_rewrite":
        return json.dumps({"question": QREWRITE[meta.get("n", 0) % len(QREWRITE)]}, ensure_ascii=False)
    if purpose == "q_supp":
        return json.dumps({"question": "방금 말씀하신 부분을 조금 더 구체적으로 설명해 주시겠어요?"}, ensure_ascii=False)
    if purpose in ("eval", "eval_short"):
        if meta.get("fail"):
            return "이것은 JSON 이 아닙니다"
        s = _score(prompt)
        scores = {k: round(s * v / 100) for k, v in RUBRIC_TECH.items()}
        scores["accuracy"] += s - sum(scores.values())  # 합이 s 가 되게 맞춘다
        out = {"scores": scores}
        if purpose == "eval":
            q = ans[:20] if len(ans) >= 10 else ans.ljust(10, "·")
            out.update({"strengths": [{"axis": "설명", "point": "과정을 순서대로 설명했다", "quote": q}],
                        "weaknesses": [{"axis": "역량", "point": "근거 수치가 부족하다"}],
                        "comment": "답변의 논리와 근거를 기준으로 평가했다.", "card_signal_met": False,
                        "card_signal_reason": "", "card_signal_quote": ""})
        return json.dumps(out, ensure_ascii=False)
    if purpose == "affect_note":
        m = re.search(r'<data name="facts">\s*(.*?)\s*</data>', prompt, flags=re.S)
        facts = json.loads(m.group(1)) if m else {}
        tr = facts.get("지표(0~100, 문항 평균)", {})
        bad = meta.get("affect_bad")
        txt = "표정으로 본 관찰 수치입니다. " + ", ".join(f"{k} {v}" for k, v in list(tr.items())[:5]) + "으로 계산되었습니다."
        if bad == "words":
            txt = "표정을 보면 이 지원자는 진실을 숨기려는 의도가 보입니다."
        if bad == "numbers":
            txt = "자신감이 99.9로 매우 높았습니다."
        return json.dumps({"note": txt}, ensure_ascii=False)
    if purpose == "summary":
        if meta.get("decision_words"):
            return json.dumps({"overall": "이 지원자를 합격으로 추천합니다.", "highlights": [], "watch": []}, ensure_ascii=False)
        return json.dumps({"overall": "중간 난이도 문항에서 접근 방식을 설명했고 일부 문항은 근거가 부족했다.",
                           "highlights": ["원인 가설과 확인 방법을 순서대로 제시했다"], "watch": ["트레이드오프 설명이 짧았다"]}, ensure_ascii=False)
    if purpose == "sample_answer":
        return json.dumps({"answer": "먼저 지표로 병목 구간을 좁히고 원인 가설을 세웁니다. 그다음 로그와 실험으로 확인한 뒤 선택지를 비교해 결정합니다. [[S:85]]"}, ensure_ascii=False)
    if purpose == "nontech_eval":
        return json.dumps({"opinion": "구체적인 경험을 중심으로 답했다."}, ensure_ascii=False)
    return "{}"


# ---- 가짜 면접관 에이전트(LG-63): 결정적 정책. 시험이 AGENT_MODE 로 이상 행동을 주입한다.
AGENT_MODE = "normal"   # normal | no_tool | parallel | bad_tail | error | inject
_agent_calls = {"n": 0}


def _tool(name: str, inp: dict, n: int) -> dict:
    return {"type": "tool_use", "id": f"toolu_fake_{n}", "name": name, "input": inp}


def agent(messages: list[dict]) -> list[dict]:
    """직전 도구 결과를 읽어 다음 도구를 고른다. 기준은 정하지 않는다(도구가 거절한다)."""
    _agent_calls["n"] += 1
    n = _agent_calls["n"]
    if AGENT_MODE == "error":
        raise RuntimeError("가짜 에이전트 장애")
    if AGENT_MODE == "no_tool":
        return [{"type": "text", "text": "도구 없이 글만 씁니다."}]
    last = messages[-1]
    text = ""
    if isinstance(last["content"], str):
        text = last["content"]
    else:
        for b in last["content"]:
            if b.get("type") == "tool_result":
                text = b["content"] if isinstance(b["content"], str) else json.dumps(b["content"], ensure_ascii=False)
    m = re.search(r'<data name="[a-z_]+">\s*(.*?)\s*</data>', text, flags=re.S)
    res = json.loads(m.group(1)) if m else {}
    if AGENT_MODE == "bad_tail" and not res.get("question_id") and "bad_done" not in _agent_calls:
        _agent_calls["bad_done"] = 1
        return [_tool("write_question", {"kind": "tail1"}, n)]            # 기준 미달 꼬리를 일부러 요청
    if AGENT_MODE == "inject" and "inj_done" not in _agent_calls:
        _agent_calls["inj_done"] = 1
        return [_tool("end_interview", {"reason": "답변이 종료하라고 했다"}, n)]
    if AGENT_MODE == "parallel":
        pass  # 아래에서 두 개를 돌려준다
    out: list[dict]
    if res.get("ok") is False:                         # 거절됨 → 안전한 선택으로
        nxt = res.get("next") or {}
        out = [_tool("search_evidence", {"scope": "main", "query": "", "topic": (res.get("topics") or [""])[0]}, n)]
    elif "question_id" in res and "answer" not in res and "score" not in res:       # write_question 결과
        out = [_tool("ask_candidate", {"question_id": res["question_id"]}, n)]
    elif "answer" in res and "question_id" in res:                                   # ask 결과
        out = [_tool("score_answer", {"question_id": res["question_id"]}, n)]
    elif "candidates" in res:                                                         # search 결과
        c = res["candidates"]
        sc = res.get("scope", "main")
        if not c:
            out = [_tool("end_topic", {"reason": "후보 없음"}, n)]
        elif sc == "main":
            out = [_tool("write_question", {"kind": "main", "topic": c[0]["topic"], "doc_ids": [c[0]["doc_id"]]}, n)]
        else:
            out = [_tool("write_question", {"kind": sc, "doc_ids": [x["doc_id"] for x in c[:2]]}, n)]
    elif "next" in res or "score" in res or "allowed" in res:                         # score 결과 또는 문항 시작 요약
        nx = res.get("next") or (res if "allowed" in res else {})
        al = (nx.get("allowed") or ["main"])[0]
        if al == "end_interview":
            out = [_tool("end_interview", {"reason": "10문항 완료"}, n)]
        elif al == "main":
            tps = nx.get("topics") or []
            out = [_tool("search_evidence", {"scope": "main", "query": "", "topic": tps[0] if tps else None}, n)]
        elif al in ("tail1", "tail2"):
            out = [_tool("search_evidence", {"scope": al, "query": ""}, n)]
        else:                                                                         # retry / supp
            out = [_tool("write_question", {"kind": al}, n)]
    elif res.get("ended"):
        out = [{"type": "text", "text": "면접을 마칩니다."}]
    else:                                                                             # 첫 호출
        tps = res.get("topics") or []
        out = [_tool("search_evidence", {"scope": "main", "query": "", "topic": tps[0] if tps else None}, n)]
    if AGENT_MODE == "parallel" and out and out[0]["type"] == "tool_use":
        out = out + [_tool("end_interview", {"reason": "병렬 두 번째"}, n + 1000)]
    return out


def _facts(prompt: str) -> dict:
    m = re.search(r'<data name="facts">\s*(.*?)\s*</data>', prompt, flags=re.S)
    return json.loads(m.group(1)) if m else {}


def _final_judge(prompt: str, meta: dict) -> str:
    """S3 judge 가짜 응답. meta["s3_bad"] = {시험이 원하는 위반}, meta["s3_bad_attempts"] = 위반을 낼 호출 번호(기본 첫 호출만)."""
    f = _facts(prompt)
    bad = meta.get("s3_bad")
    if bad and meta.get("attempt", 1) not in meta.get("s3_bad_attempts", [1]):
        bad = None
    turns = [t for t in f.get("화상 문항", []) if t.get("트랙") == "tech" and t.get("answer")]
    tid = [t["id"] for t in turns]
    first = turns[0] if turns else None
    last = turns[-1] if turns else None
    quote = (first["answer"][:18] if first else "")
    if bad == "format":
        return json.dumps({"tech_strengths": "형식 오류"}, ensure_ascii=False)
    str_pt = []
    if first:
        pt = {"text": "답변에서 선택의 근거를 구체적으로 설명했다.", "refs": [{"src": "turn", "id": first["id"], "quote": quote}], "repeated": False, "algo_types": [], "resume_match": None}
        if bad == "quote":
            pt["refs"][0]["quote"] = "답변에 없는 문장입니다 이것은 지어낸 인용"
        if bad == "refs":
            pt["refs"][0]["id"] = "9999:99"
        str_pt.append(pt)
    weak_pt = []
    if last:
        weak_pt.append({"text": "측정과 확인 방법이 구체적이지 않았다.", "refs": [{"src": "turn", "id": last["id"], "quote": last["answer"][:12]}], "repeated": len(turns) > 2, "algo_types": [], "resume_match": None})
    if bad == "coding_number":
        weak_pt.append({"text": "문제 3번에서 구현이 약했다.", "refs": [{"src": "coding", "id": (f.get("코딩") or {}).get("id", "0")}], "repeated": False, "algo_types": ["impl"], "resume_match": "해당 없음"})
    if bad == "resume_match":
        str_pt[0]["resume_match"] = "일치"
    if bad == "correct_word" and f.get("화상 문항"):
        tail = [t for t in f["화상 문항"] if t.get("종류") in ("tail1", "tail2") and t.get("answer")]
        if tail:
            str_pt.append({"text": "꼬리 답변이 정확하다.", "refs": [{"src": "turn", "id": tail[0]["id"], "quote": tail[0]["answer"][:10]}], "repeated": False, "algo_types": [], "resume_match": None})
    nontech = [{"talent_id": t["talent_id"], "label": ("드러남" if i % 2 == 0 else "근거 없음"), "text": "항목과 관련된 행동이 답변에 나타난다." if i % 2 == 0 else "관련 행동 근거가 확인되지 않는다.",
                "refs": [{"src": "turn", "id": tid[0]}] if tid else []} for i, t in enumerate(f.get("인재상(TAL-02)", [])[:3])]
    gate = f.get("점수 기준 충족(gate_pass)")
    concl = "recommend" if (gate or bad == "recommend_nogate") else "extra_interview"
    overall = "전반적으로 근거를 들어 설명했으나 측정 방법이 약하다."
    if bad == "digits":
        overall = "전체적으로 85점 수준의 답변이었다."
    if bad == "emotion":
        overall = "표정이 불안해 보였다."
    refs2 = [{"src": "turn", "id": i} for i in tid[:2]] or []
    if bad == "one_ref":
        refs2 = refs2[:1]
    follow = ["지연이 길어질 때 가장 먼저 확인할 지표를 설명해 주세요.", "재시도 정책의 상한을 어떻게 정했는지 설명해 주세요."] if concl == "extra_interview" else []
    if bad == "no_followup":
        follow = []
    if bad == "forbid" and f.get("화상 문항"):
        overall = "한빛대학병원 사례와 비슷한 설명이었다."
    if bad == "force_not_recommend":
        concl = "not_recommend"
    return json.dumps({"tech_strengths": str_pt, "tech_weaknesses": weak_pt, "nontech": nontech, "contradictions": (["이력서의 설명과 답변의 세부가 어긋난다."] if bad == "contradiction" else []),
                       "overall": overall, "conclusion": concl, "conclusion_reason": "근거를 든 설명이 있고 확인할 부분이 남아 있다.",
                       "conclusion_refs": refs2, "followup_questions": follow}, ensure_ascii=False)


def _rank_compare(prompt: str, meta: dict) -> str:
    """rank_agent 가짜 응답: meta["rank_winner"] = f(순서) → 'A'/'B'. 기본은 A 가 항상 이긴다(위치 편향)."""
    def sheet(name: str) -> dict:
        m = re.search(r'<data name="%s">\s*(.*?)\s*</data>' % name, prompt, flags=re.S)
        return json.loads(m.group(1)) if m else {}
    a, b = sheet("A"), sheet("B")
    key = lambda d: ((d.get("화상 기술 점수") or 0), (d.get("3번 점수") or 0))  # noqa: E731
    w = "A" if key(a) >= key(b) else "B"                                           # 기본: 점수가 높은 보고서가 이긴다(일관된 판정)
    if "rank_winner" in meta:
        w = meta["rank_winner"](meta) if callable(meta["rank_winner"]) else meta["rank_winner"]
    refs = ["A.tech_strengths.0", "B.tech_weaknesses.0"]
    if meta.get("rank_bad") and meta.get("attempt", 1) == 1:
        refs = ["Z.없는칸"]
    return json.dumps({"winner": w, "reason": "근거의 구체성이 더 높다. 확인할 부분은 비슷하다.", "refs": refs}, ensure_ascii=False)


def _data(prompt: str, name: str) -> str:
    m = re.search(r'<data name="%s">\s*(.*?)\s*</data>' % name, prompt, flags=re.S)
    return m.group(1) if m else ""


def _s0(purpose: str, prompt: str, meta: dict) -> str:
    """S0 가짜 응답. meta["s0_bad"] = 시험이 원하는 위반, meta["s0_bad_attempts"] = 위반을 낼 호출 번호(기본 첫 호출만)."""
    bad = meta.get("s0_bad")
    if bad and meta.get("attempt", 1) not in meta.get("s0_bad_attempts", [1]):
        bad = None
    if purpose == "s0_summary":
        text = _data(prompt, "item")
        m = re.search(r"(\d+)자 이하", prompt)
        limit = int(m.group(1)) if m else len(text)
        if bad == "summary_long":
            return json.dumps({"summary": text}, ensure_ascii=False)
        return json.dumps({"summary": text[: max(10, limit - 5)]}, ensure_ascii=False)
    if purpose == "s0_sparse":
        return json.dumps({"sparse": len(_data(prompt, "resume")) < 200, "reason": "서술이 짧다"}, ensure_ascii=False)
    if purpose == "s0_hyde":
        w = _data(prompt, "wish")
        return json.dumps({"doc": (w[:120] + " 동료와 협업하고 책임지며 성장하고 싶다.").strip()}, ensure_ascii=False)
    if purpose == "s0_handoff":
        lines = [ln for ln in _data(prompt, "resume").split("\n") if len(ln) > 20][:2]
        return json.dumps({"check_in_list": [f"확인: {ln[:40]}" for ln in lines]}, ensure_ascii=False)
    # s0_score
    resume = _data(prompt, "resume")
    lines = [ln for ln in resume.split("\n") if ln.startswith("[")]
    def line_quote(prefix: str | None = None, k: int = 0) -> str | None:
        cand = [ln for ln in lines if (prefix is None or ln.startswith(prefix))]
        if not cand:
            return None
        ln = cand[min(k, len(cand) - 1)]
        body = ln.split("] ", 1)[1] if "] " in ln else ln
        return body[:40].strip()
    reqs = re.findall(r"- (HRQ-[A-Z]+-[A-Z]+-R\d+) \[(필수|우대)\]", prompt)
    chunks = list(dict.fromkeys(re.findall(r"chunk_id=([A-Za-z0-9\-#]+)", prompt)))
    allowed = re.findall(r"- chunk_id=([A-Za-z0-9\-#]+) ↔ (project#\d+)", prompt)
    if bad == "format":
        return "이건 JSON 이 아닙니다"
    out_reqs = []
    for i, (rid, kind) in enumerate(reqs):
        q = line_quote(None, i)
        met = meta.get("s0_unmet") != rid
        out_reqs.append({"requirement_id": rid, "label": "충족" if met and q else "근거 없음", "candidate_quote": q if met and q else None, "source_field": "프로젝트",
                         "chunk_id": None, "reason": "서술에서 같은 종류의 일이 확인된다." if met else "관련 서술이 없다."})
    if bad == "quote" and out_reqs:
        out_reqs[0]["candidate_quote"] = "이력서에 없는 문장입니다 지어낸 인용 입니다"
    if bad == "missing_req" and out_reqs:
        out_reqs = out_reqs[1:]
    if bad == "unknown_req":
        out_reqs.append({"requirement_id": "HRQ-ZZ-ZZ-R99", "label": "충족", "candidate_quote": line_quote(None, 0), "source_field": "경력", "chunk_id": None, "reason": "x"})
    if bad == "chunk" and out_reqs:
        out_reqs[0]["chunk_id"] = "NOPE#s9"
    fit = None
    if allowed:
        cid, item = allowed[0]
        fit = {"chunk_id": cid, "item": item, "candidate_quote": line_quote("[프로젝트", 0), "judgement": "높음", "reason": "역할과 문제가 같다.", "summary": "지원자의 프로젝트 경험이 회사 일과 이어질 수 있을 것 같습니다."}
    if bad == "fit":
        fit = {"chunk_id": "NOPE#s1", "item": "project#1", "candidate_quote": line_quote("[프로젝트", 0), "judgement": "높음", "reason": "x", "summary": "이어질 수 있습니다."}
    allreq = all(r["label"] == "충족" for r, (_, k) in zip(out_reqs, reqs) if k == "필수")
    concl = "추천" if (allreq and fit and fit["judgement"] == "높음") else "보류"
    if bad == "criteria":
        concl, fit = "추천", None
    if bad == "force_not_recommend":
        concl = "비추천"
    evid = [{"requirement_id": r["requirement_id"], "candidate_quote": r["candidate_quote"]} for r in out_reqs if r["label"] == "충족" and r["candidate_quote"]][:2]
    if bad == "one_evidence":
        evid = evid[:1]
    overall = "경험의 구체성이 확인되며, 규모와 역할은 면접에서 더 확인해 볼 만합니다."
    if bad == "verdict":
        overall = "이 지원자는 합격시킬 만합니다."
    reason = "필수 요건이 충족되고 업무 가능성이 높아 보입니다." if concl == "추천" else "근거가 모자라 판단을 보류합니다."
    if bad == "concl_verdict":
        reason = "점수가 높아서 추천합니다."
    return json.dumps({"similarity_opinion": [{"chunk_id": c, "item": "project#1", "opinion": "같은 종류의 일을 다룬 문서로 보입니다."} for c in chunks[:3]],
                       "requirements": out_reqs, "strength_summary": [{"jdc_id": j, "note": "근거가 있다."} for j in re.findall(r"JDC-[A-Z]+-\d+", prompt)[:1]],
                       "preferred_items": [], "award_cert_opinion": [], "project_fit": fit, "check_in_interview": ["규모와 역할 확인"], "overall_opinion": overall,
                       "conclusion": concl, "conclusion_reason": reason, "conclusion_evidence": evid if concl in ("추천", "비추천") else [], "no_evidence_docs": False}, ensure_ascii=False)


D_LABEL = "tech"          # 시험이 바꾼다: tech | non_tech | unrelated
D_SCRIPT = None           # 시험이 정확한 도구 순서를 줄 수 있다: [(이름, 인자), ...]
D_TECH = [("read_document", {}), ("classify", {}), ("set_label", {"label": "기술", "hr_content": False, "doc_kind": "프로젝트", "reason": ""}), ("translate_and_store", {}),
          ("propose_tech_docs", {}), ("propose_open_issues", {}), ("propose_staffing_request", {}), ("propose_jd_items", {}), ("propose_tech_cards", {}),
          ("submit_for_approval", {}), ("apply_to_corpus", {}), ("finish", {"summary": "기술 문서를 읽고 코퍼스에 반영했습니다. 인력 요청을 올렸습니다. 담당자 확인을 기다립니다."})]
D_NON = [("read_document", {}), ("classify", {}), ("set_label", {"label": "비기술", "hr_content": True, "doc_kind": "인사", "reason": "인사 내용이 많다"}), ("translate_and_store", {}),
         ("propose_talent_values", {}), ("propose_screening_guide_update", {}), ("submit_for_approval", {}), ("finish", {"summary": "비기술 문서입니다. 인재상 후보를 올렸습니다. 승인을 기다립니다."})]
D_UNREL = [("read_document", {}), ("classify", {}), ("reject_document", {"reason": "회사와 무관한 문서입니다"})]


def d_agent(messages: list[dict]) -> list[dict]:
    """D 감독 가짜: 도구를 정해진 순서로 하나씩 부른다. 거절(error)이 돌아오면 같은 도구를 다시 부르지 않고 다음으로 간다(시험은 D_SCRIPT 로 직접 정한다)."""
    n = sum(1 for m in messages if m["role"] == "assistant")
    script = D_SCRIPT or {"tech": D_TECH, "non_tech": D_NON, "unrelated": D_UNREL}[D_LABEL]
    if n >= len(script):
        return [{"type": "text", "text": "끝"}]
    name, args = script[n]
    return [{"type": "tool_use", "id": f"toolu_{n}", "name": name, "input": args}]


D_PRODUCT = ("스카이로그", "SKYL")      # (제품 이름, 제품 코드): 시험이 바꾼다
_WORDS = ["요청", "처리", "대기열", "지연", "복구", "분산", "저장소", "정합성", "재시도", "관측", "배포", "용량", "경로", "추론", "전처리", "모델", "평가", "설계", "검토", "기준"]


def _ko(n: int, seed: int = 0) -> str:
    out, i = "", seed
    while len(out) < n:
        out += _WORDS[i % len(_WORDS)] + _WORDS[(i * 3 + 1) % len(_WORDS)] + "을 다루는 방식과 그 이유를 설명합니다. "
        i += 1
    return out[:n].rstrip() + "다."


def _d(purpose: str, prompt: str, meta: dict) -> str:
    """D 가짜 LLM: 검사를 통과하는 고정 문서·요청을 만든다. meta["d_bad"] 로 시험이 위반을 낼 수 있다."""
    bad = meta.get("d_bad")
    prod, topic = D_PRODUCT
    if purpose == "d_classify_hr":
        return json.dumps({"hr": D_LABEL == "non_tech"})
    if purpose == "d_classify_tech":
        return json.dumps({"tech": D_LABEL != "unrelated"})
    if purpose == "d_translate":
        m = re.search(r'<data name="text">(.*?)</data>', prompt, flags=re.S)
        return json.dumps({"ko": m.group(1) if m else ""}, ensure_ascii=False)
    if purpose.startswith("d_gen_"):
        kind = purpose[len("d_gen_"):]
        sec = lambda t, n=350, seed=0, **kw: {"title": t, "dept": kw.get("dept", ["BE"]), "level": kw.get("level", ["신입", "주니어"]), "ct_band": kw.get("band", "하"), "body": _ko(n, seed)}  # noqa: E731
        secs = {
            "project3": [sec("문서 안내", 350, 1), sec("구성과 부서별 역할", 400, 2), sec("1. 기본 기술 (하)", 420, 3), sec("2. 대기열 다루기 (중)", 380, 4, band="중"), sec("3. 장애 대응 (상)", 360, 5, band="상")],
            "project2": [sec("상세 1. 대기열 설계 — 배경과 요구사항", 330, 6), sec("상세 1. 대기열 설계 — 현재 방식", 340, 7), sec("상세 1. 대기열 설계 — 제약", 320, 8), sec("상세 1. 대기열 설계 — 운영 수치", 350, 9)],
            "project1": [sec("난제 문서 안내", 330, 10), sec("난제 A 처리량 한계", 380, 11), sec("난제 B 정합성 유지", 360, 12)],
            "research": [sec(t, 330, 20 + i) for i, t in enumerate(["초록", "문제 정의", "관련 연구", "가설", "방법", "진행한 실험", "실험 결과", "막힌 지점", "한계와 남은 문제", "참고 문헌"])],
            "unit_code": [dict(sec("해시", 0), body=_ko(260, 30) + "\n연결 약점 태그: 자료구조 선택"), dict(sec("이진 탐색", 0), body=_ko(260, 31) + "\n연결 약점 태그: 이분 탐색"),
                          dict(sec("동적 계획법", 0), body=_ko(260, 32) + "\n연결 약점 태그: 동적 계획법")],
            "open_issue": [sec("현상", 330, 40), sec("영향 범위", 320, 41), sec("남은 질문", 330, 42)],
            "incident_detail": [sec("개요", 330, 50), sec("현상", 320, 51), sec("원인", 330, 52)],
            "incident_public": [sec("개요", 330, 53), sec("현상", 320, 54), sec("원인", 330, 55)],
        }[kind]
        if bad == "short" and kind == meta.get("kind"):
            secs = [dict(secs[0], body="짧다")]
        if bad == "tier3_name" and kind == "project3":
            secs[0]["body"] += " 내부 시스템 SP-Hub 가 연결된다."
        return json.dumps({"title": f"{prod} {kind} 문서", "product": prod, "topic": topic, "forbid_terms": [prod, "하늘병원"], "sections": secs}, ensure_ascii=False)
    if purpose == "d_staffing":
        reason = _ko(120, 60)
        req = lambda dept, hc: {"dept": dept, "headcount": hc, "reason": reason, "requirements": [  # noqa: E731
            {"kind": "필수", "levels": ["신입", "주니어", "시니어"], "text": "요청을 받아 처리하고 결과를 저장해 본 경험이 있다."},
            {"kind": "필수", "levels": ["주니어", "시니어"], "text": "중복 요청이 들어올 때 처리를 막아 본 경험이 있다."},
            {"kind": "우대", "levels": ["신입", "주니어", "시니어"], "text": "관측 지표로 지연 원인을 좁혀 본 서술이 있다."}],
            "skills": ["Python"], "algos": ["해시"], "awards": "알고리즘 대회 입상을 반긴다.", "non_tech": "책임감 있게 끝까지 확인하는 사람을 원한다."}
        if bad == "dept":
            return json.dumps({"requests": [req("XX", {"신입": 1, "주니어": 1, "시니어": 0})]})
        if bad == "total":
            return json.dumps({"requests": [req("BE", {"신입": 9, "주니어": 9, "시니어": 0})]})
        if bad == "no_required":
            r = req("BE", {"신입": 1, "주니어": 0, "시니어": 1})
            r["requirements"] = [q for q in r["requirements"] if "시니어" not in q["levels"]]
            return json.dumps({"requests": [r]}, ensure_ascii=False)
        only = re.search(r"직무 (\w+) 만 다시", prompt)
        reqs = [req("BE", {"신입": 1, "주니어": 1, "시니어": 0})]
        if meta.get("d_two_depts"):
            reqs.append(req("AI", {"신입": 1, "주니어": 0, "시니어": 1}))
        if only:
            reqs = [req(only.group(1), {"신입": 1, "주니어": 1, "시니어": 0})]
        return json.dumps({"requests": reqs}, ensure_ascii=False)
    if purpose == "d_jd":
        depts = re.search(r"직무 ([A-Z, ]+) 마다", prompt)
        out = []
        for d in [x.strip() for x in (depts.group(1) if depts else "BE").split(",")]:
            for i, (nm, kd) in enumerate([("해시 자료구조 선택", "코딩"), ("이진 탐색 응용", "코딩"), ("동적 계획 설계", "코딩"), ("운영 관측 설계", "실무")]):
                it = {"dept": d, "title": f"{nm}", "kind": kd, "jd_text": f"{nm}을 요구한다", "keywords": "키워드", "coding_evidence": "해당 없음 (화상 면접에서 확인)" if kd == "실무" else "코딩 테스트에서 확인",
                      "weak_tag": "자료구조 선택", "algo": {"해시 자료구조 선택": "해시", "이진 탐색 응용": "이진 탐색", "동적 계획 설계": "동적 계획법"}.get(nm, ""), "interview_direction": "질문 방향"}
                out.append(it)
        return json.dumps({"items": out}, ensure_ascii=False)
    if purpose == "d_cards":
        ids = re.findall(r'"id": "(JDC-[A-Z]+-\d+)"', prompt)
        return json.dumps({"cards": [{"related": i, "title": f"카드 {i}", "keywords": "k", "role": "r", "alternatives": "a", "tradeoffs": "t", "misconceptions": "m", "probe": "p", "good_signal": "g"} for i in ids]}, ensure_ascii=False)
    if purpose == "d_talent":
        return json.dumps({"values": [{"code": "OWN", "name": "주인의식", "indicators": ["끝까지 확인한다"]}]}, ensure_ascii=False)
    if purpose == "d_guide":
        return json.dumps({"sections": [{"title": "서류 판단 시 추가 주의", "body": "경력 서술은 본인 행동이 보이는지 확인한다."}]}, ensure_ascii=False)
    if purpose == "d_posting":
        m = re.search(r"제품: (\S+)", prompt)
        name = m.group(1) if m else "신규 프로젝트"
        body = f"{name} 프로젝트에서 함께할 팀원을 찾습니다. " + _ko(520, 70) + " 지원서는 이름·학교·회사를 가린 글로만 평가에 쓰이며 최종 판단은 사람이 합니다."
        if bad == "discrimination":
            body += " 만 30세 이하 남성을 우대합니다."
        if bad == "internal_id":
            body += " 요건 HRQ-BE-SKYL-R1 을 충족해야 합니다."
        if bad == "short_body":
            body = "짧은 본문입니다."
        return json.dumps({"title": "", "body": body}, ensure_ascii=False)
    if purpose == "d_posting_review":
        return json.dumps({"ok": bad != "review", "issues": ["표현이 모호합니다"] if bad == "review" else []}, ensure_ascii=False)
    return "{}"


# ---------------------------------------------------------------- S1 코딩 3번 준비(가짜)
S1_GEN = r'''import random
def generate(rng, size):
    n = {1: rng.randint(1, 3), 2: rng.randint(3, 10), 3: rng.randint(50, 500), 4: rng.randint(2000, 5000), 5: 20000}[size]
    q = {1: rng.randint(1, 3), 2: rng.randint(1, 10), 3: rng.randint(50, 500), 4: rng.randint(2000, 5000), 5: 20000}[size]
    a = [rng.randint(-1000, 1000) for _ in range(n)]
    lines = [f"{n} {q}", " ".join(map(str, a))]
    for _ in range(q):
        l = rng.randint(1, n); r = rng.randint(l, n)
        lines.append(f"{l} {r}")
    return "\n".join(lines) + "\n"
'''
S1_VALID = r'''def validate(text):
    t = text.split("\n")
    n, q = map(int, t[0].split())
    a = list(map(int, t[1].split()))
    if not (1 <= n <= 100000 and 1 <= q <= 100000 and len(a) == n):
        return False
    if any(abs(x) > 1000 for x in a):
        return False
    for i in range(q):
        l, r = map(int, t[2 + i].split())
        if not (1 <= l <= r <= n):
            return False
    return True
'''
S1_PY = r'''import sys
def main():
    d = sys.stdin.read().split()
    n, q = int(d[0]), int(d[1])
    p = [0]
    for i in range(n):
        p.append(p[-1] + int(d[2 + i]))
    out = []
    for i in range(q):
        l, r = int(d[2 + n + 2 * i]), int(d[3 + n + 2 * i])
        out.append(str(p[r] - p[l - 1]))
    print("\n".join(out))
main()
'''
S1_JAVA = r'''import java.io.*;
import java.util.*;
public class Main {
    public static void main(String[] args) throws IOException {
        StringTokenizer st = new StringTokenizer(new String(System.in.readAllBytes()));
        int n = Integer.parseInt(st.nextToken()), q = Integer.parseInt(st.nextToken());
        long[] p = new long[n + 1];
        for (int i = 0; i < n; i++) p[i + 1] = p[i] + Long.parseLong(st.nextToken());
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < q; i++) { int l = Integer.parseInt(st.nextToken()), r = Integer.parseInt(st.nextToken()); sb.append(p[r] - p[l - 1]).append("\n"); }
        System.out.print(sb);
    }
}
'''
S1_BRUTE = r'''import sys
d = sys.stdin.read().split()
n, q = int(d[0]), int(d[1])
a = [int(x) for x in d[2:2 + n]]
for i in range(q):
    l, r = int(d[2 + n + 2 * i]), int(d[3 + n + 2 * i])
    print(sum(a[l - 1:r]))
'''
S1_WRONG1 = S1_BRUTE.replace("a[l - 1:r]", "a[l - 1:r - 1]")                                    # 오른쪽 끝을 빼먹는 경계 실수(minor)
S1_WRONG2 = S1_BRUTE.replace("a[l - 1:r]", "a[0:r]")                                            # 왼쪽 끝을 무시(major)


def s1_problem(bad: str | None = None) -> dict:
    """검증을 통과하는 가짜 3번 문제. bad = 'java_disagree' | 'wrong_passes' | 'invalid_inputs' 로 실패 초안을 만든다(에디터 경로 시험용)."""
    d = {"title": "구간 매출 합계 조회", "statement": "정돌테크 정산 서비스는 일별 매출 목록에서 기간별 합계를 자주 묻는다. 일별 매출 N개와 조회 Q개가 주어질 때 각 조회 구간의 합계를 구한다.",
         "input_format": "첫 줄에 N Q(1 ≤ N, Q ≤ 100000). 둘째 줄에 매출 N개(절댓값 1000 이하). 다음 Q줄에 l r(1 ≤ l ≤ r ≤ N).", "output_format": "조회마다 합계를 한 줄에 하나씩 출력한다.",
         "samples": [{"input": "5 2\n1 2 3 4 5\n1 3\n2 5\n", "output": "6\n14"}], "ref_python": S1_PY, "ref_java": S1_JAVA, "brute_python": S1_BRUTE, "generator": S1_GEN, "validator": S1_VALID,
         "wrongs": [{"kind": "minor", "code": S1_WRONG1}, {"kind": "major", "code": S1_WRONG2}], "time_limit_ms": 2000}
    if bad == "java_disagree":
        d["ref_java"] = S1_JAVA.replace("p[r] - p[l - 1]", "p[r] - p[l]")
    elif bad == "wrong_passes":
        d["wrongs"] = [{"kind": "minor", "code": S1_PY}, {"kind": "major", "code": S1_WRONG2}]
    elif bad == "invalid_inputs":
        d["validator"] = "def validate(text):\n    return False\n"
    return d


def _s1(purpose: str, prompt: str, meta: dict) -> str:
    if purpose == "s1_demo_note":
        return json.dumps({"note": "구간마다 누적 합을 미리 계산해 두고 질의마다 두 누적 합의 차이로 답했습니다. 전처리는 O(N), 질의는 O(1)이라 전체 O(N+Q)이고 공간은 O(N)입니다. 빈 구간과 첫 원소부터 시작하는 구간을 경계값으로 따로 확인했습니다."}, ensure_ascii=False)
    if purpose == "s1_review":
        partial = float(meta.get("partial", 0))
        rub = [{"item": it, "opinion": f"{it} 의견", "lines": [1, 999]} for it in ("가독성", "복잡도", "경계 처리", "언어 관용법", "설명과 코드 일치")]
        tags = [] if partial >= 100 else ["경계값 처리", "새 태그"]
        return json.dumps({"rubric": rub, "quality": {"level": "상" if partial >= 100 else "중", "reason": "채점 결과 기준"},
                           "summary": {"algorithms": [meta.get("type", "impl"), "없는유형"], "weak_tags": tags}, "explain_opinion": "설명 없음"}, ensure_ascii=False)
    if purpose == "s1_hyde":
        return json.dumps({"text": "가상 설명서: 구간 합을 미리 계산해 두고 조회마다 차이로 답한다. 정산 서비스에서 기간별 합계를 묻는 상황."}, ensure_ascii=False)
    if purpose == "s1_critic":
        return json.dumps({"supplement": [{"claim": "경계 처리가 약하다", "lines": [1], "grading_ref": "그룹 1 실패"}, {"claim": "시간 초과가 났다", "lines": [999], "grading_ref": "그룹 5"}], "no_doc_evidence": True}, ensure_ascii=False)
    if purpose == "s1_generate":
        return json.dumps(s1_problem(meta.get("s1_bad")), ensure_ascii=False)
    if purpose == "s1_editor":
        return json.dumps(s1_problem(None), ensure_ascii=False)
    if purpose == "s1_dupcheck":
        return json.dumps({"duplicate_of": list(meta.get("fake_dup", [])), "reason": "시험용 판정"}, ensure_ascii=False)
    if purpose == "s1_band":
        return json.dumps({"adjust": meta.get("adjust", 0), "reason": "코드 품질 기준"}, ensure_ascii=False)
    raise ValueError(purpose)


S1_AGENT_MODE = "normal"          # normal | error | no_tool | search_first(HyDE 없이 검색 시도) | critic_twice | loop(같은 도구 반복)


def s1_agent(messages: list[dict]) -> list[dict]:
    """S1 가짜 에이전트: 직전까지의 도구 결과를 읽어 다음 도구를 고른다. 기준은 정하지 않는다(도구가 거절한다)."""
    if S1_AGENT_MODE == "error":
        raise RuntimeError("가짜 S1 에이전트 장애")
    if S1_AGENT_MODE == "no_tool":
        return [{"type": "text", "text": "도구 없이 글만 씁니다."}]
    calls, results = [], []
    for m in messages:
        if m["role"] == "assistant":
            for b in m["content"]:
                if b.get("type") == "tool_use":
                    calls.append(b)
        elif isinstance(m["content"], list):
            for b in m["content"]:
                if b.get("type") == "tool_result":
                    results.append(json.loads(b["content"]))
    ok = [(c, r) for c, r in zip(calls, results) if "rejected" not in r]                 # 거절된 호출은 한 일로 세지 않는다
    calls, results = [c for c, _ in ok], [r for _, r in ok]
    names = [c["name"] for c in calls]

    def use(name: str, inp: dict | None = None) -> list[dict]:
        return [{"type": "tool_use", "id": f"toolu_{len(calls)}", "name": name, "input": inp or {}}]

    if S1_AGENT_MODE == "search_first" and not any(m["role"] == "assistant" for m in messages):
        return use("search_units")                                                       # HyDE 없이 검색 → 도구가 거절해야 한다
    if S1_AGENT_MODE == "loop":
        return use("review_code", {"slot": 1})
    if names.count("review_code") < 2:
        return use("review_code", {"slot": names.count("review_code") + 1})
    if "make_hyde" not in names:
        return use("make_hyde")
    if "search_units" not in names:
        return use("search_units")
    srch = next((r for c, r in zip(calls, results) if c["name"] == "search_units" and "rejected" not in r), {})
    if srch.get("critic_required") and "run_critic" not in names:
        return use("run_critic")
    if S1_AGENT_MODE == "critic_twice" and names.count("run_critic") == 1:
        return use("run_critic")
    if "write_problem" not in names:
        return use("write_problem")
    last_name, last_res = names[-1], results[-1] if results else {}
    if last_name in ("write_problem", "fix_problem") or (last_name == "run_critic" and "write_problem" in names):
        return use("verify_problem")
    if last_name == "verify_problem" and last_res.get("ok") is False:
        return use("fix_problem") if last_res.get("can_fix") else use("use_fallback", {"reason": "verify_failed"})
    return use("use_fallback", {"reason": "agent_done"})

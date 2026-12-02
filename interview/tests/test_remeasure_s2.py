"""13단계 재측정 — S2 화상 면접(REMEASURE=1 일 때만, 실제 LLM). 에이전트판과 규칙판을 같은 조건으로 돌린다.
- 지원자 3명(가상 지원자 JSON T01·T02·B07) × 판(에이전트·규칙) × 회차. 답변은 지원자 역할 모델이 질문을 보고 쓴다(수준: T01 좋음 · T02 보통 · B07 약함).
- 설정·프롬프트를 바꾸지 않는다. 결과가 나빠도 그대로 기록한다. 판마다 data/remeasure/s2_<사람>_<판>_<회차>.json 에 남긴다.
- 지원자 역할 답변 호출(purpose=sim_answer)은 면접 호출 수에서 뺀다. 꼬리(tier 1·2) 질문의 답은 사내 모델이 쓴다(기밀이 외부로 나가지 않게)."""
import json
import os
import pathlib
import re
import time

import pytest

from app.graph.runner import S2Runner
from app.llm import router
from conftest import DB, posting_unlocked

pytestmark = pytest.mark.skipif(os.environ.get("REMEASURE") != "1", reason="REMEASURE=1 일 때만(실제 LLM·긴 시간)")
OUT = pathlib.Path(os.environ.get("REMEASURE_OUT") or pathlib.Path(__file__).resolve().parent.parent / "data" / "remeasure")      # 다른 폴더에 남기려면 REMEASURE_OUT
FIX = pathlib.Path(__file__).resolve().parent.parent.parent / "fixtures" / "json"
RUNS = int(os.environ.get("REMEASURE_RUNS", "3"))
PEOPLE = {"T01": "good", "T02": "normal", "B07": "weak"}
FAMILY: dict[str, tuple[str, str]] = {}                                                    # 사람 → (직무, 제품 주제). 비어 있으면 시험 공고(BE·TKT) 그대로
if os.environ.get("REMEASURE_PEOPLE"):                                                     # 예: "N24:good:AI:MED,N25:good:FE:CSB"
    PEOPLE = {}
    for part in os.environ["REMEASURE_PEOPLE"].split(","):
        code, level, *fam = part.split(":")
        PEOPLE[code] = level
        if fam:
            FAMILY[code] = (fam[0], fam[1] if len(fam) > 1 else "TKT")
VERSIONS = tuple(os.environ.get("REMEASURE_VERSIONS", "agent,rule").split(","))
INTERNAL_MODEL = os.environ.get("REMEASURE_INTERNAL_MODEL")                                # 사내 모델 비교(예: qwen3:8b). 측정 중에만 바꾼다
TITLES = {"BE": "백엔드 개발 신입 모집", "AI": "AI 개발 신입 모집", "FE": "프론트엔드 개발 신입 모집", "DATA": "데이터 개발 신입 모집", "EMB": "임베디드 개발 신입 모집"}

# 가상 지원자 프롬프트. v1 = ①~⑦ 측정에 쓴 원래 것(보관, 되돌릴 때 REMEASURE_SIM=v1 또는 미지정).
# 되돌리기: REMEASURE_SIM=v1. v2 = 11-20 계정주 요청: 답변을 7문장 이하로 핵심만 압축(프롬프트로만 제어, 코드로 자르지 않음).
LEVEL_V1 = {
    "good": "실무 경험이 풍부한 지원자입니다. 원인 가설, 확인 방법(지표·로그), 선택지와 트레이드오프, 결정 이유를 구체적으로 말하세요. 5~7문장.",
    "normal": "주니어 지원자입니다. 핵심 방향은 맞게 말하지만 확인 방법이나 수치는 일부만 말하고, 트레이드오프는 짧게 언급하세요. 3~4문장.",
    "weak": "개념을 잘 모르는 지원자입니다. 일반론 위주로 모호하게 말하고, 구체적 방법이나 근거는 거의 없으며 일부는 부정확합니다. 2문장.",
}
SIM_V1 = """당신은 면접을 보는 지원자 역할입니다. {{level}}
아래 면접 질문에 면접 자리에서 말로 답하듯 한국어로 답하세요. 지원자 본인의 이력서 경험을 지어내지 말고, 질문 상황에 맞춰 답하세요.
<data name="question">
{{q}}
</data>
JSON만 출력하세요. {"answer": "<답변>"}"""
LEVEL_V2 = {
    "good": "실무 경험이 풍부한 지원자입니다. 원인 가설, 확인 방법(지표·로그), 선택지와 트레이드오프, 결정 이유를 담되, 가장 중요한 것만 골라 압축해서 말하세요. 5~7문장, 절대 7문장을 넘기지 마세요.",
    "normal": "주니어 지원자입니다. 핵심 방향은 맞게 말하지만 확인 방법이나 수치는 일부만 말하고, 트레이드오프는 짧게 언급하세요. 3~4문장, 4문장을 넘기지 마세요.",
    "weak": "개념을 잘 모르는 지원자입니다. 일반론 위주로 모호하게 말하고, 구체적 방법이나 근거는 거의 없으며 일부는 부정확합니다. 2문장.",
}
SIM_V2 = """당신은 면접을 보는 지원자 역할입니다. {{level}}
아래 면접 질문에 면접 자리에서 말로 답하듯 한국어로 답하세요. 지원자 본인의 이력서 경험을 지어내지 말고, 질문 상황에 맞춰 답하세요.
면접에서 말로 1분 안에 하는 답입니다. 여러 가지를 나열하지 말고 한두 가지 핵심에 집중하세요. 같은 내용을 되풀이하거나 서론·맺음말을 붙이지 마세요. 정해진 문장 수를 꼭 지키세요.
<data name="question">
{{q}}
</data>
JSON만 출력하세요. {"answer": "<답변>"}"""
# v3 = 11-21 v2 결과(8b 꼬리 답이 2~4문장으로 짧아짐)를 보고 아래 한도를 분명히 적음. 위 한도는 v2 와 같다.
LEVEL_V3 = {
    "good": "실무 경험이 풍부한 지원자입니다. 원인 가설, 확인 방법(지표·로그), 선택지와 트레이드오프, 결정 이유를 담되, 중요한 것만 골라 압축해서 말하세요. 반드시 5문장 이상 7문장 이하로 답하세요. 5문장보다 짧아도 안 되고 7문장을 넘겨도 안 됩니다.",
    "normal": "주니어 지원자입니다. 핵심 방향은 맞게 말하지만 확인 방법이나 수치는 일부만 말하고, 트레이드오프는 짧게 언급하세요. 반드시 3문장 이상 4문장 이하로 답하세요.",
    "weak": "개념을 잘 모르는 지원자입니다. 일반론 위주로 모호하게 말하고, 구체적 방법이나 근거는 거의 없으며 일부는 부정확합니다. 2문장.",
}
SIM_V3 = """당신은 면접을 보는 지원자 역할입니다. {{level}}
아래 면접 질문에 면접 자리에서 말로 답하듯 한국어로 답하세요. 지원자 본인의 이력서 경험을 지어내지 말고, 질문 상황에 맞춰 답하세요.
면접에서 말로 1분 안팎에 하는 답입니다. 여러 가지를 길게 나열하지 말고 두세 가지 핵심을 구체적으로 말하세요. 같은 내용을 되풀이하거나 서론·맺음말을 붙이지 마세요. 정해진 문장 수의 아래 한도와 위 한도를 모두 지키세요.
<data name="question">
{{q}}
</data>
JSON만 출력하세요. {"answer": "<답변>"}"""
SIM_VERSION = os.environ.get("REMEASURE_SIM", "v3")                                          # 계정주 11-21: 기본 v3. 원래 것으로 되돌리려면 REMEASURE_SIM=v1
LEVEL, SIM = {"v1": (LEVEL_V1, SIM_V1), "v2": (LEVEL_V2, SIM_V2), "v3": (LEVEL_V3, SIM_V3)}[SIM_VERSION]
_SENT_END = re.compile(r"[.!?。](?=\s|$|[\"'”’)])")


def sentences(text: str) -> int:
    """답변 문장 수(마침표·물음표·느낌표로 센다). 측정 기록용."""
    return len(_SENT_END.findall((text or "").strip())) or (1 if (text or "").strip() else 0)


def seed_person(conn, code: str):
    """시험 지원 건(JP-T-01)에 가상 지원자 JSON 의 이력서를 넣는다. 코딩 결과(시작 난이도 중)·handoff 는 seed_case 값."""
    from conftest import seed_case
    seed_case(conn)
    src = FIX / f"{code}.json"
    if not src.exists():
        src = FIX.parent / "pdf_expected" / f"{code}.json"                                   # JSON 묶음에 없는 직무(임베디드)는 PDF 정답 자료
    d = json.loads(src.read_text(encoding="utf-8"))
    if code in FAMILY:
        fam, topic = FAMILY[code]
        posting_unlocked(conn, "UPDATE job_postings SET job_family=%s, topic=%s, public_title=%s WHERE posting_code='JP-T-01'", (fam, topic, TITLES.get(fam, TITLES["BE"])))   # 시험 준비: 게시한 공고의 직군·제품은 잠긴다(0014)
    conn.execute("UPDATE resumes SET extracted=%s WHERE application_id=%s", (json.dumps({k: v for k, v in d.items() if k != "pii"}, ensure_ascii=False), conn.aid))
    checks = [f"{p['title']}에서 직접 맡은 부분: {p.get('role', '')}" for p in (d.get("projects") or [])[:3]] or ["이력서에 적은 경험에서 직접 맡은 부분"]
    conn.execute("UPDATE handoff SET check_in_list=%s WHERE application_id=%s", (json.dumps(checks, ensure_ascii=False), conn.aid))
    return conn.aid


def answer_fn(conn, aid, level):
    def fn(view):
        sid = conn.execute("SELECT session_id FROM interview_session WHERE application_id=%s ORDER BY session_id DESC LIMIT 1", (aid,)).fetchone()[0]
        q = (view.get("situation") + " " if view.get("situation") else "") + view["question"]
        tier = 2 if view.get("kind") in ("tail1", "tail2") else 3                            # 꼬리(기밀에서 나온 질문)의 답은 사내 모델
        try:
            out = router.call(conn, sid, view["item"], "sim_answer", SIM.replace("{{level}}", LEVEL[level]).replace("{{q}}", q), tier, max_tokens=700)
            return {"status": "ok", "text": str(out.get("answer", ""))}
        except Exception:  # noqa: BLE001  답변 생성 실패는 무응답으로 기록한다
            return {"status": "no_stt", "text": ""}
    return fn


def drive(runner, aid, fn, agent):
    out = runner.start(aid, agent=agent)
    while out["status"] == "interrupted":
        i = out["interrupt"]
        if i["type"] == "device_check":
            v = {"phase": "S2", "ok": True}
        elif i["type"] == "ask":
            r = fn(i)
            v = {"phase": "S2", "item": i["item"], "status": r["status"], "text": r["text"], "source": "voice"}
        elif i["type"] == "wait_staff":
            v = {"phase": "S2", "signal": "T35"}
        else:
            raise AssertionError(i)
        out = runner.resume(aid, v, agent=agent)
    return out


def collect(conn, aid, out, seconds, person, level, version, run):
    sid = conn.execute("SELECT session_id FROM interview_session WHERE application_id=%s ORDER BY session_id DESC LIMIT 1", (aid,)).fetchone()[0]
    turns = conn.execute("""SELECT t.item, t.kind, t.track, t.topic, t.band, t.depth, t.fallback, t.answer_status, e.total, t.question, t.answer, t.meta->>'situation', t.meta->>'based_on', t.checks
                            FROM interview_turn t LEFT JOIN interview_eval e ON e.session_id=t.session_id AND e.item=t.item
                            WHERE t.session_id=%s ORDER BY t.item""", (sid,)).fetchall()
    calls = conn.execute("""SELECT provider, purpose, count(*), count(fail_reason), coalesce(sum(latency_ms),0) FROM interview_llm_call
                            WHERE session_id=%s AND purpose<>'sim_answer' GROUP BY 1,2 ORDER BY 1,2""", (sid,)).fetchall()
    res = conn.execute("SELECT tech_score, provisional FROM interview_result WHERE session_id=%s", (sid,)).fetchone()
    st = (out or {}).get("state") or {}
    kinds = [t[1] for t in turns]
    return {"person": person, "level": level, "version": version, "run": run, "seconds": round(seconds, 1), "status": (out or {}).get("status"),
            "graph_version": st.get("graph_version"), "flags": st.get("flags"),
            "tech_score": float(res[0]) if res and res[0] is not None else None, "provisional": bool(res[1]) if res else None,
            "items": len([k for k in kinds if k != "supp"]), "tails": sum(1 for k in kinds if k in ("tail1", "tail2")), "retries": kinds.count("retry"),
            "supps": kinds.count("supp"), "fallbacks": sum(1 for t in turns if t[6]),
            "safe_frames": sum(1 for t in turns if (t[13] or {}).get("safe_frame")),                     # 검사에 걸려 안전 틀 질문으로 바뀐 꼬리(fallback 과 따로 센다) "no_answer": sum(1 for t in turns if t[7] in ("silent", "no_stt", "timeout")),
            "rejected": len(((st.get("s2") or {}).get("rejected")) or []),
            "turns": [{"item": t[0], "kind": t[1], "track": t[2], "topic": t[3], "band": t[4], "depth": t[5], "fallback": t[6], "score": float(t[8]) if t[8] is not None else None,
                       "question": t[9], "answer": (t[10] or "")[:700], "answer_sentences": sentences(t[10]), "answer_chars": len(t[10] or ""), "situation": t[11], "based_on": t[12], "checks": t[13]} for t in turns],          # 질문·답변 글(꼬리 질문이 직전 답에 맞게 이어졌는지 보려고)
            "llm_calls": sum(c[2] for c in calls), "llm_fail": sum(c[3] for c in calls), "agent_calls": sum(c[2] for c in calls if c[1] == "agent"),
            "calls": [list(c) for c in calls],
            "leak_rows": conn.execute("SELECT count(*) FROM v_interview_confidential_external WHERE session_id=%s", (sid,)).fetchone()[0]}


CASES = [(p, v, r) for p in PEOPLE for v in VERSIONS for r in range(1, RUNS + 1)]


@pytest.mark.parametrize("person,version,run", CASES, ids=[f"{p}-{v}-{r}" for p, v, r in CASES])
def test_remeasure_s2(conn, monkeypatch, person, version, run):
    OUT.mkdir(parents=True, exist_ok=True)
    dest = OUT / f"s2_{person}_{version}_{run}.json"
    if dest.exists() and os.environ.get("REMEASURE_FORCE") != "1":
        pytest.skip("이미 측정함(다시 재려면 REMEASURE_FORCE=1)")
    if INTERNAL_MODEL:
        from app.settings import settings
        monkeypatch.setitem(settings()["llm"]["internal"], "model", INTERNAL_MODEL)
    aid = seed_person(conn, person)
    runner = S2Runner(DB)                                                                   # 교차 인코더도 실제 모델
    t0 = time.time()
    out, err = None, None
    try:
        out = drive(runner, aid, answer_fn(conn, aid, PEOPLE[person]), version == "agent")
    except Exception as e:  # noqa: BLE001  실패도 결과로 남긴다
        err = f"{type(e).__name__}: {str(e)[:300]}"
    finally:
        rec = collect(conn, aid, out, time.time() - t0, person, PEOPLE[person], version, run)
        rec["error"] = err
        rec["internal_model"] = INTERNAL_MODEL or "default"
        rec["sim_prompt"] = SIM_VERSION
        rec["family"] = FAMILY.get(person, ("BE", "TKT"))
        dest.write_text(json.dumps(rec, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        runner.close()
    assert err is None, err

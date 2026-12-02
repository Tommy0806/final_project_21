"""화상 면접 총평(IV-59): 외부 API 가 코드가 계산한 점수를 받아 문장만 쓴다.
- tier 1·2 에서 나온 문항(꼬리)은 질문·답변·평가 문장 없이 점수와 종류만 넘긴다(R4).
- 합격·불합격·추천을 말하지 않는다. 결정은 사람이 한다(R1). 걸리면 쓰지 않는다.
- 점수는 바꾸지 않는다. 실패해도 면접 결과와 지원 건 상태에는 영향이 없다(LG-53)."""
from __future__ import annotations

import json
import re

import psycopg

from app.llm import router
from app.prompts import s2 as P
from app.s0 import common
from app.settings import settings

DECISION = re.compile(r"(불합격|합격|채용(을|하|이)|(적극|강력)?\s*추천(합니다|드립니다|한다|함)|비추천)")
KIND = {"main": "본 질문", "retry": "재질문", "tail1": "꼬리 1", "tail2": "꼬리 2"}


def _facts(conn: psycopg.Connection, session_id: int) -> tuple[list[dict], dict | None]:
    rows = conn.execute(
        """SELECT t.item,t.kind,t.band,t.depth,t.min_tier,t.question,(t.meta->>'score')::numeric,t.meta->>'situation',
                  e.strength,e.weakness,t.meta->>'unevaluated'
           FROM interview_turn t LEFT JOIN interview_eval e ON e.session_id=t.session_id AND e.item=t.item
           WHERE t.session_id=%s AND t.track='tech' AND t.kind<>'supp' ORDER BY t.item""", (session_id,)).fetchall()
    res = conn.execute("SELECT tech_score, provisional FROM interview_result WHERE session_id=%s", (session_id,)).fetchone()
    out = []
    for item, kind, band, depth, tier, q, score, sit, st, wk, unev in rows:
        d = {"번호": item, "종류": KIND.get(kind, kind), "난이도": band, "점수": None if score is None else float(score)}
        if unev:
            d["미평가"] = True
        if tier not in (1, 2):                                           # 공개 문서 기반 문항만 질문·평가 문장을 넘긴다
            d["질문"] = q
            d["잘한 점"] = [x.get("point") for x in (json.loads(st) if isinstance(st, str) else st or [])][:settings()["s2"]["summary_points"]]
            d["부족한 점"] = [x.get("point") for x in (json.loads(wk) if isinstance(wk, str) else wk or [])][:settings()["s2"]["summary_points"]]
        out.append(d)
    return out, ({"tech_score": float(res[0]) if res[0] is not None else None, "provisional": bool(res[1])} if res else None)


def build(conn: psycopg.Connection, session_id: int, application_id: int) -> dict | None:
    facts, res = _facts(conn, session_id)
    if not facts or res is None:
        return None
    ex = (conn.execute("SELECT extracted FROM resumes WHERE application_id=%s ORDER BY revision DESC LIMIT 1",
                       (application_id,)).fetchone() or [{}])[0]
    blind = common.blind_for(conn, application_id, json.loads(ex) if isinstance(ex, str) else ex)   # NF-21: 학교·회사까지 가린다
    terms = blind.terms
    prompt = P.render(P.SUMMARY, tech_score=str(res["tech_score"]), provisional="예(미평가 문항 있음)" if res["provisional"] else "아니오",
                      facts=P.data("facts", blind.mask(json.dumps(facts, ensure_ascii=False))))
    for attempt in range(2):                                            # 결정 표현이 나오면 한 번 다시 쓴다
        out = router.call(conn, session_id, None, "summary", prompt, 3, pii=terms, max_tokens=900)
        text = json.dumps(out, ensure_ascii=False)
        if not DECISION.search(text):
            return {"overall": str(out.get("overall", "")).strip(), "highlights": [str(x) for x in (out.get("highlights") or [])][:settings()["s2"]["summary_points"]],
                    "watch": [str(x) for x in (out.get("watch") or [])][:settings()["s2"]["summary_points"]], "attempts": attempt + 1}
        prompt += "\n[주의] 합격·불합격·채용·추천에 관한 말을 쓰지 마세요. 점수와 관찰만 쓰세요."
    return None                                                          # 끝까지 걸리면 쓰지 않는다


def save(conn: psycopg.Connection, session_id: int, report: dict) -> None:
    conn.execute("UPDATE interview_result SET report=%s, report_model=%s, report_prompt_version=%s WHERE session_id=%s",
                 (json.dumps(report, ensure_ascii=False), "external", P.VERSION, session_id))

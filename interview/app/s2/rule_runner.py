"""규칙판(S2): 코드가 순서를 정한다. 도구(toolbox)를 정해진 순서로 부르는 얇은 경로(07b).
에이전트판이 실패했을 때의 대체 경로이고, 설정 agent.lead_s2 가 false 이면 처음부터 이 경로다(LG-57)."""
from __future__ import annotations

import json

import psycopg

from app.s2 import scoring
from app.s2.toolbox import Run, Toolbox
from app.settings import settings


def finish(conn: psycopg.Connection, run: Run, ctx: dict, graph_version: str) -> dict:
    """10문항이 끝난 뒤: 기술 점수는 코드가 식으로 계산한다(IV-50). 카드 가산 없음."""
    rows = []
    for t in run.counted():
        if t.track != "tech":
            continue
        rows.append({"score": t.score, "band": t.band, "kind": t.kind, "evaluated": t.evaluated and not t.meta.get("unevaluated")})
    res = scoring.tech_score(rows)
    conn.execute(
        """INSERT INTO interview_result(session_id,tech_score,tech_base,score_rows,corpus_version,graph_version,provisional,provisional_reason)
           VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(session_id) DO UPDATE SET tech_score=EXCLUDED.tech_score,
             score_rows=EXCLUDED.score_rows,provisional=EXCLUDED.provisional,provisional_reason=EXCLUDED.provisional_reason""",
        (run.session_id, res["tech_score"], res["tech_score"], json.dumps(res["rows"], ensure_ascii=False), ctx["corpus_version"],
         graph_version, res["provisional"], "미평가 문항 있음" if res["provisional"] else None))
    conn.execute("UPDATE interview_session SET status='finished', ended_at=now(), topic_order=%s WHERE session_id=%s",
                 (run.topic_order, run.session_id))
    return res


def pending_turn(r: Run):
    """채점이 끝나지 않은 첫 문항(에이전트가 질문을 만들고 멈춘 문항을 규칙판이 이어받을 때)."""
    return next((t for t in r.turns if not t.scored), None)


def next_rule_question(tb: Toolbox) -> dict:
    """규칙판의 한 단계: 지금 물을 질문을 만들어 question_id 를 돌려준다(묻기·채점은 호출한 쪽이 한다).
    LangGraph 노드(규칙판 문항 생성)와 run_rule 이 같이 쓴다. 이미 만든 질문이 있으면 그것을 돌려준다."""
    r = tb.run
    if not r.topic_order:
        tb.prepare_topics()
    p = pending_turn(r)
    if p is not None:
        return tb._qview(p)
    for _ in range(6):
        last = r.last_scored()
        q = None
        pending_supp = last is not None and last.meta.get("need_supp") and not last.meta.get("supp_done")
        if pending_supp:
            q = tb.write_question("supp")
        elif last is None or r.expected is None or r.expected["action"] == "new_topic":
            q = _new_topic_question(tb)
        elif r.expected["action"] == "tail":
            kind = "tail1" if last.depth < 1 or last.kind in ("main", "retry") else "tail2"
            sc = tb.search_evidence("", kind, None)
            q = tb.write_question(kind, doc_ids=[c["doc_id"] for c in sc.get("candidates", [])[:2]] or None) if sc.get("ok") else sc
            if not q.get("ok") and q.get("rejected") in ("no_topic_to_continue",):
                r.expected = {"action": "new_topic", "band": r.band_now, "reason": "no_tail_evidence"}
                continue
        elif r.expected["action"] == "retry":
            q = tb.write_question("retry")
        if q is None or not q.get("ok"):
            if q and q.get("rejected") in ("retry_limit", "retry_not_allowed"):
                r.expected = {"action": "new_topic", "band": r.band_now, "reason": q["rejected"]}
                continue
            flow = [(t.item, t.kind, t.topic, t.band, t.score, t.ce) for t in r.turns]
            raise RuntimeError(f"규칙판이 질문을 만들지 못했다: {q} | order={r.topic_order} used={r.used_topics} "
                               f"closed={r.closed_topics} expected={r.expected} flow={flow}")
        return q
    raise RuntimeError("규칙판이 질문을 정하지 못했다")


def run_rule(tb: Toolbox, start_item: int = 3) -> None:
    """3~10번을 규칙판으로 진행한다. 에이전트판에서 넘어오면 남은 문항을 이어서 처리한다(문항 단위 대체)."""
    r, s = tb.run, settings()["s2"]
    guard = 0
    while len(r.counted()) < s["total_items"] and guard < 60:
        guard += 1
        q = next_rule_question(tb)
        a = tb.ask_candidate(q["question_id"])
        if not a.get("ok"):
            raise RuntimeError(f"ask 거절: {a}")
        tb.score_answer(q["question_id"])


def _new_topic_question(tb: Toolbox) -> dict:
    r = tb.run
    for _round in range(3):   # 주제를 한 바퀴 다 쓰면 다음 바퀴(같은 주제, 다른 사건). 겹치는 질문은 도구 안에서 고친다(계정주 11-16)
        for tp in r.topic_order:
            if tp in r.used_topics or tp in r.closed_topics:
                continue
            sc = tb.search_evidence("", "main", tp)
            if sc.get("ok") and sc["candidates"]:
                return tb.write_question("main", topic=tp, doc_ids=[sc["candidates"][0]["doc_id"]])
            r.closed_topics.append(tp)  # 후보 없음(이미 쓴 사건 제외 뒤 포함) → 닫고 다음 주제
        if not tb.roll_round():
            break
    # 어느 주제에도 새 사건이 없으면 주제 개요 기본 질문(FR-80). 개요 질문은 앞 질문과 겹치지 않는 변형을 쓴다.
    r.used_topics, r.closed_topics = [], []
    tp = r.topic_order[r.round_no % len(r.topic_order)] if r.topic_order else "COMMON"
    r.round_no += 1
    return tb.write_question("main", topic=tp, doc_ids=None) if tp in r.topic_order else {"ok": False, "rejected": "no_topic_left"}

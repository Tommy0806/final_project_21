"""Run 의 저장과 복원. 체크포인트(State)에는 진행 위치와 키만 둔다(LG-10): 이력서·문서 본문·질문·답변 글은 넣지 않는다.
글은 interview_turn 에 있다. 노드는 시작할 때마다 DB 에서 다시 읽는다(LG-11)."""
from __future__ import annotations

import psycopg

from app.s2.toolbox import Run, Turn

RUN_KEYS = ["session_id", "application_id", "band_now", "topic_order", "used_topics", "closed_topics", "retried_topics",
            "cur_topic", "expected", "cands", "used_events", "used_jdcs", "rejected", "next_item", "round_no"]


def dump_run(run: Run) -> dict:
    """State 에 넣을 값. 문서 ID·주제·카운터뿐이다(본문 없음)."""
    return {k: getattr(run, k) for k in RUN_KEYS}


def load_run(conn: psycopg.Connection, dump: dict) -> Run:
    run = Run(session_id=dump["session_id"], application_id=dump["application_id"])
    for k in RUN_KEYS:
        if k in dump:
            setattr(run, k, dump[k])
    rows = conn.execute(
        """SELECT item,kind,track,topic,band,depth,retry_of,question,answer,answer_status,min_tier,jdc_id,fallback,checks,meta,
                  supp_of,answer_source,answer_input_ms,answer_raw,answer_edit_ratio FROM interview_turn WHERE session_id=%s ORDER BY item""",
        (run.session_id,)).fetchall()
    for (item, kind, track, topic, band, depth, retry_of, question, answer, status, min_tier, jdc, fb, chk, meta, supp_of, src, ms, raw_ans, edr) in rows:
        meta = dict(meta or {})
        t = Turn(item=item, kind=kind, track=track, qid=meta.pop("qid", f"item{item}"), topic=topic, depth=depth or 0,
                 band=band or "중", question=question, situation=meta.pop("situation", None),
                 doc_ids=meta.pop("doc_ids", []), jdc_id=jdc, min_tier=min_tier, checks=chk or {}, fallback=fb,
                 supp_of=supp_of, retry_of=retry_of, answer=answer, status=status,
                 asked=bool(meta.pop("asked", False)), scored=bool(meta.pop("scored", False)),
                 score=meta.pop("score", None), ce=meta.pop("ce", None), evaluated=bool(meta.pop("evaluated", False)))
        meta.pop("near_line", None)
        t.meta = meta
        if src:
            t.meta["answer_source"] = src
        if ms:
            t.meta["answer_input_ms"] = ms
        if raw_ans is not None:                                   # 다시 불러와도 인식 원본·수정률이 지워지지 않게(기록만, R6)
            t.meta["answer_raw"] = raw_ans
        if edr is not None:
            t.meta["answer_edit_ratio"] = float(edr)
        run.turns.append(t)
    if run.turns:
        run.next_item = max(run.next_item, max(t.item for t in run.turns) + 1)   # 이미 있는 문항 번호와 겹치지 않게
    return run

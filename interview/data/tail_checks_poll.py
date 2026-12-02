"""측정이 도는 동안 시험 DB 의 꼬리 질문 검사 기록(checks)을 20초마다 모아 둔다(시험이 끝나면 DB 가 비워지므로)."""
import json
import pathlib
import time

import psycopg

OUT = pathlib.Path("data/remeasure_family/tail_checks_8b.json")
DONE = pathlib.Path("data/remeasure_family.done")
seen: dict = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
while True:
    try:
        with psycopg.connect("postgresql://postgres:1234@localhost:5434/interview_test") as c:
            for sid, item, kind, ch, q, aid in c.execute("""SELECT t.session_id, t.item, t.kind, t.checks, t.question, s.application_id FROM interview_turn t
                                                           JOIN interview_session s USING(session_id) WHERE t.kind IN ('tail1','tail2')""").fetchall():
                seen[f"{sid}:{item}"] = {"session": sid, "item": item, "kind": kind, "question": q, "checks": ch}
        OUT.write_text(json.dumps(seen, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        print("poll error", e)
    if DONE.exists():
        break
    time.sleep(20)

"""측정 중 시험 DB 의 사내 평가 호출 기록(실패 이유·입력 토큰·시간)을 모아 둔다(측정 뒤 전체 시험이 DB 를 비우므로)."""
import json, pathlib, time
import psycopg
OUT = pathlib.Path("data/remeasure_card4/eval_calls.json"); DONE = pathlib.Path("data/remeasure_card4_4b.finished")
OUT.parent.mkdir(parents=True, exist_ok=True)
seen = {}
while True:
    try:
        with psycopg.connect("postgresql://postgres:1234@localhost:5434/interview_test") as c:
            for r in c.execute("""SELECT call_id, session_id, item, purpose, provider, input_tokens, output_tokens, latency_ms, fail_reason
                                  FROM interview_llm_call WHERE purpose IN ('eval','eval_short','q_tail','q_card_rewrite','q_rewrite')""").fetchall():
                seen[str(r[0])] = dict(zip(["call_id", "session", "item", "purpose", "provider", "in", "out", "ms", "fail"], r))
        OUT.write_text(json.dumps(seen, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        print("poll error", e)
    if DONE.exists():
        break
    time.sleep(15)

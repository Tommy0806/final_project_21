"""tests/test_e2e.py: 대기 시간(TO)과 면접 답변 함수를 바꿀 수 있게 한다(실제 LLM E2E 가 같은 함수를 쓴다). 가짜 LLM 시험의 동작은 그대로다."""
import pathlib

p = pathlib.Path("tests/test_e2e.py")
s = p.read_text(encoding="utf-8")
edits = [
    ('ADMIN = ("e2e.hr", "pw-1234")\n',
     'ADMIN = ("e2e.hr", "pw-1234")\n'
     'TO = {"stage": 180, "prep": 240, "grade": 240, "after_coding": 240, "iv": 120, "after_iv": 240, "report": 120}      # 기다리는 시간(초). 실제 LLM E2E 는 더 길게 바꾼다\n'),
    ('    wait_stage(c, rid, "확인 대기")\n', '    wait_stage(c, rid, "확인 대기", TO["stage"])\n'),
    ('    wait_stage(c, rid, "인력 요청 대기")\n', '    wait_stage(c, rid, "인력 요청 대기", TO["stage"])\n'),
    ('json()["slots"]), 240, what="3번 준비")', 'json()["slots"]), TO["prep"], what="3번 준비")'),
    ('.json().get("status") == "done", 240, what=f"{slot}번 채점")', '.json().get("status") == "done", TO["grade"], what=f"{slot}번 채점")'),
    ('fetchone()[0] == "coding", 240, what="화상 대기")', 'fetchone()[0] == "coding", TO["after_coding"], what="화상 대기")'),
    ('def take_interview(w: World, who: str, default: int = 85) -> None:', 'def take_interview(w: World, who: str, default: int = 85, answer_fn=None) -> None:'),
    ('    def wt(pred, t=120):', '    def wt(pred, t=None):\n        t = t or TO["iv"]'),
    ('    answers, seen, replayed = scripted(default=default), [], False', '    answers, seen, replayed = (answer_fn or scripted(default=default)), [], False'),
    ('        r = answers({"item": item})', '        r = answers({"item": item, "question": st.get("question") or "", "n": st.get("n")})'),
    ('"interviewed", "report_pending"), 240, what="면접 뒤 상태")', '"interviewed", "report_pending"), TO["after_iv"], what="면접 뒤 상태")'),
    ('fetchone()[0] >= 2, 120, what="보고서")', 'fetchone()[0] >= 2, TO["report"], what="보고서")'),
]
for old, new in edits:
    assert s.count(old) == 1, old
    s = s.replace(old, new, 1)
p.write_text(s, encoding="utf-8")
print("patched", len(edits))

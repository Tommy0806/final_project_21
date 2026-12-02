"""CAN-010 코딩 테스트 화면의 서버 쪽 데이터(UI-150~159): 시작 코드 틀, 제출 결과의 '실행하지 않음', 3번 준비 단계, 결과 화면(통과 수만)."""
import json

import pytest

from app.s1 import session as S
from test_s1_session import answer, slot_problem, waiting

FORBIDDEN = ("expected", "answer", "grade", "level", "q3_scaled", "review", "kills", "origin", "assigned_reason", "tier_label", "weakness", "band")


def test_UI150_templates_for_both_languages_without_hints(seeded):
    db = seeded
    aid = waiting(db)
    S.start(db, aid)
    st = S.state(db, aid)
    for s in st["slots"]:
        t = s["problem"]["templates"]
        assert set(t) == {"python", "java"} and "여기에 풀이를 작성하세요" in t["python"] and "여기에 풀이를 작성하세요" in t["java"]
        ans = answer(db, slot_problem(db, aid, s["slot"]))
        assert ans.strip() not in t["python"]                                              # 시작 코드에 정답이 들어가지 않는다
    func = [s for s in st["slots"] if s["problem"]["mode"] == "func"]
    for s in func:                                                                          # 함수형: 정답 코드의 함수 머리글만 따른다
        assert "def solution(" in s["problem"]["templates"]["python"] and "public" in s["problem"]["templates"]["java"] and "solution(" in s["problem"]["templates"]["java"]


def test_UI153_submission_state_carries_not_run_per_group_without_case_data(seeded):
    db = seeded
    aid = waiting(db)
    S.start(db, aid)
    S.save_code(db, aid, 1, "python", "while True: pass\n")
    sid = S.submit(db, aid, 1, "python", "while True: pass\n")["submission_id"]            # 무한 루프 제출
    assert S.wait_grading(db, S._session(db, aid)["session_id"], 180)
    sub = S.state(db, aid)["slots"][0]["submissions"][0]
    assert sub["status"] == "done" and sum(g["passed"] for g in sub["groups"]) == 0 and sub["skipped"] > 0
    assert "score" not in sub                                                              # UI-01·153: 지원자에게는 통과 수만(부분 점수 없음)
    assert sum(g["not_run"] for g in sub["groups"]) == sub["skipped"]                     # 그룹별 '실행하지 않음' 합 = 전체
    assert all(set(g) == {"group", "label", "passed", "total", "not_run"} for g in sub["groups"])   # 케이스 입력·기대 출력 칸이 없다(그룹 이름은 공개 라벨)
    assert [g["label"] for g in sub["groups"]] == S.GROUP_LABELS
    # 11-23 계정주 결정(UI-153 바뀜): 케이스별 판정 색은 보인다. 판정 글자만 있고 입력·기대 출력·출력·시간·등급은 없다
    assert len(sub["cases"]) == sum(g["total"] for g in sub["groups"])
    assert set(sub["cases"]) <= {"pass", "wrong", "timeout", "error", "skipped"} and all(isinstance(v, str) for v in sub["cases"])
    assert "skipped" in sub["cases"] and "timeout" in sub["cases"]
    view = S.submission_view(db, aid, sid)
    assert view["cases"] == sub["cases"] and not any(k in json.dumps(view, ensure_ascii=False) for k in ('"input"', '"expected"', '"output"', '"ms"', '"grade"', '"level"'))
    assert sid


def test_UI156_prep_stage_follows_llm_call_records(seeded):
    db = seeded
    aid = waiting(db)
    assert S.prep_stage(db, aid) == 0
    for node, want in (("agent", 1), ("review", 1), ("review", 2), ("hyde", 2), ("generate", 3)):
        db.execute("SELECT set_config('app.purging','off',false)")
        db.execute("INSERT INTO coding_llm_call(application_id,node,provider,model,min_tier,input_hash) VALUES(%s,%s,'fake','fake',3,'x')", (aid, node))
        assert S.prep_stage(db, aid) == want, node                                           # 결과 정리 0 → 코드 리뷰 1 → 출제 2 → 검증 3


def finish_all(db, aid):
    sid = S.start(db, aid)["session_id"]
    for slot in (1, 2):
        S.submit(db, aid, slot, "python", answer(db, slot_problem(db, aid, slot)))
        S.finish_slot(db, aid, slot)
    db.execute("INSERT INTO coding_attempt(session_id,slot,problem_id,version,assigned_reason) VALUES(%s,3,'q3-L5',1,'fallback_same_grade:L5')", (sid,))
    S.submit(db, aid, 3, "python", answer(db, "q3-L5"))
    S.finish_slot(db, aid, 3)
    assert S.wait_grading(db, sid, 240)
    return sid


def test_UI159_result_view_shows_pass_counts_only(seeded):
    db = seeded
    aid = waiting(db)
    sid = S.start(db, aid)["session_id"]
    with pytest.raises(S.CodingError) as e:
        S.result_view(db, aid)
    assert e.value.code == "NOT_FINISHED"                                                    # 끝나기 전에는 결과 화면이 없다
    db.execute("UPDATE coding_session SET status='finished' WHERE session_id=%s AND false", (sid,))
    db.execute("DELETE FROM coding_attempt WHERE session_id=%s", (sid,))
    db.execute("DELETE FROM coding_session WHERE session_id=%s", (sid,))
    sid = finish_all(db, aid)
    d = S.result_view(db, aid)
    assert (d["passed"], d["total"]) == (300, 300) and [r["slot"] for r in d["rows"]] == [1, 2, 3]
    for r in d["rows"]:
        assert r["submissions"] == 1 and r["passed"] == r["total"] == 100 and len(r["groups"]) == 5 and r["not_run"] == 0 and r["language"] == "python"
        assert [g["label"] for g in r["groups"]] == S.GROUP_LABELS
    text = json.dumps(d, ensure_ascii=False)
    assert not any(f'"{k}"' in text for k in FORBIDDEN)                                      # 등급·환산 점수·정답·케이스·리뷰·난이도 0건
    assert isinstance(d["solve_minutes"], int) and d["solve_minutes"] >= 0 and d["finalized"] is False


def test_CAN010_html_has_the_wireframe_elements():
    html = open("app/web/coding.html", encoding="utf-8").read()
    for text in ("다음 문제 →", "넘어가면 돌아올 수 없습니다", "장치 점검으로 계속", "합격 여부나 평가 점수가 아닙니다", "/ 1500자 · 점수에는 반영되지 않습니다",
                 "실행하지 않음", "예제 실행", "횟수 제한 없음 · 마지막 제출로 채점", "코드 설명(선택): 화상 면접 난이도 판정에 참고되며", "결과 정리", "코드 리뷰", "검증",
                 "그룹 1~5 통과 (각 20개)", "3번 준비 시간 제외", 'id="gut"'):
        assert text in html, text
    stripped = html.replace("등급과 정답 코드는 공개하지 않습니다", "").replace("케이스의 입력·기대 출력·등급은 보이지 않습니다", "")     # 와이어프레임에 있는 안내 문장만 허용한다
    assert "재출제" not in html and "등급" not in stripped                                 # 지원자 화면에 등급 값·재출제 버튼이 없다


def test_CAN010_guide_renders_before_start_when_state_has_no_slots(seeded):
    """시작 전 상태 응답에는 문항 목록(slots)이 없다. 화면이 그 목록을 바로 읽으면 안내 화면이 빈 채로 멈춘다(실제 브라우저에서 발견한 결함)."""
    db = seeded
    aid = waiting(db)
    st = S.state(db, aid)
    assert st["started"] is False and "slots" not in st                                       # 시작 전 응답의 모양
    html = open("app/web/coding.html", encoding="utf-8").read()
    assert "ST.slots.find((x) => x.slot === Number(k))" not in html                           # 탭을 그릴 때 목록이 없어도 멈추지 않는다
    assert "(ST.slots || []).find((x) => x.slot === Number(k))" in html and "function cur() { return (ST.slots || [])" in html


def test_CT34_demo_fill_only_in_test_mode_for_test_applications(seeded, monkeypatch):
    """11-24 계정주: 시험 모드 전용 '모범 답안 채우기'. 시험 모드·시험 지원 건이면 정답 코드를 주고, 아니면 없는 기능(CT-34 는 운영에서 지킨다)."""
    from app.settings import settings
    db = seeded
    aid = waiting(db)
    S.start(db, aid)
    st = S.state(db, aid)
    assert st["demo_fill"] is True and not any(f'"{k}"' in json.dumps(st, ensure_ascii=False) for k in FORBIDDEN)   # 상태 응답에는 정답 코드가 없다
    got = S.demo_fill_code(db, aid, 1, "python")
    assert got["code"] == answer(db, slot_problem(db, aid, 1)) and got["language"] == "python"
    with pytest.raises(S.CodingError) as e:
        S.demo_fill_code(db, aid, 1, "rust")
    assert e.value.code == "LANGUAGE"
    monkeypatch.setitem(settings(), "test_mode", False)                    # 운영: 기능 자체가 없다
    assert S.state(db, aid)["demo_fill"] is False
    with pytest.raises(S.CodingError) as e:
        S.demo_fill_code(db, aid, 1, "python")
    assert e.value.code == "NOT_FOUND"
    monkeypatch.setitem(settings(), "test_mode", True)
    db.execute("UPDATE applications SET is_test=false WHERE application_id=%s", (aid,))   # 시험 모드여도 실제 지원 건은 안 된다
    with pytest.raises(S.CodingError) as e:
        S.demo_fill_code(db, aid, 1, "python")
    assert e.value.code == "NOT_FOUND"


def test_CAN010_demo_fill_button_types_code_and_is_hidden_unless_allowed():
    html = open("app/web/coding.html", encoding="utf-8").read()
    assert 'id="b_demo"' in html and "btn hidden" in html.split('id="b_demo"')[0][-40:]     # 처음엔 숨김, 상태의 demo_fill 일 때만 보인다
    assert 'show("b_demo", !!ST.demo_fill)' in html and "/api/test/coding/" in html and "TYPING" in html


def test_CT34_demo_note_is_written_by_llm_only_in_test_mode(seeded, monkeypatch):
    """11-24 계정주: '모범 답안 채우기'의 코드 설명은 외부 모델이 정답 코드를 읽고 쓴다(시험 모드·시험 지원 건만). 기록은 coding_llm_call(node=demo_note)."""
    from app.settings import settings
    db = seeded
    aid = waiting(db)
    S.start(db, aid)
    out = S.demo_fill_note(db, aid, 1, "python")
    assert out["note"] and len(out["note"]) <= settings()["coding"]["note_max_chars"]
    assert db.execute("SELECT count(*) FROM coding_llm_call WHERE application_id=%s AND node='demo_note'", (aid,)).fetchone()[0] == 1
    monkeypatch.setitem(settings(), "test_mode", False)
    with pytest.raises(S.CodingError) as e:
        S.demo_fill_note(db, aid, 1, "python")
    assert e.value.code == "NOT_FOUND"
    assert db.execute("SELECT count(*) FROM coding_llm_call WHERE application_id=%s AND node='demo_note'", (aid,)).fetchone()[0] == 1   # 운영에서는 모델도 부르지 않는다

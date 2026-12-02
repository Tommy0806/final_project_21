"""종합 결과(ADM-035): 1차 서류 칸(AI 결론 참고 · 담당자 결정), 코딩 칸의 등급 표시(실버 1~골드 2 = L1~L5)와 등급별 기준 충족."""
from app.service import screens


def test_ADM035_coding_card_shows_tier_label_and_gate(seeded):
    db = seeded
    db.execute("UPDATE coding_result SET q3_scaled=100, q3_grade='L5' WHERE session_id=(SELECT session_id FROM coding_session WHERE application_id=%s)", (db.aid,))
    c = screens.summary(db, db.aid, {})["coding"]
    gate = float(db.execute("SELECT min_q3 FROM gate_coding_by_grade WHERE grade='L5'").fetchone()[0])
    assert (c["q3_scaled"], c["q3_grade"], c["grade_label"]) == (100.0, "L5", "골드 2")          # L5 = 골드 2
    assert c["gate"] == gate and c["met"] is True
    db.execute("UPDATE coding_result SET q3_scaled=10, q3_grade='L1' WHERE session_id=(SELECT session_id FROM coding_session WHERE application_id=%s)", (db.aid,))
    c = screens.summary(db, db.aid, {})["coding"]
    assert c["grade_label"] == "실버 1" and c["met"] is False                                       # L1 = 실버 1, 기준(40) 미충족


def test_ADM035_screening_card_before_and_after_evaluation(seeded):
    db = seeded
    sc = screens.summary(db, db.aid, {})["screening"]
    assert sc["evaluated"] is False and sc["ai"] is None and sc["href"].startswith("/admin/documents")
    db.execute("""INSERT INTO screening_evaluations(application_id,corpus_version,revision,status,conclusion,prompt_version) VALUES(%s,'1110c',1,'ok','recommend','test')""", (db.aid,))
    sc = screens.summary(db, db.aid, {})["screening"]
    assert (sc["evaluated"], sc["ai"], sc["decision"]) == (True, "추천", None)                       # 평가는 있고 결정 전: "AI 추천 · 담당자 미결정"
    db.execute("INSERT INTO screening_decisions(application_id,decision,actor,reason) VALUES(%s,'fail','system:screen_expired','기한 확정')", (db.aid,))
    sc = screens.summary(db, db.aid, {})["screening"]
    assert sc["decision"] == "불합격"                                                               # 마지막 결정을 보인다(담당자 결정은 계정 행, 기한 확정은 시스템 행)


def test_grade_labels_follow_the_owner_mapping():
    from app.settings import settings
    assert settings()["coding"]["grade_labels"] == {"L1": "실버 1", "L2": "골드 5", "L3": "골드 4", "L4": "골드 3", "L5": "골드 2"}

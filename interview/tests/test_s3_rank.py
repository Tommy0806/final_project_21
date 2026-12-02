"""rank_agent·순위·예비 합격자(S3-50~S3-68): 이진 삽입, 두 번 묻기, 검사·실패 대체, 확정 패스, 순위 뷰, 동시성."""
import json
import math
import random
import threading

import psycopg
import pytest

from app.llm import fake, router
from app.s3 import rank
from conftest import DB, add_application

REAL_RESPOND = fake.respond


def respond_with(monkeypatch, **meta):
    seen = []

    def f(p, prompt, m):
        if p == "rank_compare":
            seen.append(prompt)
        return REAL_RESPOND(p, prompt, {**m, **meta})
    monkeypatch.setattr(router.fake, "respond", f)
    return seen


def mk(conn, tech, q3, conclusion="recommend", grade="L2", auto_hold=False, status="report_ready"):
    """보고서까지 갖춘 지원자를 빠르게 만든다(S2 전체를 돌리지 않고 기록만 채운다)."""
    aid = add_application(conn, "interview")
    conn.execute("UPDATE coding_result SET q3_scaled=%s, q3_grade=%s WHERE session_id IN (SELECT session_id FROM coding_session WHERE application_id=%s)", (q3, grade, aid))
    sid = conn.execute("""INSERT INTO interview_session(application_id,graph_version,corpus_version,start_band,band_source,consent_api,status)
                          VALUES(%s,'x','1110c','중','x',true,'finished') RETURNING session_id""", (aid,)).fetchone()[0]
    conn.execute("INSERT INTO interview_result(session_id,tech_score) VALUES(%s,%s)", (sid, tech))
    judge = {"tech_strengths": [{"text": "근거를 들어 설명했다.", "refs": [], "repeated": False, "algo_types": [], "resume_match": None}],
             "tech_weaknesses": [{"text": "측정 방법이 약하다.", "refs": [], "repeated": False, "algo_types": [], "resume_match": None}],
             "nontech": [], "contradictions": [], "overall": "전반적으로 무난하다.", "conclusion": conclusion, "conclusion_reason": "근거가 있다.", "conclusion_refs": [], "followup_questions": []}
    rid = conn.execute(
        """INSERT INTO final_report(application_id,interview_session_id,graph_version,corpus_version,status,judge,conclusion,conclusion_reason,auto_hold,judge_calls)
           VALUES(%s,%s,'x','1110c','ok',%s,%s,'근거가 있다.',%s,1) RETURNING report_id""",
        (aid, sid, json.dumps(judge, ensure_ascii=False), "hold" if auto_hold else conclusion, auto_hold)).fetchone()[0] if conclusion != "recommend" or True else None
    conn.execute("UPDATE applications SET status='report_ready' WHERE application_id=%s", (aid,))
    if status != "report_ready":
        conn.execute("ALTER TABLE applications DISABLE TRIGGER applications_status_guard")
        conn.execute("UPDATE applications SET status=%s WHERE application_id=%s", (status, aid))
        conn.execute("ALTER TABLE applications ENABLE TRIGGER applications_status_guard")
    if conclusion == "recommend":
        conn.execute("INSERT INTO rank_request(posting_code,application_id,report_id) VALUES('JP-T-01',%s,%s)", (aid, rid))
    return aid


def order(conn):
    return [r[0] for r in conn.execute("SELECT application_id FROM v_final_ranking WHERE posting_code='JP-T-01' ORDER BY position").fetchall()]


def test_S3_61_binary_insertion_orders_by_judgement_with_bounded_comparisons(seeded, monkeypatch):
    respond_with(monkeypatch)
    techs = [95, 88, 84, 80, 77, 74, 72]                                              # 모두 gate(70) 이상. 가짜 judge 는 점수가 높은 쪽이 이긴다
    ids = {t: mk(seeded, t, 80) for t in techs}
    shuffled = techs[:]
    random.Random(7).shuffle(shuffled)
    for t in shuffled:
        seeded.execute("UPDATE rank_request SET status='pending' WHERE application_id=%s", (ids[t],))
    n_done = 0
    while True:
        out = rank.process_next(seeded, "JP-T-01")
        if out is None:
            break
        assert out["comparisons"] <= math.ceil(math.log2(n_done + 1 + 1)) if n_done else out["comparisons"] == 0                    # 삽입당 비교 ≤ ⌈log₂(n+1)⌉
        n_done += 1
    assert n_done == 7
    assert [r[0] for r in seeded.execute("SELECT application_id FROM llm_ranking WHERE posting_code='JP-T-01' AND version=(SELECT max(version) FROM llm_ranking_run) ORDER BY position").fetchall()] == [ids[t] for t in techs]
    assert order(seeded) == [ids[t] for t in techs]                                    # 뷰의 순위 = LLM 순위(추천)
    src = set(r[0] for r in seeded.execute("SELECT rank_source FROM v_final_ranking").fetchall())
    assert src == {"llm"}
    # 쌓기만 한다: 삽입마다 새 판, 옛 판은 그대로
    assert seeded.execute("SELECT count(*) FROM llm_ranking_run WHERE posting_code='JP-T-01'").fetchone()[0] == 7
    with pytest.raises(psycopg.errors.RaiseException, match="REPORT_IMMUTABLE"):
        seeded.execute("UPDATE llm_ranking SET position=1 WHERE posting_code='JP-T-01'")
    assert seeded.execute("SELECT count(*) FROM rank_comparison WHERE posting_code='JP-T-01' AND fail_reason IS NULL").fetchone()[0] >= 2 * 6   # 모든 비교가 기록된다(S3-68)


def test_S3_62_comparison_prompt_has_no_names_no_emotion_no_quotes(seeded, monkeypatch):
    seen = respond_with(monkeypatch)
    mk(seeded, 90, 80); mk(seeded, 80, 80)
    rank.run_pending(seeded, "JP-T-01")
    assert seen
    for p in seen:
        assert "홍길동" not in p and "김철수" not in p and "@" not in p and "010-" not in p
        assert "감정" not in p.replace("감정·표정·해석 낱말", "") and "quote" not in p                                               # 인용·감정 없음
        assert '<data name="A">' in p and '<data name="B">' in p


def test_S3_63_disagreement_between_orders_falls_back_to_score_order(seeded, monkeypatch):
    respond_with(monkeypatch, rank_winner="A")                                         # 항상 앞에 놓인 쪽이 이긴다 → (A,B)·(B,A)가 엇갈린다
    hi, lo = mk(seeded, 90, 80), mk(seeded, 75, 80)
    rank.run_pending(seeded, "JP-T-01")
    assert order(seeded) == [hi, lo]                                                   # 점수 순
    rows = seeded.execute("SELECT asked_order, winner FROM rank_comparison WHERE posting_code='JP-T-01' ORDER BY comparison_id").fetchall()
    assert [r[0] for r in rows] == ["AB", "BA"] and all(r[1] == "A" for r in rows)


def test_S3_64_67_invalid_output_retries_once_then_score_fallback_and_never_stops(seeded, monkeypatch):
    respond_with(monkeypatch)
    a = mk(seeded, 90, 80)
    rank.run_pending(seeded, "JP-T-01")
    respond_with(monkeypatch, rank_bad=True)                                           # 첫 호출만 어긋난 출력 → 재요청으로 고쳐진다
    b = mk(seeded, 80, 80)
    rank.run_pending(seeded, "JP-T-01")
    assert seeded.execute("SELECT count(*) FROM rank_comparison WHERE fail_reason='invalid_output'").fetchone()[0] == 2
    assert order(seeded) == [a, b] and seeded.execute("SELECT source FROM llm_ranking WHERE application_id=%s ORDER BY version DESC LIMIT 1", (b,)).fetchone()[0] == "llm"
    # 계속 어기면 그 비교는 점수 순이고 지원자는 score_fallback 으로 남는다. 순위표는 멈추지 않는다
    monkeypatch.setattr(router.fake, "respond", lambda p, prompt, m: json.dumps({"winner": "A", "reason": "표정이 불안했다", "refs": ["A.overall"]}) if p == "rank_compare" else REAL_RESPOND(p, prompt, m))
    c = mk(seeded, 85, 80)
    rank.run_pending(seeded, "JP-T-01")
    assert seeded.execute("SELECT source FROM llm_ranking WHERE application_id=%s ORDER BY version DESC LIMIT 1", (c,)).fetchone()[0] == "score_fallback"
    assert order(seeded) == [a, c, b]                                                  # 점수 순 자리


def test_S3_66_final_pass_compares_top_six_adjacent_pairs_and_leaves_final_version(seeded, monkeypatch):
    respond_with(monkeypatch)
    ids = [mk(seeded, t, 80) for t in (96, 92, 90, 88, 86, 84, 82)]
    rank.run_pending(seeded, "JP-T-01")
    before = seeded.execute("SELECT max(version) FROM llm_ranking_run").fetchone()[0]
    out = rank.finalize(seeded, "JP-T-01")
    assert out["comparisons"] == 5 and out["swaps"] == 0 and out["comparisons"] <= 10                                               # 상위 6명 → 인접 5쌍
    ph = seeded.execute("SELECT phase, version FROM llm_ranking_run ORDER BY version DESC LIMIT 1").fetchone()
    assert ph == ("final", before + 1)                                                                                                 # 바뀐 것이 없어도 확정 판을 남긴다
    assert seeded.execute("SELECT rank_final FROM v_posting_eval_status WHERE posting_code='JP-T-01'").fetchone()[0] is True
    assert order(seeded)[:7] == ids


def test_S3_51_52_54_ranking_view_groups_preliminary_fill_and_exclusions(seeded, monkeypatch):
    respond_with(monkeypatch)
    rec = [mk(seeded, t, 80) for t in (95, 90, 85)]                                                                                   # 추천 3명(순위 확정)
    rank.run_pending(seeded, "JP-T-01")
    pending_rec = mk(seeded, 88, 80)                                                                                                  # 추천인데 아직 순위 대기
    hold = mk(seeded, 78, 10, conclusion="hold", auto_hold=True, grade="L1")                                                          # 자동 보류, tech>75
    extra = mk(seeded, 60, 80, conclusion="extra_interview")                                                                          # 추가 면접, q3>75
    notrec = mk(seeded, 76, 20, conclusion="not_recommend")                                                                           # 비추천, tech>75
    low = mk(seeded, 40, 30, conclusion="not_recommend")                                                                              # 점수가 낮아 충원 대상 아님
    noshow = mk(seeded, 99, 99, status="no_show")                                                                                     # 불참자는 순위에서 뺀다
    rows = {r[0]: r for r in seeded.execute("SELECT application_id, position, preliminary, preliminary_reason, rank_source FROM v_final_ranking WHERE posting_code='JP-T-01'").fetchall()}
    assert noshow not in rows                                                                                                         # S3-54
    assert [rows[a][1] for a in rec] == [1, 2, 3] and rows[pending_rec][4] == "score_pending" and rows[pending_rec][1] == 4          # ① LLM 순위 ② 순위 대기(점수 순)
    assert all(rows[a][2] for a in rec) and rows[rec[0]][3] == "LLM 순위 상위"
    # 예비 5명: LLM 상위 3 + 차순위 충원 2(자동 보류 → 추가 면접 순)
    assert rows[hold][2] and rows[hold][3].endswith("자동 보류") and rows[extra][2] and rows[extra][3].endswith("추가 면접")
    assert not rows[notrec][2] and not rows[low][2] and not rows[pending_rec][2]                                                      # 5명이 차면 더 채우지 않는다. 비추천·점수 낮음·순위 대기는 제외
    assert sum(1 for r in rows.values() if r[2]) == 5
    assert seeded.execute("SELECT count(*) FROM information_schema.columns WHERE table_name='final_decisions' AND column_name ILIKE '%예비%'").fetchone()[0] == 0   # S3-53: 예비는 상태가 아니다


def test_S3_65_concurrent_requests_keep_the_ranking_consistent(seeded, monkeypatch):
    respond_with(monkeypatch)
    ids = [mk(seeded, t, 80) for t in (91, 89, 87, 85, 83, 81)]
    errs = []

    def worker():
        try:
            with psycopg.connect(DB, autocommit=True) as c:
                rank.run_pending(c, "JP-T-01")
        except Exception as e:  # noqa: BLE001
            errs.append(repr(e))
    ts = [threading.Thread(target=worker) for _ in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs, errs
    assert order(seeded) == ids                                                                                                       # 순위표가 깨지지 않는다
    v = seeded.execute("SELECT version FROM llm_ranking_run WHERE posting_code='JP-T-01' ORDER BY version").fetchall()
    assert [x[0] for x in v] == list(range(1, 7))                                                                                     # 한 번에 한 명씩, 판 번호가 이어진다
    assert seeded.execute("SELECT count(*) FROM rank_request WHERE status<>'done'").fetchone()[0] == 0


def test_S3_N01_no_confidential_external_in_rank_calls(seeded, monkeypatch):
    respond_with(monkeypatch)
    mk(seeded, 90, 80); mk(seeded, 80, 80)
    rank.run_pending(seeded, "JP-T-01")
    assert seeded.execute("SELECT count(*) FROM v_final_confidential_external").fetchone()[0] == 0
    assert {r[0] for r in seeded.execute("SELECT node FROM final_report_llm_call").fetchall()} == {"rank_agent"}

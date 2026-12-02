"""계정주가 승인한 빠진 M 요구사항(11-22): UI-214·223·275, OP-08·15, NF-35, S3-24(UI-277), RC-47(S0 쪽). 가짜 LLM."""
import json
import pathlib
import re
import threading
import time

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver

from app.api import auth
from app.graph.runner import S2Runner
from app.graph.s0_graph import S0Graphs
from app.jobs import signals
from app.llm import fake, router
from app.main import create_app
from app.service import admin_view, delays, embed_check, notices
from app.service.orchestrator import Orchestrator
from app.settings import ROOT, settings
from conftest import DB, add_application

REAL = fake.respond


@pytest.fixture()
def adm(seeded):
    seeded.execute("INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES('m.test',%s,'시험담당') ON CONFLICT(login_id) DO UPDATE SET password_hash=EXCLUDED.password_hash",
                   (auth.hash_password("pw-1234"),))
    runner = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    orch = Orchestrator(runner)
    c = TestClient(create_app(orch, start_watcher=False)); c.__enter__()
    assert c.post("/api/admin/login", json={"login_id": "m.test", "password": "pw-1234"}).status_code == 200
    yield c, seeded, orch
    c.__exit__(None, None, None)
    orch.close(); runner.close()
    seeded.execute("DELETE FROM admin_accounts WHERE login_id='m.test' AND NOT EXISTS(SELECT 1 FROM final_decisions d WHERE d.decided_by=admin_accounts.account_id)")


# ---------------------------------------------------------------------------------------------------- UI-214
def test_UI214_upload_screen_shows_external_ai_notice_and_it_follows_the_setting(adm, monkeypatch):
    c, _, _ = adm
    text = "시험 판: 문서는 외부 AI(Anthropic)로 처리됩니다"
    r = c.get("/api/admin/doc-runs").json()
    assert r["external_ai_notice"] is True and r["external_ai_text"] == text
    html = c.get("/admin/docs").text
    assert text in html and html.index(text) < html.index("프로젝트 문서 올리기")                                  # 화면 위에(올리기 칸보다 앞)
    monkeypatch.setitem(settings()["doc_agent"], "llm", "internal")                                              # 사내 모델로 바꾸면 문구가 사라진다
    assert c.get("/api/admin/doc-runs").json()["external_ai_notice"] is False


# ---------------------------------------------------------------------------------------------------- UI-223
def test_UI223_bundle_choice_shows_the_bundled_posting_notice(adm):
    c, _, _ = adm
    html = c.get("/admin/staffing/1").text
    assert "묶은 공고는 레벨을 구분하지 않고 함께 평가하며, 1차 요건은 필수 요건만 봅니다" in html
    assert re.search(r'r\.split === "bundle" && lv\.length > 1 \? `<div class="warn bundle-note">\$\{BUNDLE_NOTE\}', html)   # 묶기를 골랐을 때만 보인다


# ---------------------------------------------------------------------------------------------------- UI-275
def test_UI275_card_signal_answers_get_their_own_field_and_stay_out_of_scores_and_judge(seeded, adm):
    from test_summary_and_ops import run_full
    from app.s3 import load as s3load
    c, db, _ = adm
    tb, run, ctx = run_full(db)
    before = admin_view.interview_result(db, db.aid)
    assert before["reference"]["card_signals"] == {"items": [], "note": "점수·AI 추천에 반영되지 않음"}
    item = db.execute("SELECT item FROM interview_turn WHERE session_id=%s AND track='tech' AND kind='main' ORDER BY item LIMIT 1", (run.session_id,)).fetchone()[0]
    quote = "대기열 지연을 재시도 정책으로 줄였습니다"
    db.execute("""UPDATE interview_turn SET meta = meta || jsonb_build_object('card_hit', jsonb_build_object('card_doc','CRD-TEST-01','quote',%s::text))
                  WHERE session_id=%s AND item=%s""", (quote, run.session_id, item))
    after = admin_view.interview_result(db, db.aid)
    hits = after["reference"]["card_signals"]["items"]
    assert [(h["item"], h["card_doc"], h["quote"]) for h in hits] == [(item, "CRD-TEST-01", quote)]
    assert after["cards"]["tech_score"] == before["cards"]["tech_score"] and after["table"] == before["table"]   # 점수·문항표는 그대로(R6)
    facts = json.dumps(s3load.judge_facts(s3load.load(db, db.aid)), ensure_ascii=False)
    assert "CRD-TEST-01" not in facts and "card_hit" not in facts                                                # judge 입력에 없다(N51)
    s = c.get(f"/api/admin/results/{db.aid}/summary").json()
    assert s["reference"]["card_signals"]["items"][0]["quote"] == quote
    html = c.get(f"/admin/results/{db.aid}/summary").text
    assert "기술 카드에 닿은 답변" in html and "점수·AI 추천에 반영되지 않음" in html


# ---------------------------------------------------------------------------------------------------- OP-08
def test_OP08_posting_past_its_date_with_work_left_shows_processing_delayed(adm, monkeypatch):
    c, db, _ = adm
    aid = add_application(db, status="submitted")
    db.execute("UPDATE job_postings SET screen_start_at=now()-interval '30 minutes' WHERE posting_code='JP-T-01'")
    monkeypatch.setitem(settings()["ops"], "delay_grace_minutes", 60)
    assert "JP-T-01" not in delays.posting_delays(db)                                                            # 유예 안: 날짜 작업이 곧 돈다
    db.execute("UPDATE job_postings SET screen_start_at=now()-interval '2 hours' WHERE posting_code='JP-T-01'")    # 지연 주입: 1차 평가가 시작되지 않은 채 유예가 지났다
    d = delays.posting_delays(db)["JP-T-01"]
    assert {"step": "1차 평가 시작", "count": 1} in d
    item = next(x for x in c.get("/api/admin/job-postings").json()["items"] if x["code"] == "JP-T-01")
    assert item["delay"]["label"] == "처리 지연" and "1차 평가 시작 1건" in item["delay"]["text"]
    assert c.get("/api/admin/job-postings/JP-T-01").json()["delay"]["label"] == "처리 지연"
    assert "x.delay" in c.get("/admin/job-postings").text and "d.delay" in c.get("/admin/job-postings/JP-T-01").text
    db.execute("UPDATE applications SET withdrawn_at=now() WHERE application_id=%s", (aid,))                       # 남은 건이 없으면 지연이 아니다
    assert "JP-T-01" not in delays.posting_delays(db)
    from test_notice_retention import set_status
    set_status(db, db.aid, "screen_rejected")                                                                    # 안내 시각이 지나고 유예도 지났는데 안내가 나가지 않았다
    db.execute("UPDATE job_postings SET screen_due_at=now()-interval '3 hours' WHERE posting_code='JP-T-01'")
    assert {"step": "안내 발송", "count": 1} in delays.posting_delays(db)["JP-T-01"]


# ---------------------------------------------------------------------------------------------------- OP-15
OLD = {  # 템플릿 파일로 옮기기 전의 문구(글자 그대로 같아야 한다)
    "exam_invite": ("[정돌테크] 코딩 테스트 응시 안내", "1차 서류 전형에 합격하셨습니다. 지원 현황 화면에서 코딩 테스트를 응시해 주세요. 응시 기간 안에 응시하지 않으면 전형에서 제외됩니다."),
    "screen_fail": ("[정돌테크] 1차 서류 전형 결과 안내", "정돌테크에 지원해 주셔서 감사합니다. 심사 결과 이번 1차 서류 전형에는 함께하지 못하게 되었습니다."),
    "final_pass": ("[정돌테크] 최종 전형 결과 안내", "최종 합격을 축하드립니다. 이후 절차는 담당자가 별도로 안내드립니다."),
    "final_fail": ("[정돌테크] 최종 전형 결과 안내", "정돌테크에 지원해 주셔서 감사합니다. 심사 결과 이번 전형에는 함께하지 못하게 되었습니다."),
}


def test_OP15_notice_and_site_texts_come_from_the_template_file_not_code():
    assert (ROOT / settings()["notices"]["templates_file"]).is_file() and notices.templates()["company"] == "정돌테크"
    for k, (subj, body) in OLD.items():
        assert notices.subject(k) == subj and notices.body(k) == body
    edit = notices.site_text("submitted_edit_note", edit_until="12월 3일")
    assert notices.site_text("submitted", edit_note=edit) == "지원서가 제출되었습니다. 12월 3일까지 수정할 수 있습니다."
    assert notices.site_text("submitted", edit_note="") == "지원서가 제출되었습니다."
    rng = notices.site_text("screen_passed_range_note", exam_from="12월 8일", close_at="12월 29일")
    assert notices.site_text("screen_passed", range_note=rng) == "1차 서류에 합격했습니다. 응시 기간은 12월 8일 ~ 12월 29일입니다."
    src = (ROOT / "app" / "service" / "notices.py").read_text(encoding="utf-8") + (ROOT / "app" / "service" / "screens.py").read_text(encoding="utf-8")
    for _, (subj, body) in OLD.items():
        assert subj not in src and body[:20] not in src                                                         # 코드에 문구가 박혀 있지 않다
    assert "지원서가 제출되었습니다" not in src and "1차 서류에 합격했습니다" not in src and "[정돌테크]" not in src


def test_OP15_R2_notices_are_still_sent_only_by_the_notice_graph_with_template_text(seeded, sig_runner, monkeypatch):
    from test_notice_retention import set_status
    mails = []
    monkeypatch.setenv("NOTICE_TEST_TO", "inbox@test.local")
    notices.set_sender(lambda to, s, b: mails.append((s, b)))
    try:
        seeded.execute("UPDATE job_postings SET screen_due_at=now()-interval '1 hour' WHERE posting_code='JP-T-01'")
        set_status(seeded, seeded.aid, "screen_rejected")
        signals.notices_due(seeded, sig_runner.notice_g)                                                        # 신호 → 안내 그래프 노드가 만들고 보낸다
    finally:
        notices.set_sender(None)
    assert mails == [OLD["screen_fail"]]
    assert seeded.execute("SELECT body FROM applicant_notice WHERE application_id=%s AND channel='site'", (seeded.aid,)).fetchone()[0] == OLD["screen_fail"][1]


# ---------------------------------------------------------------------------------------------------- NF-35
class _Stub:
    def __init__(self, fail_times=0, exc=router.RateLimited, hold=0.0):
        self.fail_times, self.exc, self.hold = fail_times, exc, hold
        self.calls, self.active, self.peak = {}, 0, 0
        self.lock = threading.Lock()

    def start(self, aid):
        with self.lock:
            self.calls[aid] = self.calls.get(aid, 0) + 1
            n = self.calls[aid]
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            time.sleep(self.hold)
            if n <= self.fail_times:
                raise self.exc("429 rate limit")
            return {}
        finally:
            with self.lock:
                self.active -= 1


def test_NF35_rate_limited_item_goes_to_retry_queue_with_exponential_backoff_max_3(monkeypatch):
    waits = []
    monkeypatch.setattr(signals, "_sleep", waits.append)
    monkeypatch.setitem(settings()["s0"], "backoff_base_seconds", 2)
    monkeypatch.setitem(settings()["s0"], "rate_limit_retries", 3)
    s = _Stub(fail_times=2)
    assert signals._start_with_backoff(s, 1) == "started" and waits == [2, 4] and s.calls[1] == 3
    waits.clear()
    s = _Stub(fail_times=99)
    assert signals._start_with_backoff(s, 1) == "rate_limited" and waits == [2, 4, 8] and s.calls[1] == 4      # 최초 1 + 재시도 3, 그 뒤 다음 주기로
    s = _Stub(fail_times=99, exc=router.AuthError)
    with pytest.raises(router.AuthError):                                                                        # 키 오류는 재시도 없이 멈춘다
        signals._start_with_backoff(s, 1)
    s = _Stub(fail_times=99, exc=TimeoutError)
    assert signals._start_with_backoff(s, 1) == "failed" and s.calls[1] == 1


def test_NF35_batch_start_runs_with_a_concurrency_limit(seeded, monkeypatch):
    for _ in range(6):
        add_application(seeded, status="submitted")
    seeded.execute("UPDATE job_postings SET screen_start_at=now()-interval '1 hour' WHERE posting_code='JP-T-01'")
    monkeypatch.setitem(settings()["s0"], "batch_concurrency", 2)
    s = _Stub(hold=0.15)
    assert signals.screen_start(seeded, s) == 6
    assert s.peak == 2                                                                                           # 동시에 2건까지만
    s = _Stub(fail_times=99, exc=router.AuthError)
    with pytest.raises(router.AuthError):
        signals.screen_start(seeded, s)


def test_NF35_rate_limit_in_s0_scoring_is_retried_not_saved_as_failed(seeded, monkeypatch):
    from test_s0 import submitted
    hit = {"n": 0}

    def limited(p, prompt, m):
        if p == "s0_score" and hit["n"] == 0:
            hit["n"] += 1
            raise router.RateLimited("429")
        return REAL(p, prompt, m)
    monkeypatch.setattr(router.fake, "respond", limited)
    monkeypatch.setattr(signals, "_sleep", lambda s: None)
    aid, _ = submitted(seeded)
    g = S0Graphs(DB, MemorySaver())
    assert signals.screen_start(seeded, g) == 1
    ev = seeded.execute("SELECT status, conclusion FROM screening_evaluations WHERE application_id=%s", (aid,)).fetchall()
    assert len(ev) == 1 and ev[0][0] == "ok"                                                                     # 한도 오류를 '자동 정리 실패'로 남기지 않았다
    assert g.graph.get_state(g._cfg(aid)).next == ("hr_screen",)


# ---------------------------------------------------------------------------------------------------- S3-24 · UI-277
def test_S3_24_UI277_resume_match_quote_is_shown_as_original_resume_text(adm, sig_runner):
    from test_s3_report import prep
    from app.s3 import judge as jd
    c, db, orch = adm
    prep(db)
    rid_resume = db.execute("SELECT resume_id, extracted FROM resumes WHERE application_id=%s ORDER BY revision DESC LIMIT 1", (db.aid,)).fetchone()
    ex = dict(rid_resume[1]); ex["careers"] = [{"company": "정돌물류", "duty": "주문 처리"}]
    ex["essays"] = {"기술수행경험": "홍길동은 정돌물류에서 Redis 대기열로 응답 지연을 40% 줄였습니다. 이후 결제 모듈을 맡았습니다."}
    db.execute("UPDATE resumes SET extracted=%s WHERE resume_id=%s", (json.dumps(ex, ensure_ascii=False), rid_resume[0]))
    rid = jd.make_report(db, db.aid, sig_runner.s3)
    masked = "[회사1]에서 Redis 대기열로 응답 지연을 40% 줄였습니다"                                              # judge 가 본 가린 글의 인용
    db.execute("INSERT INTO final_report_ref(report_id,section,ord,n,src,ref_id,quote) VALUES(%s,'tech_strengths',0,90,'resume',%s,%s)", (rid, str(rid_resume[0]), masked))
    db.execute("INSERT INTO final_report_ref(report_id,section,ord,n,src,ref_id,quote) VALUES(%s,'tech_strengths',0,91,'resume',%s,%s)", (rid, str(rid_resume[0]), "이력서에 없는 문장입니다"))
    s = c.get(f"/api/admin/results/{db.aid}/summary").json()
    src = {x["n"]: x for x in s["s3"]["resume_sources"]}
    assert src[90]["found"] and src[90]["field"] == "기술수행경험" and src[90]["original"] == "정돌물류에서 Redis 대기열로 응답 지연을 40% 줄였습니다"
    assert "[회사1]" not in src[90]["original"]                                                                   # 원문 구간 그대로(가린 글을 거꾸로 바꾸지 않는다)
    assert src[91]["found"] is False and src[91]["original"] is None                                              # 찾지 못하면 지어내지 않는다
    html = c.get(f"/admin/results/{db.aid}/summary").text
    assert "resume_sources" in html and "이력서 원문" in html
    anon = TestClient(create_app(orch, start_watcher=False))
    assert anon.get(f"/api/admin/results/{db.aid}/summary").status_code == 401                                   # 관리자만


# ---------------------------------------------------------------------------------------------------- RC-47
def test_RC47_resume_unit_vectors_from_another_embed_model_are_not_mixed(seeded, monkeypatch):
    from app.s0 import retrieve, units as U
    from test_s0 import submitted
    monkeypatch.setattr(router.fake, "respond", REAL)
    aid, _ = submitted(seeded)
    U.build(seeded, aid)
    rows = U.units(seeded, aid)
    assert rows and all(m == embed_check.query_model() for (m,) in seeded.execute(
        "SELECT embed_model FROM resume_text_units WHERE application_id=%s AND embedding IS NOT NULL", (aid,)).fetchall())   # 모델 이름이 단위마다 기록된다
    req = [{"id": "R1", "text": rows[0]["text"]}]
    notes = []
    retrieve.requirement_to_resume(seeded, aid, req, rows, notes)
    assert embed_check.CODE not in notes
    seeded.execute("UPDATE resume_text_units SET embed_model='other-embed' WHERE unit_id=%s", (rows[0]["unit_id"],))
    seeded.execute("DELETE FROM resume_evidence WHERE application_id=%s", (aid,))
    notes = []
    out = retrieve.requirement_to_resume(seeded, aid, req, rows, notes)
    assert embed_check.CODE in notes
    assert all(h["vec_rank"] is None for h in out["R1"] if h["unit_id"] == rows[0]["unit_id"])                  # 다른 모델 벡터는 비교하지 않는다(BM25 쪽만)
    with pytest.raises(embed_check.EmbedModelMismatch):
        monkeypatch.setitem(settings()["corpus"], "embed_model", "other-embed")
        embed_check.check_corpus(seeded, aid)                                                                    # 코퍼스 청크(bge-m3)와 질의 모델이 다르면 멈춘다

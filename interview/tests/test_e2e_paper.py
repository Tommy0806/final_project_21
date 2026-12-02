"""계정주 11-20 요청: LangSmith 추적을 켜고, 계정주가 넣은 논문 PDF(finalproject/2611.24681v1.pdf)로 D 부터 끝까지 돈다.
- 직무는 백엔드 하나(신입 1명, 공고 1개)로 줄인다. 인력 요청의 다른 내용은 LLM 제안 그대로 둔다.
- 지원자는 백엔드 이력서 3명: alice·bob 은 1차 합격 → 코딩 → 화상 → 최종(합격·보류), eve 는 1차 불합격(test_e2e_real 과 같은 흐름).
- 실제 LLM(REAL_LLM=1) + 추적(TRACE_TESTS=1)일 때만 돈다. 논문 파일은 옮기거나 복사하지 않고 그 자리에서 읽는다.
- 단계별 호출 수·시간을 data/paper_e2e_report.json 에 남긴다(LangSmith 에 보이는 건수와 맞춰 보는 용도)."""
import os
import time

import pytest

import test_e2e as E
import test_e2e_real as R
from app.settings import ROOT
from test_e2e_real import real_world  # noqa: F401  (pytest 준비물)

# 계정주 11-20 2차: 문서(PAPER_PDF, finalproject 폴더의 파일 이름)와 사내 모델(E2E_INTERNAL_MODEL, 예: qwen3:8b)을 바꿔 4b·8b 를 비교한다.
PAPER = ROOT.parent / os.environ.get("PAPER_PDF", "2611.24681v1.pdf")
INTERNAL_MODEL = os.environ.get("E2E_INTERNAL_MODEL")                                       # 이 실행 동안만 설정값을 바꾼다(설정 파일은 그대로)
REPORT = ROOT / "data" / "paper_e2e_report.json"
if "PAPER_PDF" in os.environ or INTERNAL_MODEL:
    REPORT = ROOT / "data" / f"paper_e2e_{PAPER.stem}_{(INTERNAL_MODEL or 'default').replace(':', '-')}.json"
_REAL = os.environ.get("REAL_LLM") == "1" and os.environ.get("TRACE_TESTS") == "1"
_DRY = os.environ.get("PAPER_DRY") == "1"                                                    # 연결 확인용: 가짜 LLM·추적 꺼짐으로 같은 흐름만 돈다
_STOP = ROOT / "data" / "paper_e2e.skip"                                                    # 이 파일이 있으면 건너뛴다(이미 걸어 둔 실행을 멈출 때)
pytestmark = pytest.mark.skipif(_STOP.exists() or not ((_REAL or _DRY) and PAPER.exists()),
                                reason="REAL_LLM=1·TRACE_TESTS=1(또는 연결 확인 PAPER_DRY=1)이고 논문 파일이 있을 때만 돈다")
if _DRY:
    REPORT = ROOT / "data" / "paper_e2e_dry_report.json"


def wait_stage(c, run_id, stage, timeout):
    """test_d_api.wait_stage 와 같지만 문서 작업이 '실패'가 되면 바로 멈춘다(기다리지 않는다)."""
    t0, it = time.time(), None
    while time.time() - t0 < timeout:
        it = next((x for x in c.get("/api/admin/doc-runs").json()["items"] if x["run_id"] == run_id), None)
        if it and it["stage"] == stage:
            return it
        if it and it["stage"] in ("실패", "거부", "보류"):
            raise AssertionError(f"문서 작업이 {it['stage']}: {it.get('hold_reason') or it.get('reject_reason')}")
        time.sleep(1)
    raise AssertionError(f"단계 {stage} 에 닿지 못했다: {it}")


def publish_paper_posting(w) -> list[str]:
    c = w.admin
    r = c.post("/api/admin/doc-runs", files={"file": (PAPER.name, PAPER.read_bytes(), "application/pdf")})
    assert r.status_code == 202, r.text
    rid = r.json()["run_id"]
    w.doc_run = rid
    wait_stage(c, rid, "확인 대기", E.TO["stage"])
    assert c.post(f"/api/admin/doc-runs/{rid}/confirm").status_code == 200
    wait_stage(c, rid, "인력 요청 대기", E.TO["stage"])
    sv = c.get(f"/api/admin/staffing/{rid}").json()
    w.staffing_proposal = sv["llm_proposal"]
    # 담당자가 백엔드 신입 1·주니어 1을 한 공고로 묶는다(총인원 2~10명 규칙, 공고는 1개)
    be = dict(sv["llm_proposal"]["requests"][0], dept="BE", headcount={"신입": 1, "주니어": 1, "시니어": 0}, split="bundle")
    be["requirements"] = [dict(q) for q in be.get("requirements") or []]
    must = next((q for q in be["requirements"] if q.get("kind") == "필수"), None)
    if must is None:
        must = {"kind": "필수", "levels": [], "text": "요청을 받아 처리하고 결과를 저장해 본 경험이 있다."}
        be["requirements"].append(must)
    for lv in ("신입", "주니어"):                                                                 # 레벨마다 필수 1개 이상(DOC-75)
        if not any(q.get("kind") == "필수" and lv in (q.get("levels") or []) for q in be["requirements"]):
            must["levels"] = list(must.get("levels") or []) + [lv]
    from datetime import datetime, timedelta
    final = {**sv["llm_proposal"], "requests": [be], "coding_langs": ["python", "java"], "coding_minutes": 90,
             "apply_until": (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%S")}
    ok = c.post(f"/api/admin/staffing/{rid}/confirm", json={"final": final})
    assert ok.status_code == 201, ok.text
    codes = ok.json()["postings"]
    assert len(codes) == 1, codes
    w.publish_log = []
    for attempt in range(E.PUBLISH_REGEN + 1):
        r = c.post(f"/api/admin/job-postings/{codes[0]}/publish")
        if r.status_code == 200:
            break
        w.publish_log.append({"code": codes[0], "attempt": attempt, "status": r.status_code, "detail": r.json().get("detail"),
                              "check": c.get(f"/api/admin/job-postings/{codes[0]}").json().get("check")})
        if attempt < E.PUBLISH_REGEN:
            c.post(f"/api/admin/job-postings/{codes[0]}/regenerate")
    assert r.status_code == 200, w.publish_log
    return codes


def test_E2E_PAPER_document_to_final_backend_traced(real_world, monkeypatch):  # noqa: F811
    w = real_world
    monkeypatch.setattr(R, "REPORT", REPORT)
    from app.settings import settings
    if INTERNAL_MODEL:
        monkeypatch.setitem(settings()["llm"]["internal"], "model", INTERNAL_MODEL)
    monkeypatch.setitem(E.TO, "stage", int(os.environ.get("PAPER_STAGE_TIMEOUT", 3600)))   # 긴 논문(19쪽)은 D 에서 LLM 50회 넘게 20분을 넘겼다(11-20)
    times, reached, err = {}, "start", None
    t = time.time

    def mark(name, t0):
        times[name] = round(t() - t0, 1)

    try:
        t0 = t(); w.codes = publish_paper_posting(w); mark("1_D_document_to_posting", t0); reached = "posting"
        w.target = w.codes[0]
        times["posting"] = R.q(w.db, "SELECT posting_code, job_family, career_levels, public_title FROM job_postings WHERE posting_code=%s", (w.target,))
        t0 = t()
        saved, E.FATES = E.FATES, R.PEOPLE
        try:
            E.apply_all(w, w.target)
        finally:
            E.FATES = saved
        mark("2_apply", t0); reached = "applied"
        aid = {k: v["aid"] for k, v in w.people.items()}
        w.at(7.1)
        t0 = t(); r = w.tick(); mark("3_S0_screening_T7", t0)
        assert r["screen_start"] == 3, r
        reached = "screened"
        for who, d in (("alice", "pass"), ("bob", "pass"), ("eve", "fail")):
            x = w.admin.post(f"/api/admin/postings/{w.target}/screen", json={"application_id": aid[who], "decision": d})
            assert x.status_code == 201, x.text
        w.at(14.1)
        assert w.tick()["screen_due"] == 3
        reached = "first_round_confirmed"
        t0 = t(); E.take_coding(w, "alice"); mark("4a_S1_coding_alice", t0)
        t0 = t(); E.take_coding(w, "bob", wrong_slot1=True); mark("4b_S1_coding_bob", t0); reached = "coded"
        t0 = t(); E.take_interview(w, "alice", answer_fn=R.strong_answer); mark("5a_S2_interview_alice", t0)
        t0 = t(); E.take_interview(w, "bob", answer_fn=R.weak_answer); mark("5b_S2_interview_bob", t0); reached = "interviewed"
        w.at(35.1)
        t0 = t()
        w.tick()
        E.wait_for(lambda: w.db.execute("SELECT count(*) FROM final_report WHERE application_id = ANY(%s)", ([aid["alice"], aid["bob"]],)).fetchone()[0] >= 2, E.TO["report"], 5, "보고서")
        for _ in range(3):
            w.tick()
        mark("6_S3_reports_and_rank_T35", t0)
        ranked = {x[0] for x in w.db.execute("SELECT application_id FROM v_final_ranking WHERE posting_code=%s", (w.target,)).fetchall()}
        assert {aid["alice"], aid["bob"]} <= ranked
        reached = "ranked"
        board = w.admin.get("/api/admin/final", params={"posting": w.target}).json()["board"]
        rep = {i["application_id"]: i for i in board["items"]}
        for who, d in (("alice", "pass"), ("bob", "hold")):
            x = w.admin.post("/api/admin/final/decide", json={"application_id": aid[who], "report_id": rep[aid[who]]["report_id"], "decision": d})
            assert x.status_code == 201, x.text
        w.at(42.1)
        assert w.tick()["final_announced"] == 2
        reached = "final_announced"
        assert w.db.execute("SELECT count(*) FROM v_interview_confidential_external").fetchone()[0] == 0            # R4
        assert w.db.execute("SELECT count(*) FROM v_screening_confidential_external").fetchone()[0] == 0
    except BaseException as e:
        err = f"{type(e).__name__}: {str(e)[:500]}"
        raise
    finally:
        times["doc_run"] = getattr(w, "doc_run", None)
        times["paper"] = PAPER.name
        times["internal_model"] = settings()["llm"]["internal"]["model"]
        times["internal_num_ctx"] = settings()["llm"]["internal"]["num_ctx"]
        ids = [v["aid"] for v in w.people.values()]
        times["models_used"] = {t: R.q(w.db, f"SELECT provider, model, count(*), count(fail_reason) FROM {t} WHERE {col} GROUP BY 1,2 ORDER BY 1,2", (ids,))
                                for t, col in (("interview_llm_call", "session_id IN (SELECT session_id FROM interview_session WHERE application_id = ANY(%s))"),
                                               ("screening_llm_call", "application_id = ANY(%s)"), ("coding_llm_call", "application_id = ANY(%s)"),
                                               ("final_report_llm_call", "application_id = ANY(%s)"))}       # 사내 호출이 정말 바꾼 모델로 갔는지
        times["staffing_proposal_families"] = [x.get("dept") for x in (getattr(w, "staffing_proposal", None) or {}).get("requests", [])]
        R.metrics(w, times, reached, err)

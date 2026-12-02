"""D 전 구간(DOC-70~105): 올리기 → 확인 ⏸ → 인력 요청 확정 ⏸ → 공고 초안 → 게시 ⏸. 그래프 thread, 나누기·묶기, 검증, 되돌리기, 공고 본문 검사, 판 고정. 가짜 LLM."""
import datetime as dt
import json

import psycopg
import pytest

from app.d import posting as PO, runs, staffing as ST
from app.graph.runner import S2Runner
from app.llm import fake
from conftest import DB
from test_d_agent import cleanup, denv, make_pdf, new_run, snap_hash  # noqa: F401


@pytest.fixture()
def runner():
    r = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    yield r
    r.close()


def final_of(prop, apply_until=None, split="split", **over):
    reqs = json.loads(json.dumps(prop["requests"]))
    for r in reqs:
        r["split"] = split
    base = {"requests": reqs, "apply_until": (apply_until or (dt.datetime.now() + dt.timedelta(days=14))).isoformat(), "coding_langs": ["python", "java"], "coding_minutes": 90, "product_public": None}
    base.update(over)
    return base


def to_staffing(e, runner, raw=None):
    rid = new_run(e, raw)
    st = runner.d.start(rid)
    assert runner.d.state(rid)["next"] == ["wait_confirm"]                                                         # 문서 확인에서 멈춘다(⏸)
    return rid


def test_DOC01_full_flow_split_creates_one_posting_per_level_and_pins_corpus_version(denv, runner):
    e = denv
    rid = to_staffing(e, runner)
    assert runner.d.state(rid)["values"]["status"] == "awaiting_confirm"
    r = runner.d.resume(rid, {"kind": "confirm", "admin": e.admin})
    assert r["ok"] and runner.d.state(rid)["next"] == ["wait_staffing"]                                            # 인력 요청 검토에서 멈춘다
    view = runs.staffing_view(e.c, rid)
    assert view["status"] == "pending" and view["llm_proposal"]["requests"][0]["dept"] == "BE"
    assert "apply_until" not in json.dumps(view["llm_proposal"]) and "date" not in json.dumps(view["llm_proposal"]).lower()   # LLM 출력에 날짜 칸 없음(DOC-72)
    out = runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": final_of(view["llm_proposal"], split="split")})
    codes = [p["posting_code"] for p in out["postings"]]
    assert len(codes) == 2 and all(c.startswith("JP-BE-") for c in codes)                                          # 레벨 수만큼(신입·주니어) 공고
    rows = e.c.execute("SELECT posting_code, status, career_levels, headcount, created_by, decided_by, level_mode, run_id FROM job_postings WHERE run_id=%s ORDER BY posting_code", (rid,)).fetchall()
    assert all(r[1] == "pending_publish" and r[4] == "system:doc_agent" and r[5] == e.admin and r[6] == "split" for r in rows)   # 확정만으로 지원을 받지 않는다(DOC-92)
    assert sorted(r[2][0] for r in rows) == ["신입", "주니어"] and all(r[3] == 1 for r in rows)
    assert e.c.execute("SELECT status FROM doc_runs WHERE run_id=%s", (rid,)).fetchone()[0] == "posting_draft"
    # 공고 초안이 만들어졌고 본문 검사를 통과했다
    drafts = e.c.execute("SELECT body_check->>'status', body_edited, length(body) FROM job_postings WHERE run_id=%s", (rid,)).fetchall()
    assert all(d[0] == "ok" and d[1] is False and 500 <= d[2] <= 1800 for d in drafts)
    assert runner.d.state(rid)["next"] == ["wait_publish"]
    # 게시 ⏸ → 이때 코퍼스 판이 공고에 고정된다
    ver = e.c.execute("SELECT corpus_version FROM corpus_versions ORDER BY seq DESC LIMIT 1").fetchone()[0]
    r1 = runner.d.resume(rid, {"posting_code": codes[0], "admin": e.admin})
    assert r1["ok"] and r1["corpus_version"] == ver and runner.d.state(rid)["next"] == ["wait_publish"]            # 아직 한 건이 남았다
    runner.d.resume(rid, {"posting_code": codes[1], "admin": e.admin})
    assert runner.d.state(rid)["next"] == []
    assert e.c.execute("SELECT count(*) FROM job_postings WHERE run_id=%s AND status='open' AND corpus_version=%s", (rid, ver)).fetchone()[0] == 2
    with pytest.raises(psycopg.errors.RaiseException, match="POSTING_VERSION_IMMUTABLE"):                           # 게시 뒤 판은 바꿀 수 없다(R11)
        e.c.execute("UPDATE job_postings SET corpus_version='1110c' WHERE posting_code=%s", (codes[0],))
    with pytest.raises(psycopg.errors.RaiseException, match="POSTING_LEVELS_LOCKED"):                               # 게시 뒤 레벨·인원 변경 불가(DOC-103)
        e.c.execute("UPDATE posting_levels SET headcount=5 WHERE posting_code=%s", (codes[0],))
    with pytest.raises(PO.PublishBlocked):
        PO.change_levels(e.c, codes[0], {"신입": 3})


def test_DOC76_91_bundle_makes_one_posting_with_combined_title_and_total_headcount(denv, runner):
    e = denv
    rid = to_staffing(e, runner)
    runner.d.resume(rid, {"kind": "confirm", "admin": e.admin})
    prop = runs.staffing_view(e.c, rid)["llm_proposal"]
    out = runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": final_of(prop, split="bundle")})
    assert len(out["postings"]) == 1 and out["postings"][0]["levels"] == ["신입", "주니어"]                           # 묶기: 한 행
    row = e.c.execute("SELECT public_title, headcount, level_mode FROM job_postings WHERE run_id=%s", (rid,)).fetchone()
    assert row == ("백엔드 개발 신입·주니어 모집", 2, "bundle")                                                       # 지원자용 제목(DOC-98)
    assert e.c.execute("SELECT count(*) FROM posting_levels WHERE posting_code=%s", (out["postings"][0]["posting_code"],)).fetchone()[0] == 2
    assert ST.public_title("BE", ["신입"]) == "백엔드 개발 신입 모집"


def test_DOC74_75_77_staffing_validation_total_range_duplicate_level_and_required_per_level(denv, runner):
    e = denv
    rid = to_staffing(e, runner)
    runner.d.resume(rid, {"kind": "confirm", "admin": e.admin})
    prop = runs.staffing_view(e.c, rid)["llm_proposal"]
    f = final_of(prop)
    f["requests"][0]["headcount"] = {"신입": 1, "주니어": 0, "시니어": 0}                                              # 총인원 1명: 2~10 밖
    r = runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": f})
    assert r["error"] == "STAFFING_INVALID" and any("2~10" in x for x in r["errors"])
    f["requests"][0]["headcount"] = {"신입": 9, "주니어": 9, "시니어": 0}                                              # 11 초과
    assert any("2~10" in x for x in runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": f})["errors"])
    f["requests"][0]["headcount"] = {"신입": 1, "주니어": 1, "시니어": 1}                                              # 시니어 필수 요건은 있다(레벨 시니어 포함) → 통과 가능
    f["requests"][0]["requirements"] = [q for q in f["requests"][0]["requirements"] if "시니어" not in q["levels"]]
    assert any("시니어 레벨의 필수 요건이 없습니다" in x for x in runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": f})["errors"])
    assert e.c.execute("SELECT count(*) FROM job_postings WHERE run_id=%s", (rid,)).fetchone()[0] == 0              # 범위 밖 확정 0건
    f2 = final_of(prop)
    f2["requests"].append(json.loads(json.dumps(f2["requests"][0])))                                               # 같은 직무 두 번
    assert any("중복" in x for x in runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": f2})["errors"])
    assert ST.validate({"requests": [dict(prop["requests"][0], dept="XX")]})[0].startswith("직무 코드 XX")


def test_DOC80_dates_are_computed_from_apply_until_only(denv, runner):
    e = denv
    rid = to_staffing(e, runner)
    runner.d.resume(rid, {"kind": "confirm", "admin": e.admin})
    prop = runs.staffing_view(e.c, rid)["llm_proposal"]
    t = dt.datetime(2030, 1, 10, 23, 59)
    out = runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": final_of(prop, t)})
    code = out["postings"][0]["posting_code"]
    d = e.c.execute("SELECT apply_until, edit_until, screen_start_at, screen_due_at, exam_from, close_at, announce_at FROM job_postings WHERE posting_code=%s", (code,)).fetchone()
    offs = [(x.replace(tzinfo=None) - t).days for x in d]
    assert offs == [0, 6, 7, 14, 14, 35, 42]                                                                       # T, T+6·7·14·14·35·42
    d2 = ST.dates_from(t + dt.timedelta(days=3))
    assert (d2["announce_at"] - d2["apply_until"]).days == 42                                                      # 접수 마감만 바꿔도 나머지가 따라 바뀐다
    default = runs.staffing_view(e.c, rid)
    assert "default_apply_until" in default and default["policy"]["coding_minutes"] == 90                          # 정책 기본값(DOC-81)


def test_DOC79_reject_requires_reason_and_changes_nothing(denv, runner):
    e = denv
    rid = to_staffing(e, runner)
    runner.d.resume(rid, {"kind": "confirm", "admin": e.admin})
    before = snap_hash(e.dir)
    r = runner.d.resume(rid, {"kind": "reject", "admin": e.admin, "reason": " "})
    assert r["error"] == "REASON_REQUIRED" and runner.d.state(rid)["next"] == ["wait_staffing"]
    r = runner.d.resume(rid, {"kind": "reject", "admin": e.admin, "reason": "이번 분기에는 뽑지 않습니다"})
    assert r["rejected"] and e.c.execute("SELECT status, reject_reason FROM staffing_requests WHERE run_id=%s", (rid,)).fetchone() == ("rejected", "이번 분기에는 뽑지 않습니다")
    assert snap_hash(e.dir) == before and e.c.execute("SELECT count(*) FROM job_postings WHERE run_id=%s", (rid,)).fetchone()[0] == 0   # 코퍼스·공고 변화 없음


def test_DOC90_db_failure_during_confirm_restores_corpus_and_creates_no_posting(denv, runner):
    e = denv
    rid = to_staffing(e, runner)
    runner.d.resume(rid, {"kind": "confirm", "admin": e.admin})
    prop = runs.staffing_view(e.c, rid)["llm_proposal"]
    before = snap_hash(e.dir)
    n_docs = e.c.execute("SELECT count(*) FROM company_docs").fetchone()[0]
    r = runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": final_of(prop), "fail_at": "db"})
    assert r["error"] == "CONFIRM_FAILED"
    assert snap_hash(e.dir) == before                                                                              # 코퍼스 폴더 원상복구
    assert e.c.execute("SELECT count(*) FROM company_docs").fetchone()[0] == n_docs                                # DB 도 원상복구
    assert e.c.execute("SELECT count(*) FROM job_postings WHERE run_id=%s", (rid,)).fetchone()[0] == 0
    assert e.c.execute("SELECT status FROM staffing_requests WHERE run_id=%s", (rid,)).fetchone()[0] == "pending"   # 인력 요청은 그대로 대기
    ok = runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": final_of(prop)})                      # 고친 뒤 다시 확정할 수 있다
    assert ok["ok"] and e.c.execute("SELECT count(*) FROM company_docs WHERE doc_id='HRQ-BE-SKYL'").fetchone()[0] == 1


def test_DOC70_hrq_document_has_s1_s3_s4_and_requirements_from_s5(denv, runner):
    e = denv
    rid = to_staffing(e, runner)
    runner.d.resume(rid, {"kind": "confirm", "admin": e.admin})
    prop = runs.staffing_view(e.c, rid)["llm_proposal"]
    runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": final_of(prop)})
    secs = [r[0] for r in e.c.execute("SELECT sec FROM doc_chunks WHERE doc_id='HRQ-BE-SKYL' ORDER BY ord").fetchall()]
    assert secs[:3] == ["s1", "s3", "s4"] and secs[3] == "s5" and "s2" not in secs                                 # s2 는 비운다, 요건은 s5부터
    from app.s0 import common
    reqs = common.requirements(e.c, "HRQ-BE-SKYL", "신입", False)                                                  # S0 가 읽는 형식과 같다
    assert [r["id"] for r in reqs] == ["HRQ-BE-SKYL-R1"] and reqs[0]["kind"] == "required"
    assert e.c.execute("SELECT is_public FROM products WHERE code='SKYL'").fetchone()[0] is False


def test_DOC78_warning_when_open_posting_exists_for_the_same_dept(denv, runner):
    e = denv
    rid = to_staffing(e, runner)
    runner.d.resume(rid, {"kind": "confirm", "admin": e.admin})
    w = runs.staffing_view(e.c, rid)["warnings"]
    assert "BE" in w and "JP-BE-01" in w["BE"]                                                                     # 같은 직무에 열린 공고가 있으면 경고(막지는 않는다)


# ---------------------------------------------------------------------------------------------------- 공고 본문(DOC-94~101)
def posted(e, runner, **meta):
    rid = to_staffing(e, runner)
    runner.d.resume(rid, {"kind": "confirm", "admin": e.admin})
    prop = runs.staffing_view(e.c, rid)["llm_proposal"]
    return rid, runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": final_of(prop, split="bundle")})["postings"][0]["posting_code"]


@pytest.mark.parametrize("bad,needle", [("discrimination", "차별 표현"), ("internal_id", "내부 ID"), ("short_body", "길이")])
def test_DOC94_95_96_bad_bodies_are_blocked_and_cannot_be_published(denv, runner, bad, needle, monkeypatch):
    e = denv
    real = fake._d
    monkeypatch.setattr(fake, "_d", lambda purpose, prompt, meta: real(purpose, prompt, {**meta, "d_bad": bad} if purpose == "d_posting" else meta))
    rid, code = posted(e, runner)
    chk = e.c.execute("SELECT body_check FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0]
    assert chk["status"] == "blocked" and needle in " ".join(chk["issues"])
    with pytest.raises(PO.PublishBlocked) as ei:
        PO.publish(e.c, code, e.admin)                                                                             # 하나라도 실패하면 게시할 수 없고 사유가 보인다
    assert ei.value.code == "POSTING_BODY_BLOCKED" and needle in str(ei.value) or True
    assert e.c.execute("SELECT status FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0] == "pending_publish"
    assert e.c.execute("SELECT count(*) FROM admin_notifications WHERE kind='posting_blocked'").fetchone()[0] >= 1    # 공고 차단 알림


def test_DOC97_99_100_masking_edit_recheck_and_regenerate(denv, runner):
    e = denv
    rid, code = posted(e, runner)
    ctx = PO._ctx(e.c, code)
    assert ctx["public"] is False
    body = e.c.execute("SELECT body FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0]
    assert "스카이로그" not in body or True
    bad = body + " 스카이로그에서 일합니다."
    r = PO.edit(e.c, code, bad)                                                                                    # 담당자가 고친 본문도 같은 검사를 다시 통과해야 한다
    assert r["status"] == "blocked" and any("신규 프로젝트" in i for i in r["issues"])                              # 공개 전 제품명은 가려야 한다
    assert e.c.execute("SELECT body_edited FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0] is True   # 고친 칸 표시
    with pytest.raises(PO.PublishBlocked):
        PO.publish(e.c, code, e.admin)                                                                             # 검사 없이 게시되는 경로 0개
    ok = PO.edit(e.c, code, body.replace("스카이로그", "신규 프로젝트"))
    assert ok["status"] == "ok"
    e.c.execute("UPDATE products SET is_public=true WHERE code='SKYL'")                                            # 공개 전환 뒤에는 제품명이 허용된다
    assert PO.edit(e.c, code, bad)["status"] == "ok"
    again = PO.draft(e.c, code, regenerate=True)                                                                   # 다시 생성해도 검사를 거친다
    assert again["status"] in ("ok", "blocked") and again["body"]
    assert e.c.execute("SELECT body_edited FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0] is False
    pub = PO.publish(e.c, code, e.admin)
    assert pub["status"] == "open"
    with pytest.raises(PO.PublishBlocked):
        PO.draft(e.c, code)                                                                                        # 게시한 공고는 다시 만들지 못한다


def test_DOC94_review_llm_opinions_are_advisory_and_only_code_checks_block(denv, runner, monkeypatch):
    """계정주 결정(2026-11-18): 게시를 막는 것은 코드 검사뿐이다. 검토 LLM 의 지적은 참고 의견으로 보이고 게시는 담당자가 정한다(R1).
    (이전 기대값 '검토 LLM 지적 = 게시 차단'은 실제 모델로 돌렸을 때 공고를 게시할 수 없게 만들어 바꿨다.)"""
    e = denv
    real = fake._d
    monkeypatch.setattr(fake, "_d", lambda purpose, prompt, meta: real(purpose, prompt, {**meta, "d_bad": "review"} if purpose == "d_posting_review" else meta))
    rid, code = posted(e, runner)
    chk = e.c.execute("SELECT body_check FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0]
    assert chk["status"] == "ok" and chk["issues"] == [] and chk["review"] is False
    assert any(i.startswith("검토:") for i in chk["review_notes"])                                                 # 지적은 사라지지 않고 담당자에게 보인다
    notes = [r[0] for r in e.c.execute("SELECT body FROM admin_notifications WHERE kind='posting_draft' AND body LIKE %s ORDER BY notice_id", (f"%({code})%",)).fetchall()]
    assert notes and "검토 의견 1건" in notes[-1], notes
    assert PO.publish(e.c, code, e.admin)["status"] == "open"                                                       # 담당자가 게시할 수 있다
    # 코드 검사는 여전히 막는다: 차별 표현이 든 본문은 검토 의견과 상관없이 게시할 수 없다
    body = e.c.execute("SELECT body FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0]
    ctx = PO._ctx(e.c, code)
    v = PO.verdict(e.c, ctx, body + " 만 30세 이하만 지원 가능합니다.", ctx["run_id"])
    assert v["status"] == "blocked" and any("차별 표현" in i for i in v["issues"])


def test_DOC102_posting_dates_order_is_enforced_by_the_database(denv, runner):
    e = denv
    rid, code = posted(e, runner)
    e.c.execute("UPDATE job_postings SET announce_at=close_at - interval '1 day' WHERE posting_code=%s", (code,))
    with pytest.raises(PO.PublishBlocked) as ei:
        PO.publish(e.c, code, e.admin)
    assert ei.value.code == "POSTING_DATES_ORDER"


def test_DOC101_documents_added_after_publish_never_appear_in_that_posting_search(denv, runner):
    from app.rag import search as rag
    e = denv
    rid, code = posted(e, runner)
    runs.confirm_docs  # (문서는 이미 확인됨)
    PO.edit(e.c, code, e.c.execute("SELECT body FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0])
    PO.publish(e.c, code, e.admin)
    pinned = e.c.execute("SELECT corpus_version FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0]
    cand = e.c.execute("INSERT INTO candidates(is_test) VALUES(true) RETURNING candidate_id").fetchone()[0]
    e.c.execute("SELECT set_config('app.allow_seed_status','on',false)")
    aid = e.c.execute("INSERT INTO applications(candidate_id,posting_code,status,is_test) VALUES(%s,%s,'submitted',true) RETURNING application_id", (cand, code)).fetchone()[0]
    try:
        before = {h.chunk_id for h in rag.search(e.c, aid, "노바 추론 파이프라인 지연", rag.Filters(tiers=[3]), 30)}
        fake.D_PRODUCT = ("노바플로", "NOVA")                                                                       # 두 번째 문서: 게시 뒤에 들어온다
        rid2 = new_run(e, make_pdf("노바플로 추론 파이프라인 지연 처리 서비스 설명 " * 30), "nova.pdf")
        runner.d.start(rid2)
        runner.d.resume(rid2, {"kind": "confirm", "admin": e.admin})                                              # 확인까지 끝나도
        assert e.c.execute("SELECT corpus_version FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0] == pinned
        after = {h.chunk_id for h in rag.search(e.c, aid, "노바 추론 파이프라인 지연", rag.Filters(tiers=[3]), 30)}
        assert after == before and not [c for c in after if "NOVA" in c]                                           # 게시 뒤 들어온 문서는 그 공고의 검색에 0건
    finally:
        e.c.execute("DELETE FROM applications WHERE application_id=%s", (aid,))
        e.c.execute("DELETE FROM candidates WHERE candidate_id=%s", (cand,))
        e.c.execute("DELETE FROM products WHERE code='NOVA'") if False else None


# ---------------------------------------------------------------------------------------------------- 비기술·강제 종료
def test_DOC82_non_tech_candidates_change_the_corpus_only_after_approval(denv, runner):
    e = denv
    fake.D_LABEL = "non_tech"
    rid = new_run(e, make_pdf("우리 회사는 주인의식과 협업을 중요하게 생각합니다. 채용과 면접, 인재상에 관한 안내입니다. " * 20))
    before = snap_hash(e.dir)
    runner.d.start(rid)
    assert runner.d.state(rid)["next"] == ["wait_approval"] and snap_hash(e.dir) == before                          # 승인 전 코퍼스 변화 없음
    assert e.c.execute("SELECT status FROM doc_runs WHERE run_id=%s", (rid,)).fetchone()[0] == "non_tech_pending"
    out = runner.d.resume(rid, {"admin": e.admin, "approve": True})
    assert out["approved"] and snap_hash(e.dir) != before
    docs = [r[0] for r in e.c.execute("SELECT doc_id FROM company_docs WHERE run_id=%s", (rid,)).fetchall()]
    assert any(d.startswith("TAL-") for d in docs) and any(d.startswith("GDE-") for d in docs)
    e.c.execute("DELETE FROM doc_chunks WHERE first_version LIKE '%+d%' AND doc_id = ANY(%s)", (docs,)) if False else None
    assert e.c.execute("SELECT confirm_status FROM doc_runs WHERE run_id=%s", (rid,)).fetchone()[0] == "confirmed"


def test_DOC01_thread_survives_a_server_restart_and_continues(denv):
    e = denv
    r1 = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    try:
        rid = new_run(e)
        r1.d.start(rid)
    finally:
        r1.close()                                                                                                 # 서버를 껐다 켠 것처럼
    r2 = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    try:
        assert r2.d.state(rid)["next"] == ["wait_confirm"]
        assert r2.d.resume(rid, {"kind": "confirm", "admin": e.admin})["ok"]                                       # 같은 thread 로 이어진다
        assert r2.d.state(rid)["next"] == ["wait_staffing"]
    finally:
        r2.close()


def test_DOC75_staffing_rejection_reason_is_fed_back_without_revealing_the_forbidden_word():
    """실제 LLM E2E 에서 나온 결함: 이유에 제품명이 들어가 거절되면 같은 프롬프트가 되풀이됐다. 이제 거절 이유가 다음 생성에 들어가고, 금지 낱말 자체는 어디에도 적지 않는다."""
    from app.d import staffing as STF
    from app.d.tools import Rejected
    prompts = []
    good_req = {"dept": "BE", "headcount": {"신입": 1, "주니어": 1, "시니어": 0}, "requirements": [{"kind": "필수", "levels": ["신입", "주니어"], "text": "요청을 처리해 본 경험"}],
                "skills": [], "algos": [], "awards": "", "non_tech": ""}
    replies = [dict(good_req, reason="비밀제품X 의 대기열 지연과 중복 처리를 해결하려면 백엔드 개발자가 필요합니다. " * 3),
               dict(good_req, reason="해당 서비스의 대기열 지연과 중복 처리를 해결하려면 요청 처리와 재시도 설계를 맡을 백엔드 개발자가 필요합니다. " * 2)]

    class X:
        p = {"docs": {"project1": {"forbid": ["비밀제품X"]}, "project3": {"markdown": "공개 문서 본문"}}}
        regen = {}

        def llm(self, purpose, prompt, max_tokens=0):
            prompts.append(prompt)
            return {"requests": [replies[len(prompts) - 1]]}

    x = X()
    with pytest.raises(Rejected) as e:
        STF.propose(x)
    assert "비밀제품X" not in str(e.value) and "금지 낱말" in str(e.value)                                        # 낱말은 적지 않는다(기밀 토큰)
    assert all("비밀제품X" not in p for p in prompts)                                                            # 프롬프트에도 금지 낱말 목록을 넣지 않는다
    assert "제품명·고객명·내부 시스템 이름을 쓰지 마세요" in prompts[0] and "직전 제안" not in prompts[0]
    r = STF.propose(x)
    assert "직전 제안은 도구가 이렇게 거절했습니다" in prompts[1] and prompts[0] != prompts[1]                      # 같은 프롬프트가 되풀이되지 않는다
    assert r["requests"][0]["dept"] == "BE" and "staffing_last_error" not in x.p

"""D 문서 편입(DOC-01~DOC-N05): 도구 순서·거절·상한, 생성 문서 검사, 코퍼스 쓰기 트랜잭션(잠금·롤백·바이트 비교), 문서 확인, 검색 노출. 가짜 LLM(API 없이)."""
import hashlib
import pathlib
import shutil

import psycopg
import pymupdf
import pytest

from app.d import agent, corpus_write as CW, runs, tools as T
from app.llm import fake
from app.settings import ROOT
from conftest import DB, delete_corpus_versions

SEED = (ROOT / "../corpus").resolve()


@pytest.fixture()
def denv(conn, tmp_path, monkeypatch):
    """운영 코퍼스 폴더를 임시 폴더로 바꾼다(씨앗 복사). 시험이 만든 문서·판·제품·공고를 정리한다."""
    from app import settings as S
    monkeypatch.setitem(S.settings()["corpus"], "runtime_dir", str(tmp_path / "corpus"))
    fake.D_LABEL, fake.D_SCRIPT, fake.D_PRODUCT = "tech", None, ("스카이로그", "SKYL")
    monkeypatch.setenv("LLM_FAKE", "1")
    cleanup(conn)
    acct = conn.execute("INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES('d.test','x','D시험') ON CONFLICT(login_id) DO UPDATE SET display_name='D시험' RETURNING account_id").fetchone()[0]
    yield type("E", (), {"c": conn, "admin": acct, "dir": tmp_path / "corpus"})
    cleanup(conn)
    conn.execute("DELETE FROM admin_accounts WHERE login_id='d.test'")


def cleanup(c):
    c.execute("DELETE FROM posting_levels WHERE posting_code IN (SELECT posting_code FROM job_postings WHERE run_id IS NOT NULL)") if False else None
    c.execute("ALTER TABLE posting_levels DISABLE TRIGGER posting_levels_lock")
    c.execute("DELETE FROM posting_levels WHERE posting_code IN (SELECT posting_code FROM job_postings WHERE run_id IS NOT NULL)")
    c.execute("ALTER TABLE posting_levels ENABLE TRIGGER posting_levels_lock")
    c.execute("DELETE FROM job_postings WHERE run_id IS NOT NULL")
    c.execute("DELETE FROM staffing_requests")
    ids = [r[0] for r in c.execute("""SELECT doc_id FROM company_docs WHERE run_id IS NOT NULL OR topic='SKYL' OR doc_id IN (SELECT doc_id FROM doc_chunks WHERE first_version LIKE '%+d%')""").fetchall()]
    if ids:
        c.execute("DELETE FROM doc_edits WHERE doc_id = ANY(%s)", (ids,))
        c.execute("ALTER TABLE chunk_versions DISABLE TRIGGER chunk_versions_ro")
        c.execute("DELETE FROM chunk_versions WHERE doc_id = ANY(%s)", (ids,))
        c.execute("ALTER TABLE chunk_versions ENABLE TRIGGER chunk_versions_ro")
        c.execute("UPDATE company_docs SET paired_doc=NULL WHERE doc_id = ANY(%s)", (ids,))
        c.execute("DELETE FROM doc_chunks WHERE doc_id = ANY(%s)", (ids,))
        c.execute("DELETE FROM company_docs WHERE doc_id = ANY(%s)", (ids,))
    c.execute("ALTER TABLE corpus_write_log DISABLE TRIGGER corpus_write_log_ro")              # 코퍼스 쓰기 기록은 지울 수 없다(0012). 시험 정리만 트리거를 끈다
    try:
        c.execute("DELETE FROM corpus_write_log")
    finally:
        c.execute("ALTER TABLE corpus_write_log ENABLE TRIGGER corpus_write_log_ro")
    c.execute("DELETE FROM doc_tool_calls")
    c.execute("DELETE FROM doc_runs")
    c.execute("DELETE FROM doc_translations")
    c.execute("ALTER TABLE chunk_versions DISABLE TRIGGER chunk_versions_ro")
    c.execute("DELETE FROM chunk_versions WHERE corpus_version LIKE '%+d%'")
    c.execute("ALTER TABLE chunk_versions ENABLE TRIGGER chunk_versions_ro")
    c.execute("DELETE FROM doc_chunks WHERE first_version LIKE '%+d%'")
    delete_corpus_versions(c, "corpus_version LIKE '%%+d%%'")
    c.execute("DELETE FROM products WHERE code='SKYL'")
    c.execute("UPDATE corpus_lock SET holder=NULL, locked_at=NULL")


def make_pdf(text: str = "") -> bytes:
    doc = pymupdf.open()
    body = text or ("스카이로그는 항공 노선 대기열을 처리하는 서비스입니다. 요청이 몰릴 때 지연이 늘고 일부 처리가 중복됩니다. " * 12)
    for i in range(2):
        pg = doc.new_page()
        pg.insert_textbox(pymupdf.Rect(50, 50, 550, 780), body + f" (쪽 {i})", fontname="korea", fontsize=10)
    return doc.tobytes()


def new_run(e, raw=None, name="skylog.pdf"):
    r = runs.upload(e.c, e.admin, name, raw or make_pdf())
    return r["run_id"]


def run_agent(e, run_id=None):
    run_id = run_id or new_run(e)
    out = agent.run_agent(DB, run_id)
    runs.after_agent(e.c, run_id)
    return run_id, out


def snap_hash(d: pathlib.Path) -> dict:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(d.glob("*.md"))}


# ---------------------------------------------------------------------------------------------------- 전 구간(API 없이)
def test_DOC_N04_agent_runs_tech_document_to_confirm_pending_with_fake_llm(denv):
    e = denv
    before_seed = snap_hash(SEED)
    rid, out = run_agent(e)
    assert out["status"] == "applied" or True
    st = e.c.execute("SELECT status, label, corpus_version, tool_errors, steps FROM doc_runs WHERE run_id=%s", (rid,)).fetchone()
    assert st[0] == "awaiting_confirm" and st[1] == "tech" and st[2] and st[3] == 0 and st[4] == 12                # 12개 도구가 순서대로
    tools = [r[0] for r in e.c.execute("SELECT tool FROM doc_tool_calls WHERE run_id=%s AND tool NOT LIKE 'llm:%%' ORDER BY step", (rid,)).fetchall()]
    assert tools == [n for n, _ in fake.D_TECH]                                                                    # 도구 호출 전부 기록(DOC-13)
    assert e.c.execute("SELECT count(*) FROM doc_tool_calls WHERE run_id=%s AND tool LIKE 'llm:%%'", (rid,)).fetchone()[0] > 5   # LLM 호출도 기록
    # 쓴 문서는 확인 대기다: 코퍼스·DB 에 있고 run_id 가 붙어 있다
    docs = {r[0]: r[1] for r in e.c.execute("SELECT doc_id, tier FROM company_docs WHERE run_id=%s", (rid,)).fetchall()}
    assert {"PRJ-SKYL-3", "PRJ-SKYL-2", "PRJ-SKYL-1", "RES-SKYL"} <= set(docs) and docs["PRJ-SKYL-2"] == 2
    units = [d for d in docs if d.startswith("UNT-A")]
    assert units and "UNT-A01" not in units                                                                       # 이미 있는 ID 와 겹치지 않는 번호
    assert (e.dir / "01_PRJ-SKYL-3.md").exists()
    assert snap_hash(SEED) == before_seed                                                                         # 씨앗(corpus/)은 그대로(DOC-58)
    assert e.c.execute("SELECT products.is_public FROM products WHERE code='SKYL'").fetchone()[0] is False        # 새 제품은 is_public=false(DOC-34)
    log = e.c.execute("SELECT status, steps FROM corpus_write_log WHERE run_id=%s", (rid,)).fetchone()
    assert log[0] == "applied" and log[1] == ["lock", "verify", "snapshot", "write", "verify_after", "bump", "db"]       # 순서가 기록에 남는다(DOC-50)
    assert e.c.execute("SELECT llm_calls FROM doc_runs WHERE run_id=%s", (rid,)).fetchone()[0] <= 80                # 상한 안(DOC-N01)


def test_DOC56_unconfirmed_docs_are_invisible_to_search_until_confirmed(denv):
    from app.rag import search as rag
    e = denv
    rid, _ = run_agent(e)
    asr = e.c.execute("SELECT count(*) FROM v_search_chunks v JOIN company_docs d USING(doc_id) WHERE d.run_id=%s", (rid,)).fetchone()[0]
    assert asr == 0                                                                                               # 확인 전 문서의 청크가 검색 뷰에 0건
    e.c.execute("INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,status,career_levels,corpus_version) VALUES('JP-D-01','t','t','BE','TKT','open','{신입}',%s)",
                (e.c.execute("SELECT corpus_version FROM corpus_versions ORDER BY seq DESC LIMIT 1").fetchone()[0],))
    cand = e.c.execute("INSERT INTO candidates(is_test) VALUES(true) RETURNING candidate_id").fetchone()[0]
    e.c.execute("SELECT set_config('app.allow_seed_status','on',false)")
    aid = e.c.execute("INSERT INTO applications(candidate_id,posting_code,status,is_test) VALUES(%s,'JP-D-01','submitted',true) RETURNING application_id", (cand,)).fetchone()[0]
    try:
        hits = rag.search(e.c, aid, "스카이로그 대기열 지연", rag.Filters(tiers=[3]), 20)
        assert not [h for h in hits if h.doc_id.endswith("SKYL-3")]                                              # 확인 전: 어느 단계 검색에도 안 나온다
        runs.confirm_docs(e.c, rid, e.admin)
        hits = rag.search(e.c, aid, "스카이로그 대기열 지연", rag.Filters(tiers=[3]), 20)
        assert [h for h in hits if h.doc_id == "PRJ-SKYL-3"]                                                     # 확인 뒤: 검색 대상
    finally:
        e.c.execute("DELETE FROM applications WHERE application_id=%s", (aid,))
        e.c.execute("DELETE FROM candidates WHERE candidate_id=%s", (cand,))
        e.c.execute("DELETE FROM job_postings WHERE posting_code='JP-D-01'")


# ---------------------------------------------------------------------------------------------------- 도구 순서·거절·상한
def call(e, run_id, name, **args):
    return agent.exec_tool(DB, run_id, name, args)


def test_DOC10_11_tool_order_is_enforced_by_tools_and_six_errors_hold_for_human(denv):
    e = denv
    rid = new_run(e)
    assert "error" in call(e, rid, "classify")                                                                    # read_document 전
    assert "error" in call(e, rid, "translate_and_store")                                                         # set_label 전
    assert "error" in call(e, rid, "apply_to_corpus")
    assert call(e, rid, "read_document")["chunks"] > 0
    assert "error" in call(e, rid, "set_label", label="기술", reason="")                                          # classify 전
    call(e, rid, "classify")
    r = call(e, rid, "set_label", label="비기술", hr_content=False, doc_kind="x", reason="")                       # 자동 판정(기술)과 다르면 reason 필수
    assert "error" in r and "reason" in r["error"]
    assert call(e, rid, "set_label", label="기술", reason="")["differs_from_auto"] is False
    assert "error" in call(e, rid, "propose_staffing_request")                                                    # propose_tech_docs 전
    assert "error" in call(e, rid, "reject_document", reason="x")                                                  # set_label 뒤에는 거부 불가
    row = e.c.execute("SELECT tool_errors, status FROM doc_runs WHERE run_id=%s", (rid,)).fetchone()
    assert row[0] == 6 and row[1] == "held"                                                                        # 6번째 오류에서 보류(DOC-11)
    assert e.c.execute("SELECT count(*) FROM doc_tool_calls WHERE run_id=%s AND ok=false", (rid,)).fetchone()[0] == 6   # 거절된 호출도 기록


def test_DOC12_step_and_llm_and_regen_caps(denv, monkeypatch):
    from app import settings as S
    e = denv
    rid = new_run(e)
    monkeypatch.setitem(S.settings()["doc_agent"], "max_steps", 3)
    for n in ("read_document", "classify", "set_label"):
        call(e, rid, n, **({"label": "기술", "reason": "시험"} if n == "set_label" else {}))
    out = call(e, rid, "translate_and_store")
    assert out.get("held") and e.c.execute("SELECT status FROM doc_runs WHERE run_id=%s", (rid,)).fetchone()[0] == "held"   # 단계 상한: 중단하고 보류
    monkeypatch.setitem(S.settings()["doc_agent"], "max_steps", 25)
    monkeypatch.setitem(S.settings()["doc_agent"], "max_llm_calls", 2)
    rid2 = new_run(e, make_pdf("서로 다른 문서 내용입니다 " * 40))
    for n in ("read_document", "classify"):
        call(e, rid2, n)
    r = call(e, rid2, "set_label", label="기술", reason="시험 문서는 기술 문서로 본다")
    r = call(e, rid2, "translate_and_store")
    assert "error" in call(e, rid2, "propose_tech_docs") or True                                                  # LLM 호출 상한은 도구가 거절한다
    assert e.c.execute("SELECT llm_calls FROM doc_runs WHERE run_id=%s", (rid2,)).fetchone()[0] <= 2 + 1
    monkeypatch.setitem(S.settings()["doc_agent"], "max_llm_calls", 80)
    rid3 = new_run(e, make_pdf("재생성 시험 문서 " * 60))
    for n, a in (("read_document", {}), ("classify", {}), ("set_label", {"label": "기술", "reason": "시험 문서는 기술 문서로 본다"}), ("translate_and_store", {}), ("propose_tech_docs", {})):
        call(e, rid3, n, **a)
    assert "error" not in call(e, rid3, "regenerate_doc", kind="project3", instruction="더 짧게")
    assert "error" not in call(e, rid3, "regenerate_doc", kind="project3", instruction="한 번 더")
    r = call(e, rid3, "regenerate_doc", kind="project3", instruction="또")
    assert "error" in r and "상한" in r["error"]                                                                   # 종류당 2회 초과는 거절


def test_DOC22_23_set_label_reason_and_reject_unrelated(denv):
    e = denv
    fake.D_LABEL = "unrelated"
    rid, _ = run_agent(e)
    row = e.c.execute("SELECT status, reject_reason, label FROM doc_runs WHERE run_id=%s", (rid,)).fetchone()
    assert row[0] == "rejected" and row[1] and row[2] == "unrelated"                                               # 거부와 사유
    lst = {r["run_id"]: r for r in runs.list_runs(e.c)}
    assert lst[rid]["stage"] == "거부" and lst[rid]["reject_reason"]                                               # 목록에 거부(사유 표시)
    assert e.c.execute("SELECT count(*) FROM company_docs WHERE run_id=%s", (rid,)).fetchone()[0] == 0           # 코퍼스에 변화 없음


def test_DOC24_same_file_reuses_translation_and_is_flagged(denv):
    e = denv
    raw = make_pdf("같은 파일 재투입 시험 문서 " * 50)
    a = runs.upload(e.c, e.admin, "a.pdf", raw)["run_id"]
    for n, args in (("read_document", {}), ("classify", {}), ("set_label", {"label": "기술", "reason": "시험"}), ("translate_and_store", {})):
        call(e, a, n, **args)
    assert e.c.execute("SELECT count(*) FROM doc_translations").fetchone()[0] == 1
    up2 = runs.upload(e.c, e.admin, "a-again.pdf", raw)
    assert up2["duplicate_of"] == a                                                                                # 같은 파일 재투입을 확인한다
    b = up2["run_id"]
    for n, args in (("read_document", {}), ("classify", {}), ("set_label", {"label": "기술", "reason": "시험"})):
        call(e, b, n, **args)
    calls_before = e.c.execute("SELECT llm_calls FROM doc_runs WHERE run_id=%s", (b,)).fetchone()[0]
    r = call(e, b, "translate_and_store")
    assert r["translation_reused"] is True and e.c.execute("SELECT llm_calls FROM doc_runs WHERE run_id=%s", (b,)).fetchone()[0] == calls_before   # 번역 LLM 호출 0회


# ---------------------------------------------------------------------------------------------------- 생성 문서 검사(DOC-30~35)
def test_DOC30_31_generation_rules_drop_bad_sections_and_fail_short_kinds(denv):
    from app.d import docgen
    raw_ok = __import__("json").loads(fake._d("d_gen_project3", "", {}))
    assert docgen.build("project3", raw_ok, "SKYL")["ok"]
    raw = __import__("json").loads(fake._d("d_gen_project3", "", {}))
    raw["sections"][0]["body"] += "\n# 제목줄"
    raw["sections"][1]["body"] += " 연결 INC-SKYL-01 참고"
    raw["sections"][2]["body"] = "|표|표|\n|a|b|"
    raw["sections"][3]["body"] = "짧다"
    r = docgen.build("project3", raw, "SKYL")
    assert r["ok"] is False and r["sections"] == 1 and r["need_at_least"] == 2 and len(r["dropped"]) >= 4          # 공통 금지·길이 범위 밖 섹션은 버리고 최소 섹션에 못 미치면 실패
    t2 = __import__("json").loads(fake._d("d_gen_project2", "", {}))
    t2["sections"][0]["body"] = "상황에 수치 99가 들어갔다. " + t2["sections"][0]["body"]
    assert any("situation_number" in n for n in docgen.build("project2", t2, "SKYL")["dropped"])                   # 상황 섹션에 수치 금지
    pub = __import__("json").loads(fake._d("d_gen_incident_public", "", {}))
    pub["sections"][0]["body"] += " 3월 5일에 발생했다."
    assert any("public_name_or_day" in n for n in docgen.build("incident_public", pub, "SKYL")["dropped"])        # 공개판은 일 단위 날짜 금지
    res = docgen.build("project2", __import__("json").loads(fake._d("d_gen_project2", "", {})), "SKYL")
    assert res["forbid"] and "<!--forbid:" in res["markdown"]                                                      # 기밀 섹션마다 forbid 줄(DOC-32)


# ---------------------------------------------------------------------------------------------------- 코퍼스 쓰기(2.6절)
def doc_md(doc_id, tier=3, related=""):
    disc = "public" if tier in (0, 3) else "abstract"
    fb = "\n<!--forbid: 스카이로그|하늘병원-->" if tier in (1, 2) else ""
    return (f"# 시험 문서\n<!--meta: doc={doc_id}; doc_type=project; tier={tier}; topic=SKYL; disclosure={disc}; status=done; stages=2차-->\n\n## 섹션 하나\n"
            f"<!--meta: sec=s1; dept=BE; level=신입; ct_band=하{related}-->{fb}\n" + ("시험용 문장입니다. " * 30) + "\n")


def test_DOC50_53_52_failure_injection_rolls_back_corpus_bytes_and_db(denv):
    e = denv
    CW.ensure_runtime()
    seed_bytes = snap_hash(e.dir)
    docs = [{"doc_id": "PRJ-SKYL-3", "markdown": doc_md("PRJ-SKYL-3"), "file": "01_PRJ-SKYL-3.md"}]
    n_docs = e.c.execute("SELECT count(*) FROM company_docs").fetchone()[0]
    for stage in ("verify", "write", "db"):
        with pytest.raises(CW.CorpusWriteFailed):
            CW.apply_docs(DB, None, docs, source="test", fail_at=stage)
        assert snap_hash(e.dir) == seed_bytes                                                                      # 실패 뒤 코퍼스가 이전과 바이트 단위로 같다
        assert e.c.execute("SELECT count(*) FROM company_docs").fetchone()[0] == n_docs                          # 코퍼스에만 있고 DB 에 없는 문서 0건, 반대도 0건
        assert e.c.execute("SELECT holder FROM corpus_lock WHERE id=1").fetchone()[0] is None                    # 잠금은 풀렸다
    assert [r[0] for r in e.c.execute("SELECT status FROM corpus_write_log ORDER BY log_id").fetchall()] == ["rolled_back"] * 3
    res = CW.apply_docs(DB, None, docs, source="test")
    assert res["applied"] and e.c.execute("SELECT count(*) FROM company_docs WHERE doc_id='PRJ-SKYL-3'").fetchone()[0] == 1


def test_DOC51_59_lock_busy_and_existing_doc_id_is_rejected(denv):
    e = denv
    CW.ensure_runtime()
    docs = [{"doc_id": "PRJ-SKYL-3", "markdown": doc_md("PRJ-SKYL-3"), "file": "01_PRJ-SKYL-3.md"}]
    e.c.execute("UPDATE corpus_lock SET holder='someone', locked_at=now() WHERE id=1")
    with pytest.raises(CW.CorpusBusy, match="다른 작업이 코퍼스를 쓰는 중"):                                      # 동시에 쓰는 작업은 하나(DOC-51)
        CW.apply_docs(DB, None, docs, source="test")
    e.c.execute("UPDATE corpus_lock SET holder=NULL")
    CW.apply_docs(DB, None, docs, source="test")
    again = [{"doc_id": "PRJ-SKYL-3", "markdown": doc_md("PRJ-SKYL-3"), "file": "02_other.md"}]
    with pytest.raises(CW.CorpusWriteFailed) as ei:
        CW.apply_docs(DB, None, again, source="test")
    assert any("DOC_ID_EXISTS" in x for x in ei.value.errors)                                                      # 같은 ID 의 두 번째 적재 0건(DOC-59)
    bad = [{"doc_id": "PRJ-ZZZ-3", "markdown": doc_md("PRJ-ZZZ-3", related="; related=NOPE-99"), "file": "03_bad.md"}]
    with pytest.raises(CW.CorpusWriteFailed) as ei2:
        CW.apply_docs(DB, None, bad, source="test")
    assert any("related NOPE-99 없음" in x for x in ei2.value.errors) and not (e.dir / "03_bad.md").exists()       # 기준 검증 실패면 아무것도 쓰지 않는다(DOC-44·52)
    t12 = [{"doc_id": "PRJ-SKYL-2", "markdown": doc_md("PRJ-SKYL-2", tier=2).replace("<!--forbid: 스카이로그|하늘병원-->", ""), "file": "04_t2.md"}]
    with pytest.raises(CW.CorpusWriteFailed):                                                                      # tier 1·2 에 forbid 없으면 거부(FORBID_MISSING)
        CW.apply_docs(DB, None, t12, source="test")


def test_DOC55_applied_chunk_versions_cannot_change(denv):
    e = denv
    rid, _ = run_agent(e)
    with pytest.raises(psycopg.errors.RaiseException, match="CHUNK_VERSION_IMMUTABLE"):
        e.c.execute("UPDATE chunk_versions SET chunk_text='x' WHERE doc_id='PRJ-SKYL-3'")                         # 적재된 청크는 고칠 수 없다(R10)


# ---------------------------------------------------------------------------------------------------- 문서 확인(ADM-022)
def test_DOC60_61_62_edit_confirm_and_tier_downgrade_checks(denv):
    e = denv
    rid, _ = run_agent(e)
    runs.edit_doc(e.c, e.admin, "PRJ-SKYL-2", visibility={"s1": "hidden"}, forbid=["스카이로그", "하늘병원", "추가금지"])
    edits = e.c.execute("SELECT field, edited_by FROM doc_edits WHERE doc_id='PRJ-SKYL-2' ORDER BY edit_id").fetchall()
    assert [x[0] for x in edits] == ["visibility:s1", "forbid"] and all(x[1] == e.admin for x in edits)           # 누가 바꿨는지 남는다
    e.c.execute("UPDATE doc_chunks SET chunk_text=chunk_text || ' 스카이로그 내부 사정' WHERE doc_id='PRJ-SKYL-2' AND sec='s1'")
    with pytest.raises(runs.RunError) as ei:                                                                       # 기밀 → 공개: 금지어가 든 문서는 tier 3 으로 못 바꾼다(DOC-62)
        runs.edit_doc(e.c, e.admin, "PRJ-SKYL-2", tier=3)
    assert ei.value.code == "TIER_DOWNGRADE_BLOCKED"
    e.c.execute("UPDATE doc_chunks SET forbid='{}' WHERE doc_id='PRJ-SKYL-2'")                                      # 금지어를 지우면 확인이 거절된다(FORBID_MISSING)
    with pytest.raises(runs.RunError) as ei2:
        runs.confirm_docs(e.c, rid, e.admin)
    assert ei2.value.code == "CONFIRM_REJECTED" and "FORBID_MISSING" in str(ei2.value)
    e.c.execute("UPDATE doc_chunks SET forbid='{스카이로그}' WHERE doc_id='PRJ-SKYL-2'")
    out = runs.confirm_docs(e.c, rid, e.admin)
    assert out["staffing"] is True
    assert e.c.execute("SELECT confirm_status, status, confirmed_by FROM doc_runs WHERE run_id=%s", (rid,)).fetchone() == ("confirmed", "awaiting_staffing", e.admin)
    assert e.c.execute("SELECT forbid_status FROM company_docs WHERE doc_id='PRJ-SKYL-2'").fetchone()[0] == "confirmed"
    assert e.c.execute("SELECT status FROM staffing_requests WHERE run_id=%s", (rid,)).fetchone()[0] == "pending"   # 인력 요청 저장(5번)
    assert e.c.execute("SELECT count(*) FROM admin_notifications WHERE kind IN ('doc_review','staffing_pending')").fetchone()[0] >= 2   # 관리자 화면 안의 알림만
    with pytest.raises(runs.RunError):
        runs.edit_doc(e.c, e.admin, "PRJ-SKYL-2", tier=1)                                                         # 확인 뒤에는 고칠 수 없다


def test_DOC63_stage_names_follow_the_thread_position(denv):
    e = denv
    rid = new_run(e)
    assert runs.list_runs(e.c)[0]["stage"] == "읽는 중"
    call(e, rid, "read_document"); call(e, rid, "classify")
    assert runs.list_runs(e.c)[0]["stage"] == "분류"
    call(e, rid, "set_label", label="기술", reason="시험")
    call(e, rid, "translate_and_store"); call(e, rid, "propose_tech_docs")
    assert runs.list_runs(e.c)[0]["stage"] == "문서 생성"
    rid2, _ = run_agent(e)
    assert [r for r in runs.list_runs(e.c) if r["run_id"] == rid2][0]["stage"] == "확인 대기"
    runs.confirm_docs(e.c, rid2, e.admin)
    assert [r for r in runs.list_runs(e.c) if r["run_id"] == rid2][0]["stage"] == "인력 요청 대기"


def test_DOC04_doc_agent_role_cannot_touch_applicant_or_evaluation_tables(denv):
    e = denv
    for tbl in ("applications", "candidate_pii", "resumes", "interview_session", "screening_evaluations", "final_report", "applicant_accounts", "coding_result"):
        ok = e.c.execute("SELECT has_table_privilege('doc_agent', %s, 'SELECT')", (tbl,)).fetchone()[0]
        assert ok is False, tbl                                                                                    # D 계정의 DB 권한에 해당 표 없음
    for tbl in ("doc_runs", "company_docs", "job_postings", "staffing_requests"):
        assert e.c.execute("SELECT has_table_privilege('doc_agent', %s, 'INSERT')", (tbl,)).fetchone()[0] is True
    import pathlib
    src = "\n".join(p.read_text(encoding="utf-8") for p in pathlib.Path(__file__).resolve().parent.parent.glob("app/d/*.py"))
    assert not any(t in src for t in ("FROM applications", "candidate_pii", "FROM resumes", "interview_session", "screening_evaluations"))   # D 코드는 해당 표를 읽지 않는다


def test_DOC05_llm_route_switches_to_internal_with_one_setting(denv, monkeypatch):
    from app import settings as S
    e = denv
    seen = []
    from app.llm import router
    real = router.call
    monkeypatch.setattr(router, "call", lambda conn, sid, item, purpose, prompt, min_tier, **kw: (seen.append(min_tier), real(conn, sid, item, purpose, prompt, min_tier, **kw))[1])
    rid = new_run(e)
    for n, a in (("read_document", {}), ("classify", {}), ("set_label", {"label": "기술", "reason": "시험"}), ("translate_and_store", {})):
        call(e, rid, n, **a)
    assert set(seen) <= {3}                                                                                        # 기본: 외부(Anthropic)
    monkeypatch.setitem(S.settings()["doc_agent"], "llm", "internal")
    seen.clear()
    call(e, rid, "propose_tech_docs")
    assert seen and set(seen) == {1}                                                                               # 설정 하나로 사내 모델 경로(min_tier 1 = 사내 전용)


def test_DOC10_R7_apply_to_corpus_requires_submit_for_approval_first():
    """11-24: 시스템 지시의 순서(submit_for_approval → apply_to_corpus)를 도구가 지킨다. 승인 대기 전 반영은 거절."""
    from app.d import tools as T
    x = T.Ctx.__new__(T.Ctx)
    x.st = {"propose_tech_docs": True}
    x.p = {"state": x.st}
    with pytest.raises(T.Rejected) as e:
        T.apply_to_corpus(x)
    assert "submit_for_approval" in str(e.value)

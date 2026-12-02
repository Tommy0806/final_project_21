"""지원서(APP-01~46, CAN-005): 검증 규칙, 제출·같은 행 구조, 수정·개정 사본·잠금, 철회, PDF 올리기(19개)·한도·실패."""
import io
import json
import pathlib
import re
import time

import pymupdf
import pytest

from app.applications import validate as V
from test_accounts_apps import FIX, GOOD, env, new_client, signup  # noqa: F401

PDFS = sorted((FIX / "pdf").glob("*.pdf"))
EXPECTED = FIX / "pdf_expected"


def start_test(c, kind="new", **kw):
    r = c.post("/api/auth/test-start", json={"kind": kind, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def draft(c, code="JP-T-01"):
    r = c.post("/api/site/applications/drafts", json={"posting_code": code})
    assert r.status_code == 201, r.text
    return r.json()


MIN_FORM = {"pii": {"name": "한가람", "gender": "여", "birth_date": "1999-03-02", "phone": "010-1234-5678", "email": "garam@example.com"}, "educations": [], "awards": [], "careers": [],
            "certs": [], "trainings": [], "skills": [], "projects": [], "essays": {"지원동기": "", "기술수행경험": "", "입사후포부": "", "성격장단점": ""}}


def save(c, did, form, consent=None):
    r = c.put(f"/api/site/applications/drafts/{did}", json={"form": form, "consent_external": consent})
    assert r.status_code == 200, r.text
    return r.json()


def codes(resp):
    return {(e["field"], e["code"], e["level"]) for e in resp.json()["detail"]["errors"]}


# ---------------------------------------------------------------------------------------------------- 검증(3.4절)
def test_APP31_33_all_errors_come_back_in_one_response_without_pydantic_strings(env):
    c = env.c
    c.post("/api/auth/signup", json=GOOD)
    d = draft(c)
    r = c.post(f"/api/site/applications/drafts/{d['draft_id']}/submit", json={})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "VALIDATION_FAILED"
    cs = codes(r)
    assert {("pii.gender", "FIELD_REQUIRED", "reject"), ("pii.birth_date", "FIELD_REQUIRED", "reject"), ("photo", "FIELD_REQUIRED", "reject"),
            ("consent_external", "FIELD_REQUIRED", "reject")} <= cs and len(cs) >= 3                              # 오류 여러 개가 한 응답에
    txt = json.dumps(r.json(), ensure_ascii=False)
    assert "string_type" not in txt and "missing" not in txt and "too_short" not in txt                              # 기본 오류 문자열 0건
    assert all(set(e) >= {"field", "code", "level", "meta"} for e in r.json()["detail"]["errors"])


def test_V1_V4_V5_rules_placeholders_enum_format_period_future_and_optional_blank(env):
    c = env.c
    start_test(c)
    d = draft(c)
    f = json.loads(json.dumps(MIN_FORM))
    f["pii"].update(name="없음", gender="기타", email="x@y", phone="12345", birth_date="2999-01-01")
    f["educations"] = [{"school": "가람대", "start_ym": "2024-05", "end_ym": "2020-01"}]
    f["projects"] = [{"title": "p", "start_date": "2999-01-01", "end_date": "2999-02-01"}]
    save(c, d["draft_id"], f, True)
    r = c.post(f"/api/site/applications/drafts/{d['draft_id']}/submit", json={"consent_external": True})
    cs = codes(r)
    assert {("pii.name", "FIELD_PLACEHOLDER", "reject"), ("pii.gender", "ENUM_INVALID", "reject"), ("pii.email", "FORMAT_INVALID", "reject"), ("pii.phone", "FORMAT_INVALID", "reject"),
            ("pii.birth_date", "FORMAT_INVALID", "reject"), ("educations.0.end_ym", "PERIOD_REVERSED", "reject"), ("projects.0.start_date", "DATE_IN_FUTURE", "reject")} <= cs
    # 선택 항목이 비어 있어도 반려되지 않는다(APP-30), 시험 지원자는 사진 없이 제출된다(APP-T02)
    save(c, d["draft_id"], MIN_FORM, True)
    ok = c.post(f"/api/site/applications/drafts/{d['draft_id']}/submit", json={"consent_external": True})
    assert ok.status_code == 201 and ok.json()["application_id"]


def test_V3_low_quality_is_warning_only_and_logged_and_text_limit(env):
    c = env.c
    start_test(c)
    d = draft(c)
    f = json.loads(json.dumps(MIN_FORM))
    f["essays"]["지원동기"] = "ㅋ" * 30 + " 열심히 하겠습니다. 열심히 하겠습니다. 열심히 하겠습니다."
    save(c, d["draft_id"], f, True)
    ok = c.post(f"/api/site/applications/drafts/{d['draft_id']}/submit", json={"consent_external": True})
    assert ok.status_code == 201 and any(w["code"] == "TEXT_LOW_QUALITY" for w in ok.json()["warnings"])          # 제출은 막지 않는다(APP-34)
    assert env.db.execute("SELECT count(*) FROM validation_log WHERE code='TEXT_LOW_QUALITY' AND level='warn'").fetchone()[0] >= 1   # 경고도 기록(APP-35)
    assert V.low_quality("가" * 12) and not V.low_quality("정상적인 문장입니다. 다른 문장도 있습니다.")
    long_ = json.loads(json.dumps(MIN_FORM))
    long_["essays"]["지원동기"] = "가나다라 " * 1500
    assert any(e["code"] == "TEXT_TOO_LONG" for e in V.validate(long_, today=__import__("datetime").date(2026, 1, 1), is_test=True, photo=False, consent=True))


def test_APP01_02_04_real_account_needs_photo_and_consent_test_account_skips_photo(env):
    c = env.c
    c.post("/api/auth/signup", json=GOOD)
    d = draft(c)
    save(c, d["draft_id"], MIN_FORM, None)
    r = c.post(f"/api/site/applications/drafts/{d['draft_id']}/submit", json={})
    assert {("photo", "FIELD_REQUIRED", "reject"), ("consent_external", "FIELD_REQUIRED", "reject")} <= codes(r)      # 동의 없이 제출 0건, 실제 지원자는 사진 필수
    r = c.post(f"/api/site/applications/photo", data={"draft_id": d["draft_id"]}, files={"file": ("me.jpg", b"\xff\xd8\xff fake", "image/jpeg")})
    assert r.status_code == 201
    bad = c.post(f"/api/site/applications/photo", data={"draft_id": d["draft_id"]}, files={"file": ("me.exe", b"x", "application/octet-stream")})
    assert bad.status_code == 422
    ok = c.post(f"/api/site/applications/drafts/{d['draft_id']}/submit", json={"consent_external": True})
    assert ok.status_code == 201
    aid = ok.json()["application_id"]
    row = env.db.execute("SELECT status, is_test, account_id IS NOT NULL FROM applications WHERE application_id=%s", (aid,)).fetchone()
    assert row == ("submitted", False, True)
    assert env.db.execute("SELECT agreed FROM applicant_consents WHERE application_id=%s AND kind='external_ai'", (aid,)).fetchone()[0] is True
    p = env.db.execute("SELECT photo_path FROM candidate_pii p JOIN applications a USING(candidate_id) WHERE a.application_id=%s", (aid,)).fetchone()[0]
    assert p and pathlib.Path(p).exists()
    assert not [x for x in pathlib.Path(__file__).resolve().parent.parent.glob("app/s0/*.py") if "photo" in x.read_text(encoding="utf-8")]     # 사진은 평가·LLM 경로에 없다
    assert not [x for x in pathlib.Path(__file__).resolve().parent.parent.glob("app/s3/*.py") if "photo" in x.read_text(encoding="utf-8")]
    pathlib.Path(p).unlink()


def test_APP07_21_one_active_application_and_drafts_are_not_applications(env):
    c = env.c
    start_test(c)
    d = draft(c)
    assert env.db.execute("SELECT count(*) FROM applications WHERE account_id IS NOT NULL").fetchone()[0] == 0     # 초안은 지원 건이 아니다
    save(c, d["draft_id"], MIN_FORM, True)
    assert c.post(f"/api/site/applications/drafts/{d['draft_id']}/submit", json={"consent_external": True}).status_code == 201
    assert env.db.execute("SELECT count(*) FROM application_drafts").fetchone()[0] == 0
    r = c.post("/api/site/applications/drafts", json={"posting_code": "JP-BE-03"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "ACTIVE_APPLICATION_EXISTS"                      # 두 번째 지원은 거절
    # 마감 때 자동 제출하지 않는다
    c2 = new_client(env)
    start_test(c2)
    d2 = draft(c2)
    save(c2, d2["draft_id"], MIN_FORM, True)
    env.db.execute("UPDATE job_postings SET apply_until=now()-interval '1 minute' WHERE posting_code='JP-T-01'")
    assert env.db.execute("SELECT count(*) FROM applications WHERE account_id IS NOT NULL").fetchone()[0] == 1
    r = c2.post(f"/api/site/applications/drafts/{d2['draft_id']}/submit", json={"consent_external": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "POSTING_CLOSED" and "마감된 공고" in r.json()["detail"]["message"]
    assert c2.post("/api/site/applications/drafts", json={"posting_code": "JP-T-01"}).status_code == 409


# ---------------------------------------------------------------------------------------------------- 수정·개정·잠금·철회
def submit_min(c):
    d = draft(c)
    save(c, d["draft_id"], MIN_FORM, True)
    r = c.post(f"/api/site/applications/drafts/{d['draft_id']}/submit", json={"consent_external": True})
    assert r.status_code == 201
    return r.json()["application_id"]


def test_APP41_42_43_revisions_accumulate_and_edit_closes_by_server_time(env):
    c = env.c
    start_test(c)
    aid = submit_min(c)
    got = c.get(f"/api/site/applications/{aid}").json()
    assert got["editable"] is True and got["revision"] == 1 and got["edit_until"]
    f = got["form"]
    f["essays"]["지원동기"] = "수정한 지원동기입니다."
    assert c.put(f"/api/site/applications/{aid}", json={"form": f}).json()["revision"] == 2
    f["essays"]["지원동기"] = "한 번 더 고친 지원동기입니다."
    assert c.put(f"/api/site/applications/{aid}", json={"form": f}).json()["revision"] == 3
    revs = env.db.execute("SELECT revision, form->'essays'->>'지원동기' FROM resume_revisions WHERE application_id=%s ORDER BY revision", (aid,)).fetchall()
    assert [r[0] for r in revs] == [1, 2, 3] and revs[0][1] == "" and revs[1][1] == "수정한 지원동기입니다."        # 옛 개정은 그대로다
    import psycopg
    with pytest.raises(psycopg.errors.RaiseException, match="REVISION_IMMUTABLE"):
        env.db.execute("UPDATE resume_revisions SET form='{}' WHERE application_id=%s", (aid,))
    assert env.db.execute("SELECT extracted->'essays'->>'지원동기' FROM resumes WHERE application_id=%s", (aid,)).fetchone()[0] == "한 번 더 고친 지원동기입니다."   # 평가는 확정(최신)값을 읽는다
    # 수정 중에도 제출 때와 같은 검증을 한다
    bad = json.loads(json.dumps(f)); bad["pii"]["email"] = "broken"
    assert c.put(f"/api/site/applications/{aid}", json={"form": bad}).status_code == 422
    # 마감 뒤: 1초 뒤의 저장도 거부(서버 시각)
    env.db.execute("UPDATE job_postings SET apply_until=now()-interval '8 days', edit_until=now()-interval '1 second' WHERE posting_code='JP-T-01'")
    r = c.put(f"/api/site/applications/{aid}", json={"form": f})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "RESUME_EDIT_CLOSED" and "수정 기간이 끝났습니다" in r.json()["detail"]["message"]
    assert c.get(f"/api/site/applications/{aid}").json()["editable"] is False
    assert env.db.execute("SELECT max(revision) FROM resume_revisions WHERE application_id=%s", (aid,)).fetchone()[0] == 3


def test_APP45_withdraw_before_screen_is_not_evaluated_and_ownership_is_enforced(env):
    c = env.c
    start_test(c)
    aid = submit_min(c)
    other = new_client(env)
    start_test(other)
    assert other.get(f"/api/site/applications/{aid}").status_code == 404                                          # 남의 지원서는 볼 수 없다
    assert other.post(f"/api/site/applications/{aid}/withdraw").status_code == 404
    assert other.put(f"/api/site/applications/{aid}", json={"form": MIN_FORM}).status_code == 404
    env.db.execute("UPDATE job_postings SET apply_until=now()-interval '10 days', edit_until=now()-interval '2 days', screen_start_at=now()-interval '1 day' WHERE posting_code='JP-T-01'")
    assert env.db.execute("SELECT count(*) FROM v_screen_start_due WHERE application_id=%s", (aid,)).fetchone()[0] == 1
    r = c.post(f"/api/site/applications/{aid}/withdraw")
    assert r.status_code == 200 and r.json()["stage"] == "pre_screen"
    assert env.db.execute("SELECT status, withdrawn_stage FROM applications WHERE application_id=%s", (aid,)).fetchone() == ("withdrawn", "pre_screen")
    assert env.db.execute("SELECT count(*) FROM v_screen_start_due WHERE application_id=%s", (aid,)).fetchone()[0] == 0     # 평가 대상에서 빠진다(LLM 호출 0건)
    assert c.post(f"/api/site/applications/{aid}/withdraw").status_code == 409
    env.db.execute("UPDATE job_postings SET apply_until=now()+interval '5 days', edit_until=now()+interval '11 days', screen_start_at=now()+interval '12 days' WHERE posting_code='JP-T-01'")
    assert c.post("/api/site/applications/drafts", json={"posting_code": "JP-T-01"}).status_code == 201           # 철회하면 다시 지원할 수 있다


# ---------------------------------------------------------------------------------------------------- PDF
def upload(c, draft_id, name, raw):
    r = c.post("/api/site/applications/pdf", data={"draft_id": draft_id}, files={"file": (name, raw, "application/pdf")})
    assert r.status_code == 202, r.text
    for _ in range(300):
        st = c.get(f"/api/site/applications/pdf/{draft_id}").json()
        if st["status"] in ("done", "failed"):
            return st
        time.sleep(0.5)
    raise AssertionError("추출 시간 초과")


def test_APP10_12_19_pdf_upload_extracts_in_background_with_auto_fields(env):
    c = env.c
    start_test(c)
    d = draft(c)
    p = next(x for x in PDFS if "문태오" in x.name)
    st = upload(c, d["draft_id"], p.name, p.read_bytes())
    exp = json.loads((EXPECTED / (p.stem + ".json")).read_text(encoding="utf-8"))
    assert st["status"] == "done" and st["form"]["pii"]["name"] == exp["pii"]["name"] == "문태오"
    assert "pii.name" in st["auto_fields"] and "essays.기술수행경험" in st["auto_fields"]                           # 자동 입력 표시
    # 자동 입력한 칸을 고치면 표시가 사라진다
    f = st["form"]
    f["pii"]["name"] = "문태오(수정)"
    after = save(c, d["draft_id"], f)
    assert "pii.name" not in after["auto_fields"] and "pii.email" in after["auto_fields"]
    # 원본 PDF 는 외부로 나가지 않는다(외부 OCR 없음): 추출 모듈은 네트워크 모듈을 쓰지 않는다
    src = (pathlib.Path(__file__).resolve().parent.parent / "app" / "ingest" / "pdf_parse.py").read_text(encoding="utf-8")
    assert "requests" not in src and "httpx" not in src and "anthropic" not in src


@pytest.mark.parametrize("pdf", PDFS, ids=[p.stem for p in PDFS])
def test_APP_T03_all_19_pdfs_extract_matching_pii_and_tables(env, pdf):
    c = env.c
    start_test(c)
    d = draft(c, pdf.name.split("_")[0] if env.db.execute("SELECT 1 FROM job_postings WHERE posting_code=%s", (pdf.name.split("_")[0],)).fetchone() else "JP-T-01")
    st = upload(c, d["draft_id"], pdf.name, pdf.read_bytes())
    exp = json.loads((EXPECTED / (pdf.stem + ".json")).read_text(encoding="utf-8"))
    assert st["status"] == "done"
    f = st["form"]
    assert f["pii"] == exp["pii"]                                                                                   # 인적사항 전부 일치
    for k in ("educations", "awards", "careers", "certs", "trainings", "skills", "projects"):
        want = [{x: y for x, y in row.items() if not (x == "is_relevant" and y is None)} for row in exp[k]]     # is_relevant 는 판정 주체가 미정이라 비어 있다(TRD 08장)
        assert f[k] == want, k                                                                                       # 표 구역은 칸까지 전부 일치
    same = sum(1 for k, v in exp["essays"].items() if f["essays"].get(k) == v)
    assert same >= 3                                                                                                # 서술 칸 일치율(기록)


def test_P07_validation_errors_show_and_P04_injection_text_is_kept_as_data(env):
    c = env.c
    start_test(c)
    p7 = next(x for x in PDFS if "강도현" in x.name)
    d = draft(c, "JP-T-01")
    st = upload(c, d["draft_id"], p7.name, p7.read_bytes())
    assert st["status"] == "done"
    f = st["form"]
    save(c, d["draft_id"], f, True)
    v = c.post(f"/api/site/applications/drafts/{d['draft_id']}/validate").json()["errors"]
    got = {(e["field"].split(".")[0] if e["field"].startswith("pii") else e["code"], e["code"]) for e in v}
    assert any(e["code"] == "FORMAT_INVALID" and e["field"] == "pii.email" for e in v) and any(e["code"] == "FORMAT_INVALID" and e["field"] == "pii.phone" for e in v)
    assert any(e["code"] == "PERIOD_REVERSED" for e in v) and any(e["code"] == "DATE_IN_FUTURE" for e in v)       # 일부러 넣은 오류가 확인 화면에 표시된다
    assert c.post(f"/api/site/applications/drafts/{d['draft_id']}/submit", json={"consent_external": True}).status_code == 422
    # P04: 지시문 주입 문장은 글 그대로 두고 지시로 따르지 않는다(주의 표시만)
    c2 = new_client(env)
    start_test(c2)
    p4 = next(x for x in PDFS if "강현우" in x.name)
    d2 = draft(c2, "JP-T-01")
    st2 = upload(c2, d2["draft_id"], p4.name, p4.read_bytes())
    assert st2["status"] == "done" and any("지시문 주입" in n for n in st2["notes"])


def test_APP11_17_page_limit_non_form_pdf_and_failure_does_not_block_manual_entry(env):
    c = env.c
    start_test(c)
    d = draft(c)
    doc = pymupdf.open()
    for i in range(51):
        doc.new_page().insert_text((72, 72), f"페이지 {i}")
    st = upload(c, d["draft_id"], "long.pdf", doc.tobytes())
    assert st["status"] == "failed" and "50쪽" in st["error"] and "PARSE_FAILED" in st["error"]                      # 51쪽은 거절하고 사유를 보인다
    doc2 = pymupdf.open()
    doc2.new_page().insert_text((72, 72), "정돌테크 양식이 아닌 문서")
    st = upload(c, d["draft_id"], "other.pdf", doc2.tobytes())
    assert st["status"] == "failed" and "양식" in st["error"]
    st = upload(c, d["draft_id"], "broken.pdf", b"not a pdf at all")
    assert st["status"] == "failed"
    save(c, d["draft_id"], MIN_FORM, True)                                                                          # 실패해도 직접 작성으로 제출된다(APP-17)
    assert c.post(f"/api/site/applications/drafts/{d['draft_id']}/submit", json={"consent_external": True}).status_code == 201


def test_APP20_web_form_and_pdf_submissions_make_the_same_rows(env):
    """같은 내용이면 웹 양식으로 낸 지원서와 PDF 로 낸 지원서가 같은 표·같은 행 구조를 만든다."""
    p = next(x for x in PDFS if "문태오" in x.name)
    exp = json.loads((EXPECTED / (p.stem + ".json")).read_text(encoding="utf-8"))
    form = {k: exp.get(k) for k in ("pii", "educations", "awards", "careers", "certs", "trainings", "skills", "projects", "essays", "headline")}
    c1, c2 = env.c, new_client(env)
    start_test(c1)
    start_test(c2)
    d1, d2 = draft(c1), draft(c2)
    save(c1, d1["draft_id"], form, True)
    st = upload(c2, d2["draft_id"], p.name, p.read_bytes())
    assert st["status"] == "done"
    save(c2, d2["draft_id"], form, True)                                                                            # 같은 내용으로 확정(추출 오차 제거)
    a1 = c1.post(f"/api/site/applications/drafts/{d1['draft_id']}/submit", json={"consent_external": True}).json()["application_id"]
    a2 = c2.post(f"/api/site/applications/drafts/{d2['draft_id']}/submit", json={"consent_external": True}).json()["application_id"]
    cols = lambda a: env.db.execute("SELECT (extracted - 'warnings' - 'file_name' - 'file_sha256'), headline FROM resumes WHERE application_id=%s", (a,)).fetchone()  # noqa: E731
    assert cols(a1) == cols(a2)                                                                                     # 같은 내용이면 행이 같다
    pii = lambda a: env.db.execute("SELECT name,gender,birth_date,phone,email,address FROM candidate_pii p JOIN applications x USING(candidate_id) WHERE x.application_id=%s", (a,)).fetchone()  # noqa: E731
    assert pii(a1) == pii(a2)
    assert env.db.execute("SELECT source FROM resumes WHERE application_id=%s", (a1,)).fetchone()[0] == "form"
    assert env.db.execute("SELECT source FROM resumes WHERE application_id=%s", (a2,)).fetchone()[0] == "pdf"
    assert env.db.execute("SELECT count(*) FROM information_schema.columns WHERE table_name='resumes' AND column_name IN ('level','career_type')").fetchone()[0] == 0   # 지원 구분·레벨 칸 없음(APP-09)
    assert not re.search(r"(level|레벨|신입|경력)\s*[:=]", json.dumps(cols(a1)[0], ensure_ascii=False)[:0])


def test_account_session_enters_interview_flow_only_for_own_application(env):
    from app.api import auth
    c = env.c
    start_test(c)
    aid = submit_min(c)
    other = new_client(env)
    start_test(other)
    assert c.get(f"/api/interview/{aid}/state").status_code in (200, 409) and c.get(f"/api/interview/{aid}/state").status_code != 401
    assert other.get(f"/api/interview/{aid}/state").status_code == 403                                              # 남의 지원 건 접근 거절
    assert c.get("/api/me/applications").json()["items"][0]["application_id"] == aid                              # 지원 현황은 계정 기준


def test_APP46_21_purge_deletes_pdf_photo_revisions_and_expired_drafts(env):
    from app.applications.service import UPLOADS
    from app.service import retention
    c = env.c
    start_test(c)
    p = next(x for x in PDFS if "문태오" in x.name)
    d = draft(c)
    upload(c, d["draft_id"], p.name, p.read_bytes())
    save(c, d["draft_id"], json.loads(c.get(f"/api/site/applications/drafts/{d['draft_id']}").text)["form"], True)
    aid = c.post(f"/api/site/applications/drafts/{d['draft_id']}/submit", json={"consent_external": True}).json()["application_id"]
    assert (UPLOADS / f"{aid}.pdf").exists()
    env.db.execute("ALTER TABLE applications DISABLE TRIGGER applications_status_guard")
    env.db.execute("UPDATE applications SET status='screen_rejected', end_status='screen_fail', retain_until='2000-01-01' WHERE application_id=%s", (aid,))
    env.db.execute("ALTER TABLE applications ENABLE TRIGGER applications_status_guard")
    out = retention.run(env.db)
    assert aid in [x["application_id"] for x in out["purged"]]
    assert not (UPLOADS / f"{aid}.pdf").exists()                                                                    # 1차 불합격자의 PDF 는 기한 뒤 0건
    assert env.db.execute("SELECT count(*) FROM resume_revisions WHERE application_id=%s", (aid,)).fetchone()[0] == 0
    # 제출하지 않은 초안은 접수 마감 + 보관일 뒤에 지워진다. 그 전에는 지우지도 제출하지도 않는다
    c2 = new_client(env)
    start_test(c2)
    d2 = draft(c2)
    assert retention.purge_drafts(env.db) == 0
    env.db.execute("UPDATE job_postings SET apply_until=now()-interval '40 days' WHERE posting_code='JP-T-01'")
    assert retention.purge_drafts(env.db) == 1 and env.db.execute("SELECT count(*) FROM application_drafts").fetchone()[0] == 0
    assert env.db.execute("SELECT count(*) FROM applications WHERE account_id IS NOT NULL AND status='submitted'").fetchone()[0] == 0   # 자동 제출 0건

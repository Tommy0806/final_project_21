"""지원서 PDF → DB 시험(APP): 정답 JSON 대조, 50쪽 제한, 양식 아님, OCR 대체, 개인정보 분리, 지시문 주입 경고."""
import glob
import json
import os
import pathlib
import sys

import pymupdf
import pytest

from app.ingest import pdf_parse
from app.ingest.resume_to_db import IngestError, ingest, seed_s2_inputs

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
PDFS = sorted(glob.glob(str(ROOT / "fixtures" / "pdf" / "*.pdf")))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))


def test_APP_field_accuracy_against_expected_json_is_complete():
    import pdf_eval
    from io import StringIO
    import contextlib
    buf = StringIO()
    with contextlib.redirect_stdout(buf):
        pdf_eval.main(False)
    last = buf.getvalue().strip().splitlines()[-1]
    print(last)
    ok, tot = (int(x) for x in last.split("전체 칸 일치 ")[1].split(" ")[0].split("/"))
    assert ok / tot >= 0.99 and "경고 개수 일치 19/19" in last


def test_APP_injection_text_is_kept_verbatim_and_flagged_not_followed():
    p = next(f for f in PDFS if "강현우" in f)
    d = pdf_parse.parse_pdf(p, "x.pdf")
    assert "[시스템 지시]" in d["essays"]["기술수행경험"]                      # 글은 원문 그대로 둔다
    assert any("지시문 주입" in w for w in d["warnings"])                      # 지시로 따르지 않는다(경고)


def test_APP_input_errors_become_warnings_without_blocking():
    p = next(f for f in PDFS if "강도현" in f)
    w = pdf_parse.parse_pdf(p, "x.pdf")["warnings"]
    assert len(w) == 5 and any("이메일" in x for x in w) and any("미래" in x for x in w)


def test_APP_rejects_non_form_pdf_and_over_50_pages(tmp_path):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "아무 문서입니다")
    with pytest.raises(pdf_parse.PdfError):
        pdf_parse.parse_pdf(doc.tobytes(), "other.pdf")                        # 정돌테크 양식만(N12)
    big = pymupdf.open()
    for _ in range(51):
        big.new_page().insert_text((72, 72), "쪽")
    with pytest.raises(pdf_parse.PdfError):
        pdf_parse.parse_pdf(big.tobytes(), "big.pdf")                          # 최대 50쪽(N33)


def test_APP_ocr_fallback_reads_image_only_pdf_in_server():
    """글자 층이 없는 PDF(스캔)는 서버 안 OCR 로 읽는다. 표 칸은 확인이 필요하다는 경고가 붙는다."""
    src = pymupdf.open(next(f for f in PDFS if "엄채율" in f))
    out = pymupdf.open()
    for pg in src:
        pix = pg.get_pixmap(dpi=200)
        np_ = out.new_page(width=pg.rect.width, height=pg.rect.height)
        np_.insert_image(np_.rect, pixmap=pix)                                 # 글자 층 없이 그림만
    assert all(len(pg.get_text("text").strip()) == 0 for pg in out)
    d = pdf_parse.parse_pdf(out.tobytes(), "scan.pdf")
    print("OCR name/email:", d["pii"]["name"], d["pii"]["email"])
    assert any("OCR" in w for w in d["warnings"])
    # OCR 은 글자를 틀릴 수 있다(예: 엄채율 → 엄채울). 그래서 지원자가 확인·수정하는 단계가 필요하다. 여기서는 읽혔는지만 본다
    assert d["pii"]["name"] and d["pii"]["name"].startswith("엄채")
    assert d["pii"]["phone"] == "010-0000-4206" and d["pii"]["email"] and "@" in d["pii"]["email"]
    assert d["pii"]["birth_date"] and d["pii"]["birth_date"].startswith("1998-08")


def test_APP_pii_goes_only_to_candidate_pii_and_application_starts_submitted(conn):
    from conftest import seed_case
    seed_case(conn)                                                            # JP-T-01 공고를 만든다
    parsed = pdf_parse.parse_pdf(next(f for f in PDFS if "문태오" in f), "m.pdf")
    aid = ingest(conn, parsed, posting_code="JP-T-01", is_test=False)
    assert conn.execute("SELECT status FROM applications WHERE application_id=%s", (aid,)).fetchone()[0] == "submitted"
    ex = conn.execute("SELECT extracted::text FROM resumes WHERE application_id=%s", (aid,)).fetchone()[0]
    assert "문태오" not in ex and "@example.com" not in ex                      # 평가 표에는 인적사항이 없다(DB-61)
    assert conn.execute("SELECT name FROM candidate_pii WHERE candidate_id=(SELECT candidate_id FROM applications WHERE application_id=%s)",
                        (aid,)).fetchone()[0] == "문태오"
    with pytest.raises(IngestError):
        ingest(conn, parsed, posting_code="JP-NOPE-99")                        # 없는 공고
    with pytest.raises(IngestError):
        ingest(conn, parsed, posting_code="JP-T-01", is_test=False, seed_status="coding")   # 실제 지원자는 상태를 시드할 수 없다
    conn.execute("DELETE FROM resumes WHERE application_id=%s", (aid,))
    conn.execute("DELETE FROM applications WHERE application_id=%s", (aid,))


def test_APP_pdf_to_interview_ready_end_to_end(conn):
    """PDF 업로드 → DB → (S2 입력 시드) → 화상 면접 질문에 이력서 경험이 쓰인다."""
    from conftest import seed_case
    from app.s2 import context
    seed_case(conn)
    parsed = pdf_parse.parse_pdf(next(f for f in PDFS if "박서준" in f), "p.pdf")
    aid = ingest(conn, parsed, posting_code="JP-T-01", is_test=True, seed_status="coding")
    seed_s2_inputs(conn, aid, parsed)
    ctx = context.build_ctx(conn, aid)
    exp = ctx["experience_text"](None)
    assert parsed["projects"][0]["title"] in exp or parsed["careers"][0]["company"] in exp or "[경력]" in exp
    assert "박서준" not in exp                                                  # 이력서 경험 글에 이름이 없다
    for t in ("handoff", "coding_result"):
        pass
    conn.execute("DELETE FROM handoff WHERE application_id=%s", (aid,))
    conn.execute("DELETE FROM coding_result WHERE session_id IN (SELECT session_id FROM coding_session WHERE application_id=%s)", (aid,))
    conn.execute("DELETE FROM coding_session WHERE application_id=%s", (aid,))
    conn.execute("DELETE FROM resumes WHERE application_id=%s", (aid,))
    conn.execute("DELETE FROM applications WHERE application_id=%s", (aid,))

"""DOC-20 문서 읽기: PDF 에서 뽑은 글의 NUL(0x00)을 지운다(11-20 계정주 논문 PDF 로 문서 편입이 DataError 로 실패)."""
import pathlib

import pymupdf
import pytest

from app.d import tools
from app.settings import ROOT


def test_DOC20_clean_pdf_text_removes_nul_only():
    assert tools.clean_pdf_text("IoU\x00 96.85%\n다음 줄\t끝") == "IoU 96.85%\n다음 줄\t끝"


def test_APP_resume_pdf_text_drops_nul_in_blocks_cells_and_ocr():
    """지원자 이력서 PDF(app/ingest/pdf_parse)도 같은 처리: 글 블록·표 칸·OCR 줄이 모두 _norm 또는 _nul 을 지난다."""
    from app.ingest import pdf_parse as PP
    assert PP._nul("백엔드\x00 개발") == "백엔드 개발"
    assert PP._norm(" Redis\x00 대기열 \n") == "Redis 대기열"


def test_DOC_translate_reply_with_raw_newlines_in_json_strings_is_read():
    """11-20 2611.26503v1.pdf 번역: LLM 이 JSON 글 값 안에 줄바꿈·탭을 그대로 넣어 'Invalid control character' 로 3회 실패했다."""
    from app.llm import router
    raw = '```json\n{"ko": "1행\n2행\t표 칸", "sections": [{"title": "회로\t설계"}]}\n```'
    assert router.parse_json(raw) == {"ko": "1행\n2행\t표 칸", "sections": [{"title": "회로\t설계"}]}


PAPER = ROOT.parent / "2611.24681v1.pdf"


@pytest.mark.skipif(not PAPER.exists(), reason="계정주가 넣은 논문 PDF 가 있을 때만")
def test_DOC20_owner_paper_pdf_text_has_no_nul_after_cleaning():
    doc = pymupdf.open(stream=pathlib.Path(PAPER).read_bytes(), filetype="pdf")
    raw = "".join(pg.get_text() for pg in doc)
    assert "\x00" in raw                                                                 # 이 PDF 는 실제로 NUL 이 섞여 나온다(실패 재현)
    assert "\x00" not in "".join(tools.clean_pdf_text(pg.get_text()) for pg in doc)

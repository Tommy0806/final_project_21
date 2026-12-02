"""12단계(E-06 글로 답하기 · E-07 인식 글 확인, IV-87) 완료 기준: 답변 출처·인식 원본·수정률은 평가 입력에 0건(R6). 같은 내용이면 음성과 글의 채점 입력이 같다."""
import inspect
import re

from app.prompts import s2 as P
from app.s2 import toolbox

SOURCE_KEYS = ("answer_source", "answer_raw", "answer_edit_ratio", "answer_input_ms", "edit_ratio", "source")


def test_IV87_eval_prompts_have_no_slot_for_answer_source_or_edit_ratio():
    for name in ("EVAL", "EVAL_SHORT", "NONTECH_EVAL", "TAIL", "RETRY", "SUPP", "SUMMARY"):
        slots = set(re.findall(r"\{\{(\w+)\}\}", getattr(P, name)))
        assert not slots & set(SOURCE_KEYS), (name, slots)                                         # 프롬프트 틀에 출처·수정률 칸이 없다


def test_IV87_scoring_reads_only_answer_text_not_source():
    src = inspect.getsource(toolbox.Toolbox._score_tech) if hasattr(toolbox, "Toolbox") else ""
    if not src:                                                                                   # 클래스 이름이 다르면 모듈에서 함수를 찾는다
        cls = next(v for v in vars(toolbox).values() if inspect.isclass(v) and hasattr(v, "_score_tech"))
        src = inspect.getsource(cls._score_tech)
    for k in ("answer_source", "answer_raw", "answer_edit_ratio", "answer_input_ms"):
        assert k not in src, k                                                                    # 채점은 답변 글만 읽는다: 음성/글 출처가 달라도 입력이 같다


def test_IV87_turn_meta_saved_to_db_drops_source_fields_from_the_json_meta():
    src = inspect.getsource(toolbox)
    assert '"answer_raw", "answer_source", "answer_input_ms", "answer_edit_ratio"' in src           # 문항 meta(JSON)에는 넣지 않고 따로 칸에만 기록한다(다른 단계 입력으로 새지 않게)

"""사내 모델 입력 길이(num_ctx). 11-19 측정: Ollama 기본 4096 이면 평가 입력(근거 문서 2개 전체, 5천~6천 토큰)이 앞에서 잘려
평가가 실패했다. 설정값(llm.internal.num_ctx, R8)을 넘기고, 그래도 넘치면 잘린 답을 쓰지 않고 ContextOverflow 로 실패를 기록한다."""
import sys
import types

import pytest

from app.llm import router
from app.settings import settings


def _fake_ollama(monkeypatch, prompt_tokens):
    seen = {}

    def chat(model, messages, format, think, options):
        seen.update(options)
        return {"message": {"content": '{"ok": true}'}, "prompt_eval_count": prompt_tokens, "eval_count": 3}
    monkeypatch.setitem(sys.modules, "ollama", types.SimpleNamespace(chat=chat))
    return seen


def test_internal_call_passes_num_ctx_from_settings(monkeypatch):
    seen = _fake_ollama(monkeypatch, 1000)
    out, in_tok, out_tok, model = router._internal("짧은 입력", 900)
    assert seen["num_ctx"] == settings()["llm"]["internal"]["num_ctx"] and in_tok == 1000 and out == '{"ok": true}'


def test_internal_call_overflow_is_an_error_not_a_silent_truncation(monkeypatch):
    n = settings()["llm"]["internal"]["num_ctx"]
    _fake_ollama(monkeypatch, n - 100)
    with pytest.raises(router.ContextOverflow):
        router._internal("긴 입력", 900)

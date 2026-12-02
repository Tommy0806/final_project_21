"""10단계 LangSmith 추적(LG-60·LG-61·LG-62·NF-52·NF-53·RC-24·IV-N04·S3-N03, DOC-64).
LangSmith 로는 아무것도 보내지 않는다: langsmith 의 trace 를 가짜로 바꿔 무엇이 기록될지만 본다."""
import os

import pytest

from app import settings as S
from app.llm import router, trace


class FakeTrace:
    runs: list = []

    def __init__(self, name, run_type="chain", *, inputs=None, tags=None, metadata=None, **kw):
        self.rec = {"name": name, "run_type": run_type, "inputs": inputs, "tags": tags, "metadata": dict(metadata or {}), "outputs": None, "error": None}
        FakeTrace.runs.append(self.rec)

    def __enter__(self):
        return self

    def __exit__(self, et, ev, tb):
        if et is not None:
            self.rec["error"] = et.__name__

    def add_metadata(self, md):
        self.rec["metadata"].update(md)

    def end(self, outputs=None, **kw):
        self.rec["outputs"] = outputs


@pytest.fixture()
def traced(monkeypatch):
    """추적 켜짐(환경변수) + 가짜 trace + 실제 LLM 대신 고정 답."""
    import langsmith.run_helpers as rh
    FakeTrace.runs = []
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setattr(rh, "trace", FakeTrace)
    monkeypatch.setattr(router, "_use_fake", lambda: False)
    monkeypatch.setattr(router, "_internal", lambda p, m: ('{"q": "사내 답"}', 10, 3, "qwen-test"))
    monkeypatch.setattr(router, "_external", lambda p, m: ('{"q": "외부 답"}', 20, 4, "claude-test"))
    return FakeTrace.runs


def _full(monkeypatch, on: bool):
    monkeypatch.setitem(S.settings()["tracing"], "langsmith_full", on)


def test_LG61_full_on_traces_every_call_including_confidential(traced, monkeypatch):
    _full(monkeypatch, True)
    router.call(None, 7, 3, "q_tail", "기밀 문서 본문 SKY-INC-12", 2, no_log=True)
    router.call(None, 7, 1, "q_main", "공개 질문 재료", 3, no_log=True)
    assert [r["name"] for r in traced] == ["q_tail", "q_main"]
    assert traced[0]["inputs"]["prompt"] == "기밀 문서 본문 SKY-INC-12" and traced[0]["outputs"]["output"] == '{"q": "사내 답"}'
    md = traced[0]["metadata"]
    assert md["min_tier"] == 2 and md["route"] == "internal" and md["session_id"] == 7 and md["q_index"] == 3 and md["provider"] == "ollama"
    assert md["input_tokens"] == 10 and md["output_tokens"] == 3


def test_LG61_RC24_full_off_hides_confidential_calls_only(traced, monkeypatch):
    _full(monkeypatch, False)
    router.call(None, 7, 3, "q_tail", "기밀 문서 본문 SKY-INC-12", 2, no_log=True)
    router.call(None, 7, 3, "eval", "tier1 본문", 1, no_log=True)
    router.call(None, 7, 1, "q_main", "공개 질문 재료", 3, no_log=True)
    for r in traced[:2]:
        assert r["inputs"] == {"input": trace.HIDDEN} and r["outputs"] == {"output": trace.HIDDEN} and r["metadata"]["inputs_hidden"] is True
        assert "SKY-INC" not in str(r) and "본문" not in str(r) and "사내 답" not in str(r)          # 끈 상태에서 기밀 호출 본문 0건
    assert traced[2]["inputs"]["prompt"] == "공개 질문 재료"                                           # tier 3 은 그대로 남는다


def test_NF52_env_off_sends_nothing(traced, monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.delenv("LANGCHAIN_TRACING_V2", raising=False)
    router.call(None, 7, 1, "q_main", "공개 질문 재료", 3, no_log=True)
    assert traced == []


def test_LG61_failed_call_is_traced_as_error(traced, monkeypatch):
    _full(monkeypatch, True)

    def boom(p, m):
        raise router.ContextOverflow("too long")
    monkeypatch.setattr(router, "_internal", boom)
    with pytest.raises(router.ContextOverflow):
        router.call(None, 7, 3, "eval", "x", 2, no_log=True)
    assert traced[0]["error"] == "ContextOverflow"


def test_LG61_agent_calls_are_traced(traced, monkeypatch):
    _full(monkeypatch, True)
    monkeypatch.setattr(router, "_use_fake", lambda: True)
    monkeypatch.setattr(router.fake, "agent", lambda messages: [{"type": "text", "text": "다음 문항"}])

    class Conn:
        def execute(self, *a, **k):
            return None
    router.call_agent(Conn(), 7, 2, "너는 면접관", [{"role": "user", "content": "상태"}], [{"name": "ask_main", "input_schema": {}}])
    r = traced[0]
    assert r["name"] == "agent" and r["inputs"]["system"] == "너는 면접관" and r["inputs"]["tools"] == ["ask_main"]
    assert r["outputs"]["output"]["content"][0]["text"] == "다음 문항" and r["metadata"]["q_index"] == 2


def test_LG60_NF53_graph_configs_carry_phase_and_ids_without_pii():
    from app.graph.d_graph import DGraphs
    from app.graph.runner import S2Runner
    from app.graph.s0_graph import S0Graphs
    from app.graph.s1_graph import S1Graphs
    from app.graph.s3_graph import S3Graphs
    cfgs = {"D": DGraphs._cfg(5), "S0": S0Graphs._cfg(11), "S1": S1Graphs._cfg(11), "S3": S3Graphs._cfg("s3:11:1"),
            "S2": S2Runner._config(S2Runner.__new__(S2Runner), 11)}
    for phase, c in cfgs.items():
        assert f"phase:{phase}" in c["tags"] and c["metadata"]["phase"] == phase, phase
        assert c["configurable"]["thread_id"]                                                   # 체크포인트 thread 는 그대로
        for t in c["tags"]:
            k, _, v = t.partition(":")
            assert k in ("phase", "application_id", "run_id", "thread") and v, t                  # 태그는 번호뿐(개인정보 없음)
    assert "application_id:11" in cfgs["S2"]["tags"] and "run_id:5" in cfgs["D"]["tags"]


def test_step10_startup_notice_follows_env_and_setting(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.delenv("LANGCHAIN_TRACING_V2", raising=False)
    assert trace.startup_notice() is None
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    _full(monkeypatch, True)
    assert "기밀" in trace.startup_notice()
    _full(monkeypatch, False)
    assert "남기지 않습니다" in trace.startup_notice()


def test_step10_server_start_logs_warning_when_tracing_on(monkeypatch, caplog):
    from app import main
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    with caplog.at_level("WARNING", logger="trace"):
        main.log_tracing_notice()
    assert any("LangSmith 추적이 켜져 있습니다" in r.message for r in caplog.records)


def test_step10_tests_never_trace_by_default():
    """계정주가 .env 에서 추적을 켜도 일반 시험(가짜 LLM 수백 건)은 LangSmith 로 보내지 않는다. 추적 시험은 TRACE_TESTS=1 로만 돈다."""
    if os.environ.get("TRACE_TESTS") == "1":
        pytest.skip("TRACE_TESTS=1 판")
    assert not trace.enabled()

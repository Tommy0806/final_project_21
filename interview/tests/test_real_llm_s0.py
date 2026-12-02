"""실제 Anthropic 으로 S0 1차 평가를 돌려 본다(REAL_LLM=1 일 때만). 프롬프트는 screening_hr_v6 를 글자 그대로 쓴다.
결과가 기준보다 나빠도 프롬프트를 계속 고쳐 맞추지 않는다. 그대로 보고한다(CLAUDE.md)."""
import json
import os

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.graph.s0_graph import S0Graphs
from conftest import DB
from test_s0 import evals, submitted

pytestmark = pytest.mark.skipif(os.environ.get("REAL_LLM") != "1", reason="REAL_LLM=1 일 때만 실제 LLM 을 부른다")


@pytest.mark.parametrize("code", ["N15", "T01"])
def test_real_S0_evaluation(seeded, code):
    assert os.environ.get("LLM_FAKE") != "1"
    aid, d = submitted(seeded, code)
    g = S0Graphs(DB, MemorySaver())
    g.start(aid)
    ev = evals(seeded, aid)[0]
    labels = seeded.execute("SELECT requirement_id,label,candidate_quote,reason FROM screening_labels WHERE evaluation_id=%s ORDER BY requirement_id", (ev[0],)).fetchall()
    op = seeded.execute("SELECT opinion FROM screening_evaluations WHERE evaluation_id=%s", (ev[0],)).fetchone()[0]
    print("\n=====", code, "status", ev[1], "conclusion", ev[2], "calls", ev[4], "issues", ev[3], "fallbacks", ev[5])
    for l in labels:
        print("  ", l[0], l[1], "|", (l[2] or "")[:50], "|", l[3][:60])
    print("  overall:", (op or {}).get("overall_opinion"))
    print("  project_fit:", (op or {}).get("project_fit") and op["project_fit"].get("summary"))
    pii = d["pii"]
    calls = seeded.execute("SELECT node, attempt, fail_reason, input_tokens, output_tokens, latency_ms FROM screening_llm_call WHERE application_id=%s ORDER BY call_id", (aid,)).fetchall()
    print("  calls:", [(c[0], c[1], c[2], c[3], c[4], c[5]) for c in calls])
    assert ev[1] == "ok" and ev[4] <= 2
    assert seeded.execute("SELECT status FROM applications WHERE application_id=%s", (aid,)).fetchone()[0] == "submitted"

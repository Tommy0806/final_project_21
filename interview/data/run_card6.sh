#!/bin/bash
# 11-20 계정주: 8b 를 측정 하네스로(5개 직무 × 1판, num_ctx 12288, 에이전트판). 4b 쪽은 같은 날 ⑥(data/remeasure_card5/4b).
cd /c/big21/finalproject/interview
until [ -f data/run_paper2.done ]; do sleep 10; done           # 8b 논문 E2E 가 끝날 때까지(같은 시험 DB 를 쓴다)
rm -f data/paper_e2e.skip
date +%T > data/run_card6.start
export PYTHONIOENCODING=utf-8 REAL_LLM=1 TRACE_TESTS=1 REMEASURE=1 REMEASURE_RUNS=1 REMEASURE_VERSIONS=agent REMEASURE_INTERNAL_MODEL=qwen3:8b
export REMEASURE_PEOPLE="T01:good,N24:good:AI:MED,N25:good:FE:CSB,N26:good:DATA:PAY,JP-EMB-01_구태현:good:EMB:DRN" REMEASURE_OUT=data/remeasure_card6/8b
../.venv/Scripts/python tools/test_record.py remeasure_card6_8b tests/test_remeasure_s2.py
date +%T > data/run_card6.done

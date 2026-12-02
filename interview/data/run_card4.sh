#!/bin/bash
cd /c/big21/finalproject/interview
export PYTHONIOENCODING=utf-8 DATABASE_URL=postgresql://postgres:1234@localhost:5434/interview_test REDIS_URL=redis://localhost:6380/2
../.venv/Scripts/python -m pytest -q -p no:cacheprovider --tb=short tests/test_s2_rule.py tests/test_s2_graph.py tests/test_api.py tests/test_summary_and_ops.py tests/test_s3_report.py tests/test_tail_card.py tests/test_yes_no_rewrite.py tests/test_checks.py tests/test_internal_ctx.py > data/s2tests_card4.out 2>&1
REMEASURE=1 REMEASURE_RUNS=1 REMEASURE_VERSIONS=agent REAL_LLM=1 REMEASURE_PEOPLE="T01:good,N24:good:AI:MED,N25:good:FE:CSB,N26:good:DATA:PAY,JP-EMB-01_구태현:good:EMB:DRN" REMEASURE_OUT=data/remeasure_card4/4b ../.venv/Scripts/python -m pytest -q -p no:cacheprovider --tb=short tests/test_remeasure_s2.py > data/remeasure_card4_4b.out 2>&1
touch data/remeasure_card4_4b.finished; sleep 20
../.venv/Scripts/python -m pytest -q -p no:cacheprovider --tb=short > data/full_card4.out 2>&1
echo done > data/run_card4.done

#!/bin/bash
cd /c/big21/finalproject/interview
export REMEASURE=1 REMEASURE_RUNS=1 REMEASURE_VERSIONS=agent REAL_LLM=1 PYTHONIOENCODING=utf-8
export DATABASE_URL=postgresql://postgres:1234@localhost:5434/interview_test REDIS_URL=redis://localhost:6380/2
FAM="N24:good:AI:MED,N25:good:FE:CSB,N26:good:DATA:PAY,JP-EMB-01_구태현:good:EMB:DRN"
REMEASURE_PEOPLE="$FAM" REMEASURE_OUT=data/remeasure_family/4b ../.venv/Scripts/python -m pytest -q -p no:cacheprovider --tb=short tests/test_remeasure_s2.py > data/remeasure_family_4b.out 2>&1
REMEASURE_PEOPLE="$FAM,T01:good" REMEASURE_OUT=data/remeasure_family/8b REMEASURE_INTERNAL_MODEL=qwen3:8b ../.venv/Scripts/python -m pytest -q -p no:cacheprovider --tb=short tests/test_remeasure_s2.py > data/remeasure_family_8b.out 2>&1
echo done > data/remeasure_family.done

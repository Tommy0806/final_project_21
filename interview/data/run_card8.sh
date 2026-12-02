#!/bin/bash
# 11-21 가상 지원자 프롬프트 v3(5~7문장, 아래 한도 명시)로 4b → 8b 측정. 추적 켬(TRACE_TESTS=1).
cd /c/big21/finalproject/interview
P="T01:good,N24:good:AI:MED,N25:good:FE:CSB,N26:good:DATA:PAY,JP-EMB-01_구태현:good:EMB:DRN"
for M in 4b 8b; do
  MODEL=$([ $M = 4b ] && echo qwen3.5:4b || echo qwen3:8b)
  PYTHONIOENCODING=utf-8 REAL_LLM=1 TRACE_TESTS=1 REMEASURE=1 REMEASURE_RUNS=1 REMEASURE_VERSIONS=agent REMEASURE_SIM=v3 \
  REMEASURE_INTERNAL_MODEL=$MODEL REMEASURE_PEOPLE="$P" REMEASURE_OUT=data/remeasure_card8/$M \
  python tools/test_record.py remeasure_card8_sim3_$M tests/test_remeasure_s2.py
done
date > data/run_card8.done

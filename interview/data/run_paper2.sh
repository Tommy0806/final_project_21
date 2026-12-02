#!/bin/bash
cd /c/big21/finalproject/interview
export PYTHONIOENCODING=utf-8 REAL_LLM=1 TRACE_TESTS=1 PAPER_PDF=2611.26503v1.pdf
date +%T > data/run_paper2.start
E2E_INTERNAL_MODEL=qwen3:8b ../.venv/Scripts/python tools/test_record.py paper2_e2e_8b tests/test_e2e_paper.py
date +%T > data/run_paper2_8b.end
E2E_INTERNAL_MODEL=qwen3.5:4b ../.venv/Scripts/python tools/test_record.py paper2_e2e_4b tests/test_e2e_paper.py
date +%T > data/run_paper2.done

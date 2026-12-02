# 시험 기록

시험을 돌린 시각, 무엇을 돌렸는지, 결과를 쌓아 둔다(지우지 않고 아래에 더한다).
앞으로는 `tools/test_record.py`로 돌리면 이 표에 줄이 자동으로 더해지고, 출력(`.out`)과 JUnit 결과(`.xml`)가 `data/test_runs/`에 남는다.

- 전체 시험 = 인자 없이 `pytest`(가짜 LLM, 시험 DB `interview_test`). 건너뜀 45개는 실제 LLM·측정 환경변수가 있어야 도는 시험이다.
- 측정·E2E 실제 판 = `REAL_LLM=1`(실제 Anthropic·사내 Ollama). 측정은 합격 기준이 아니라 결과를 모으는 시험이다.

## 11-18 ~ 11-20 (출력 파일에서 모음)

| 끝난 시각 | 무엇 | 결과 | 출력 |
|---|---|---|---|
| 11-18 09:35 | 문제 작성기 시험 | 8 passed | data/author_test.out |
| 11-18 13:19 | D 회귀 | 36 passed, 3 deselected | data/d_regress.out |
| 11-18 13:22 | E2E(가짜) 6·7구간 | 1 passed | data/e2e67.out |
| 11-18 15:02 | 전체 시험 | 386 passed, 6 skipped | data/full5.out |
| 11-18 15:13 | 채용 홈 회귀 | 88 passed | data/home_regress.out |
| 11-18 15:34 | E2E(가짜) 전 구간 | 1 passed | data/e2e_full.out |
| 11-18 15:53 | D 회귀 2 | 36 passed | data/d_regress2.out |
| 11-18 16:45 | D 회귀 3 | 22 passed | data/d_regress3.out |
| 11-18 17:47 | E2E 실제 LLM(문서 → 최종) | 1 passed (34분) | data/e2e_real.out |
| 11-18 19:17 | 전체 시험 | 392 passed, 7 skipped | data/full6.out |
| 11-18 23:58 | 전체 시험 | 402 passed, 7 skipped | data/full7.out |
| 11-19 00:49 | 측정 연결 확인 | 1 passed | data/remeasure_smoke.out |
| 11-19 03:15 | S2 측정(실제) | 17 passed, 1 skipped | data/remeasure_s2.out |
| 11-19 09:21 | S1 측정(실제) | 20 passed | data/remeasure_s1.out |
| 11-19 10:06 | 꼬리 글 측정 | 1 passed | data/remeasure_text.out |
| 11-19 11:27 | 직무별 꼬리 측정 4b | 4 passed | data/remeasure_family_4b.out |
| 11-19 13:07 | 직무별 꼬리 측정 8b | 5 passed | data/remeasure_family_8b.out |
| 11-19 15:05 | 전체 시험 | 415 passed, 45 skipped | data/full_card.out |
| 11-19 16:02 | 카드 측정 ② | 5 passed | data/remeasure_card_4b.out |
| 11-19 16:49 | S2 관련 시험 | 71 passed | data/s2tests_card2.out |
| 11-19 17:45 | 카드 측정 ③ | 5 passed | data/remeasure_card2_4b.out |
| 11-19 18:44 | 전체 시험 | 427 passed, 45 skipped | data/full_card2.out |
| 11-19 20:21 | S2 관련 시험 | 103 passed | data/s2tests_card3.out |
| 11-19 21:12 | 카드 측정 ④ | 5 passed | data/remeasure_card3_4b.out |
| 11-19 22:14 | 전체 시험 | **1 failed**, 431 passed, 45 skipped (test_author CT09, 따로 9/9 두 번 통과 — 가끔 실패, 원인 모름) | data/full_card3.out |
| 11-20 00:13 | S2 관련 시험 | 109 passed | data/s2tests_card4.out |
| 11-20 01:13 | 카드 측정 ⑤ | 5 passed | data/remeasure_card4_4b.out |
| 11-20 02:13 | 전체 시험 | 438 passed, 45 skipped | data/full_card4.out |
| 11-20 10:19 | S2 관련 시험(질문은 카드 상황에 대해) | 109 passed | data/s2tests_card5.out |
| 11-20 11:17 | 카드 측정 ⑥ | 5 passed | data/remeasure_card5_4b.out |
| 11-20 12:20 | 전체 시험 | 438 passed, 45 skipped | data/full_card5.out |
| 11-20 12:37 | S2 관련 시험(점검 3가지: 회사가·때문입니다·보셨나요) | 116 passed | data/s2tests_fix6.out |
| 11-20 13:45 | 논문 E2E 연결 확인(가짜 LLM, 추적 꺼짐) | 1 passed (앞선 두 번은 NUL 버그·총인원 규칙으로 실패 → 고침) | data/paper_dry.out |

## 11-20 화면에서만 본 것(출력 파일 없음)

| 시각 | 무엇 | 결과 |
|---|---|---|
| 12:2x | 끝말·점검 시험(test_yes_no_rewrite, test_checks, DB 없이) | 29 passed |
| 12:4x | 추적·사내 길이·꼬리 카드(test_tracing, test_internal_ctx, test_tail_card) | 25 passed |
| 12:4x | Studio 준비(test_studio) | 1 passed |
| 12:53 | protobuf 7.36 → 6.33 뒤 모델 시험(test_affect, test_ingest_pdf, test_media_face, test_s0, test_s0_api) | 59 passed |
| 12:5x | 검색 재순위(test_search) | 4 passed |
| 13:3x | PDF NUL(test_d_pdf_text) | 2 passed |

## 자동 기록(tools/test_record.py)

| 시작 | 끝 | 이름 | 명령 | 결과 | 출력 |
|---|---|---|---|---|---|
| 11-20 13:53 | 13:53 | yes_no_checks | `pytest tests/test_yes_no_rewrite.py tests/test_d_pdf_text.py` | 23 passed in 1.18s | data/test_runs/20261120_135346_yes_no_checks.out |
| 11-20 13:51 | 14:36 | paper_e2e_traced(논문 PDF로 D→최종, 백엔드, LangSmith 추적 켬) | `REAL_LLM=1 TRACE_TESTS=1 pytest tests/test_e2e_paper.py` | 1 passed in 2703.17s (0:45:03) | data/paper_real.out |
| 11-20 14:40 | 15:41 | full | `pytest` | 457 passed, 46 skipped, 6 warnings in 3688.37s (1:01:28) | data/test_runs/20261120_144007_full.out |
| 11-20 15:55 | 15:57 | pdf_nul | `pytest tests/test_d_pdf_text.py tests/test_ingest_pdf.py` | 10 passed, 6 warnings in 133.06s (0:02:13) | data/test_runs/20261120_155505_pdf_nul.out |
| 11-20 16:25 | 16:33 | paper2_e2e_8b | `REAL_LLM=1 TRACE_TESTS=1 pytest tests/test_e2e_paper.py` | 1 failed in 455.74s (0:07:35) | data/test_runs/20261120_162525_paper2_e2e_8b.out |
| 11-20 16:33 | 16:53 | paper2_e2e_4b | `REAL_LLM=1 TRACE_TESTS=1 pytest tests/test_e2e_paper.py` | 1 failed in 1204.81s (0:20:04) | data/test_runs/20261120_163305_paper2_e2e_4b.out |
| 11-20 16:54 | 16:54 | parse_json_fix | `pytest tests/test_d_pdf_text.py tests/test_tracing.py tests/test_internal_ctx.py` | 15 passed in 3.11s | data/test_runs/20261120_165406_parse_json_fix.out |
| 11-20 16:54 | 17:47 | paper2_e2e_8b | `REAL_LLM=1 TRACE_TESTS=1 pytest tests/test_e2e_paper.py` | 1 passed in 3177.41s (0:52:57) | data/test_runs/20261120_165421_paper2_e2e_8b.out |
| 11-20 17:47 | 17:47 | paper2_e2e_4b | `REAL_LLM=1 TRACE_TESTS=1 pytest tests/test_e2e_paper.py` | 종료 코드 0 | data/test_runs/20261120_174724_paper2_e2e_4b.out |
| 11-20 17:47 | 17:47 | (위 줄 보충) paper2_e2e_4b | — | **1 skipped**: 계정주 결정으로 4b 논문 E2E 는 건너뜀(data/paper_e2e.skip). 기록 도구가 'skipped' 를 못 읽어 '종료 코드 0'으로 적혔고, 도구를 고쳤다 | data/test_runs/20261120_174724_paper2_e2e_4b.out |
| 11-20 17:47 | 20:20 | remeasure_card6_8b | `REAL_LLM=1 TRACE_TESTS=1 REMEASURE=1 pytest tests/test_remeasure_s2.py` | 5 passed in 9188.88s (2:33:08) | data/test_runs/20261120_174734_remeasure_card6_8b.out |
| 11-20 21:55 | 22:54 | remeasure_card7_sim2_4b | `REAL_LLM=1 TRACE_TESTS=1 REMEASURE=1 pytest tests/test_remeasure_s2.py` | 5 passed in 3548.97s (0:59:08) | data/test_runs/20261120_215507_remeasure_card7_sim2_4b.out |
| 11-20 22:54 | 00:52 | remeasure_card7_sim2_8b | `REAL_LLM=1 TRACE_TESTS=1 REMEASURE=1 pytest tests/test_remeasure_s2.py` | 5 passed in 7106.19s (1:58:26) | data/test_runs/20261120_225422_remeasure_card7_sim2_8b.out |
| 11-21 08:54 | 09:50 | remeasure_card8_sim3_4b | `REAL_LLM=1 TRACE_TESTS=1 REMEASURE=1 pytest tests/test_remeasure_s2.py` | 5 passed in 3356.35s (0:55:56) | data/test_runs/20261121_085441_remeasure_card8_sim3_4b.out |
| 11-21 09:50 | 12:13 | remeasure_card8_sim3_8b | `REAL_LLM=1 TRACE_TESTS=1 REMEASURE=1 pytest tests/test_remeasure_s2.py` | 5 passed in 8537.17s (2:22:17) | data/test_runs/20261121_095043_remeasure_card8_sim3_8b.out |
| 11-21 12:53 | 12:53 | set_8b_v3 | `pytest tests/test_internal_ctx.py tests/test_tracing.py tests/test_remeasure_s2.py` | 11 passed, 18 skipped in 4.86s | data/test_runs/20261121_125310_set_8b_v3.out |
| 11-21 21:55 | 22:55 | r2-fix | `pytest` | 1 failed, 461 passed, 46 skipped, 6 warnings in 3638.83s (1:00:38) | data/test_runs/20261121_215506_r2-fix.out |

# 검색 평가 결과 (20261124-213356)

- 묶음: `data\retrieval_eval\eval_set_v1.json` (사례 53개, 상태 draft-needs-owner-review)
- 설정: fusion=off, exact_vector=False, embed_model=bge-m3, rrf_k=60, candidates_per_arm=20
- **정답은 메타데이터에서 기계적으로 뽑은 초안이다. 계정주 검토 전에는 이 숫자를 믿지 않는다.**

## 범위별(주 단위: 각 사례의 gold_level)

| 범위 | 출처 | n | recall@k | success@k | hit@1 | MRR | nDCG@k | precision@k |
|---|---|---|---|---|---|---|---|---|
| s0_jdcheck | real | 5 | 0.636 | 1.0 | 0.6 | 0.8 | 0.636 | 0.4 |
| s1_units | real | 2 | 0.244 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 |
| s1_units | synthetic | 9 | 0.544 | 0.778 | 0.556 | 0.648 | 0.566 | 0.296 |
| s2_main | synthetic | 11 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 0.2 |
| s2_tail1 | real | 3 | 0.667 | 0.667 | 0.667 | 0.667 | 0.667 | 0.333 |
| s2_tail1 | synthetic | 10 | 1.0 | 1.0 | 0.8 | 0.9 | 0.926 | 0.5 |
| s2_tail2 | real | 1 | 0.4 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 |
| s2_tail2 | synthetic | 12 | 0.792 | 0.833 | 0.75 | 0.792 | 0.77 | 0.417 |
| **전체** | | 53 | 0.782 | 0.906 | 0.774 | 0.836 | 0.807 | 0.394 |
| **전체·실제** | | 11 | 0.551 | 0.909 | 0.727 | 0.818 | 0.743 | 0.545 |
| **전체·합성** | | 42 | 0.843 | 0.905 | 0.786 | 0.841 | 0.824 | 0.354 |

범위 평균(macro): {"recall": 0.762, "success": 0.917, "hit1": 0.755, "mrr": 0.833, "ndcg": 0.787, "precision": 0.39}

- 정답 문서가 필터 밖에 있는 사례: 없음
- 기록과 다시 돌린 상위 k 의 순서가 다른 사례: ['s0r-app3-u10', 's0r-app5-u1'] / 구성까지 다른 사례: 없음
- RRF 동점이 상위 k 안에 있는 사례: ['mS-DRN-FE', 'mS-PAY-FE', 'mS-PAY-BE', 'mS-TKT-FE', 't1S-PAY-FE', 't1S-PAY-BE', 't2S-FAC-1', 't2S-PAY-1', 's0r-app3-u10', 's0r-app4-u5', 's0r-app5-u1']
- 자르는 자리(k 번째 = k+1 번째)가 동점인 사례: ['t2S-CSB-2'] (search() 는 동점 순서를 정하지 않아 실행마다 달라질 수 있다. PYTHONHASHSEED=0)
- 벡터 비교에서 뺀 다른 모델 청크 수 합계(RC-47): 0

## 사례별

| 사례 | 범위 | 출처 | k | 정답 수 | 필터 안 정답 | 1위 | 상위 k 의 정답 | recall | MRR | 재현 |
|---|---|---|---|---|---|---|---|---|---|---|
| t1r-s1-i3 | s2_tail1 | real | 2 | 1 | 1 | INC-TKT-10#s9 | 0 | 0.00 | 0.00 | - |
| t1r-s1-i5 | s2_tail1 | real | 2 | 1 | 1 | INC-MED-02#s9 | 2 | 1.00 | 1.00 | - |
| t1r-s1-i7 | s2_tail1 | real | 2 | 1 | 1 | PRJ-DRN-2#s13 | 1 | 1.00 | 1.00 | - |
| t2r-s1-i8 | s2_tail2 | real | 2 | 5 | 5 | RES-DRN-05#s4 | 2 | 0.40 | 1.00 | - |
| mS-CSB-FE | s2_main | synthetic | 5 | 1 | 1 | PRJ-CSB-3D#s3 | 1 | 1.00 | 1.00 | - |
| mS-CSB-BE | s2_main | synthetic | 5 | 1 | 1 | PRJ-CSB-3A#s4 | 1 | 1.00 | 1.00 | - |
| mS-DRN-FE | s2_main | synthetic | 5 | 1 | 1 | PRJ-DRN-3#s9 | 1 | 1.00 | 1.00 | - |
| mS-DRN-BE | s2_main | synthetic | 5 | 1 | 1 | PRJ-DRN-3#s6 | 1 | 1.00 | 1.00 | - |
| mS-FAC-BE | s2_main | synthetic | 5 | 1 | 1 | PRJ-FAC-3D#s6 | 1 | 1.00 | 1.00 | - |
| mS-MED-FE | s2_main | synthetic | 5 | 1 | 1 | PRJ-MED-3#s10 | 1 | 1.00 | 1.00 | - |
| mS-MED-BE | s2_main | synthetic | 5 | 1 | 1 | PRJ-MED-3#s7 | 1 | 1.00 | 1.00 | - |
| mS-PAY-FE | s2_main | synthetic | 5 | 1 | 1 | PRJ-PAY-3D#s4 | 1 | 1.00 | 1.00 | - |
| mS-PAY-BE | s2_main | synthetic | 5 | 1 | 1 | PRJ-PAY-3A#s4 | 1 | 1.00 | 1.00 | - |
| mS-TKT-FE | s2_main | synthetic | 5 | 1 | 1 | PRJ-TKT-3#s6 | 1 | 1.00 | 1.00 | - |
| mS-TKT-BE | s2_main | synthetic | 5 | 1 | 1 | PRJ-TKT-3#s3 | 1 | 1.00 | 1.00 | - |
| t1S-CSB-FE | s2_tail1 | synthetic | 2 | 1 | 1 | INC-CSB-02#s2 | 1 | 1.00 | 1.00 | - |
| t1S-CSB-BE | s2_tail1 | synthetic | 2 | 1 | 1 | INC-CSB-01#s1 | 2 | 1.00 | 1.00 | - |
| t1S-DRN-FE | s2_tail1 | synthetic | 2 | 1 | 1 | INC-DRN-02#s2 | 2 | 1.00 | 1.00 | - |
| t1S-DRN-BE | s2_tail1 | synthetic | 2 | 1 | 1 | INC-DRN-04#s6 | 2 | 1.00 | 1.00 | - |
| t1S-MED-FE | s2_tail1 | synthetic | 2 | 1 | 1 | INC-MED-02#s9 | 2 | 1.00 | 1.00 | - |
| t1S-MED-BE | s2_tail1 | synthetic | 2 | 1 | 1 | INC-MED-01#s1 | 2 | 1.00 | 1.00 | - |
| t1S-PAY-FE | s2_tail1 | synthetic | 2 | 1 | 1 | ISS-PAY-03#s1 | 1 | 1.00 | 0.50 | - |
| t1S-PAY-BE | s2_tail1 | synthetic | 2 | 1 | 1 | INC-PAY-01#s5 | 2 | 1.00 | 1.00 | - |
| t1S-TKT-FE | s2_tail1 | synthetic | 2 | 1 | 1 | INC-TKT-07#s5 | 1 | 1.00 | 0.50 | - |
| t1S-TKT-BE | s2_tail1 | synthetic | 2 | 1 | 1 | INC-TKT-01#s7 | 2 | 1.00 | 1.00 | - |
| t2S-CSB-1 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-CSB-01#s9 | 2 | 1.00 | 1.00 | - |
| t2S-CSB-2 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-CSB-03#s9 | 2 | 1.00 | 1.00 | - (자르는 자리 동점) |
| t2S-DRN-1 | s2_tail2 | synthetic | 2 | 2 | 2 | PRJ-DRN-1#s1 | 1 | 0.50 | 1.00 | - |
| t2S-DRN-2 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-DRN-07#s2 | 2 | 1.00 | 1.00 | - |
| t2S-FAC-1 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-FAC-04#s2 | 2 | 1.00 | 1.00 | - |
| t2S-FAC-2 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-FAC-02#s2 | 2 | 1.00 | 1.00 | - |
| t2S-MED-1 | s2_tail2 | synthetic | 2 | 1 | 1 | PRJ-MED-1#s1 | 1 | 1.00 | 0.50 | - |
| t2S-MED-2 | s2_tail2 | synthetic | 2 | 2 | 2 | PRJ-MED-1#s4 | 0 | 0.00 | 0.00 | - |
| t2S-PAY-1 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-PAY-01#s2 | 2 | 1.00 | 1.00 | - |
| t2S-PAY-2 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-PAY-02#s2 | 2 | 1.00 | 1.00 | - |
| t2S-TKT-1 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-TKT-06#s2 | 2 | 1.00 | 1.00 | - |
| t2S-TKT-2 | s2_tail2 | synthetic | 2 | 2 | 2 | RES-TKT-09#s2 | 0 | 0.00 | 0.00 | - |
| s1r-app3 | s1_units | real | 3 | 16 | 16 | CRT-JDC-FE#JDC-FE-01 | 3 | 0.19 | 1.00 | 같음 |
| s1r-app5 | s1_units | real | 3 | 10 | 10 | CRT-JDC-FE#JDC-FE-03 | 3 | 0.30 | 1.00 | 같음 |
| s1S-backtrack | s1_units | synthetic | 3 | 1 | 1 | CRT-JDC-FE#JDC-FE-30 | 1 | 1.00 | 1.00 | - |
| s1S-bfsdfs | s1_units | synthetic | 3 | 5 | 5 | CRT-JDC-FE#JDC-FE-03 | 1 | 0.20 | 1.00 | - |
| s1S-bitmask | s1_units | synthetic | 3 | 1 | 1 | UNT-A48#s1 | 0 | 0.00 | 0.00 | - |
| s1S-hash | s1_units | synthetic | 3 | 5 | 5 | UNT-A48#s1 | 1 | 0.20 | 0.33 | - |
| s1S-prefix | s1_units | synthetic | 3 | 3 | 3 | CRT-JDC-FE#JDC-FE-02 | 0 | 0.00 | 0.00 | - |
| s1S-shortest | s1_units | synthetic | 3 | 1 | 1 | CRT-JDC-FE#JDC-FE-20 | 1 | 1.00 | 1.00 | - |
| s1S-sort | s1_units | synthetic | 3 | 2 | 2 | CRT-JDC-FE#JDC-FE-01 | 1 | 0.50 | 0.50 | - |
| s1S-tree | s1_units | synthetic | 3 | 2 | 2 | CRT-JDC-FE#JDC-FE-03 | 2 | 1.00 | 1.00 | - |
| s1S-twoptr | s1_units | synthetic | 3 | 1 | 1 | CRT-JDC-FE#JDC-FE-29 | 1 | 1.00 | 1.00 | - |
| s0r-app3-u10 | s0_jdcheck | real | 5 | 2 | 2 | CRT-JDC-FE#JDC-FE-05 | 1 | 0.50 | 0.50 | 순서만 다름 |
| s0r-app3-u11 | s0_jdcheck | real | 5 | 7 | 7 | CRT-JDC-FE#JDC-FE-15 | 3 | 0.43 | 1.00 | 같음 |
| s0r-app4-u5 | s0_jdcheck | real | 5 | 2 | 2 | CRT-JDC-FE#JDC-FE-27 | 1 | 0.50 | 0.50 | 같음 |
| s0r-app4-u6 | s0_jdcheck | real | 5 | 4 | 4 | CRT-JDC-FE#JDC-FE-18 | 3 | 0.75 | 1.00 | 같음 |
| s0r-app5-u1 | s0_jdcheck | real | 5 | 2 | 2 | CRT-JDC-FE#JDC-FE-18 | 2 | 1.00 | 1.00 | 순서만 다름 |

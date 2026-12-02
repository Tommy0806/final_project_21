# 검색 평가 결과 (20261124-213336)

- 묶음: `data\retrieval_eval\eval_set_v1.json` (사례 26개, 상태 draft-needs-owner-review)
- 설정: fusion=on, exact_vector=True, embed_model=bge-m3, rrf_k=60, candidates_per_arm=20
- **정답은 메타데이터에서 기계적으로 뽑은 초안이다. 계정주 검토 전에는 이 숫자를 믿지 않는다.**

## 범위별(주 단위: 각 사례의 gold_level)

| 범위 | 출처 | n | recall@k | success@k | hit@1 | MRR | nDCG@k | precision@k |
|---|---|---|---|---|---|---|---|---|
| s2_tail1 | real | 3 | 0.667 | 0.667 | 0.333 | 0.5 | 0.544 | 0.333 |
| s2_tail1 | synthetic | 10 | 1.0 | 1.0 | 0.8 | 0.9 | 0.926 | 0.5 |
| s2_tail2 | real | 1 | 0.4 | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 |
| s2_tail2 | synthetic | 12 | 0.75 | 0.75 | 0.667 | 0.708 | 0.719 | 0.375 |
| **전체** | | 26 | 0.823 | 0.846 | 0.692 | 0.769 | 0.789 | 0.442 |
| **전체·실제** | | 4 | 0.6 | 0.75 | 0.5 | 0.625 | 0.658 | 0.5 |
| **전체·합성** | | 22 | 0.864 | 0.864 | 0.727 | 0.795 | 0.813 | 0.432 |

범위 평균(macro): {"recall": 0.823, "success": 0.846, "hit1": 0.692, "mrr": 0.77, "ndcg": 0.789, "precision": 0.443}

- 정답 문서가 필터 밖에 있는 사례: 없음
- 기록과 다시 돌린 상위 k 의 순서가 다른 사례: 없음 / 구성까지 다른 사례: 없음
- RRF 동점이 상위 k 안에 있는 사례: ['t1r-s1-i7', 't1S-PAY-FE', 't1S-PAY-BE']
- 자르는 자리(k 번째 = k+1 번째)가 동점인 사례: 없음 (search() 는 동점 순서를 정하지 않아 실행마다 달라질 수 있다. PYTHONHASHSEED=0)
- 벡터 비교에서 뺀 다른 모델 청크 수 합계(RC-47): 0

## 사례별

| 사례 | 범위 | 출처 | k | 정답 수 | 필터 안 정답 | 1위 | 상위 k 의 정답 | recall | MRR | 재현 |
|---|---|---|---|---|---|---|---|---|---|---|
| t1r-s1-i3 | s2_tail1 | real | 2 | 1 | 1 | INC-TKT-10#s9 | 0 | 0.00 | 0.00 | - |
| t1r-s1-i5 | s2_tail1 | real | 2 | 1 | 1 | INC-MED-02#s8 | 2 | 1.00 | 1.00 | - |
| t1r-s1-i7 | s2_tail1 | real | 2 | 1 | 1 | INC-DRN-02#s6 | 1 | 1.00 | 0.50 | - |
| t2r-s1-i8 | s2_tail2 | real | 2 | 5 | 5 | RES-DRN-06#s9 | 2 | 0.40 | 1.00 | - |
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
| t2S-CSB-1 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-CSB-01#s2 | 2 | 1.00 | 1.00 | - |
| t2S-CSB-2 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-CSB-03#s8 | 2 | 1.00 | 1.00 | - |
| t2S-DRN-1 | s2_tail2 | synthetic | 2 | 2 | 2 | RES-DRN-06#s6 | 0 | 0.00 | 0.00 | - |
| t2S-DRN-2 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-DRN-07#s2 | 2 | 1.00 | 1.00 | - |
| t2S-FAC-1 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-FAC-04#s2 | 2 | 1.00 | 1.00 | - |
| t2S-FAC-2 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-FAC-02#s8 | 2 | 1.00 | 1.00 | - |
| t2S-MED-1 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-MED-06#s9 | 1 | 1.00 | 0.50 | - |
| t2S-MED-2 | s2_tail2 | synthetic | 2 | 2 | 2 | PRJ-MED-1#s1 | 0 | 0.00 | 0.00 | - |
| t2S-PAY-1 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-PAY-01#s9 | 2 | 1.00 | 1.00 | - |
| t2S-PAY-2 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-PAY-02#s2 | 2 | 1.00 | 1.00 | - |
| t2S-TKT-1 | s2_tail2 | synthetic | 2 | 1 | 1 | RES-TKT-06#s2 | 2 | 1.00 | 1.00 | - |
| t2S-TKT-2 | s2_tail2 | synthetic | 2 | 2 | 2 | RES-TKT-09#s2 | 0 | 0.00 | 0.00 | - |

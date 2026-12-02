# 검색 품질 평가 묶음과 도구

공용 검색 `search()`(app/rag/search.py)를 **시스템이 실제로 부르는 방식(같은 필터·같은 k·같은 지원 건)** 으로 돌려 recall@k·hit@1·MRR·nDCG@k 를 잰다. 검색을 바꾸거나 새 코퍼스 판을 올렸을 때 숫자로 비교하려는 것이다.

> **상태: `draft-needs-owner-review`.** 정답(gold)은 코퍼스 메타데이터에서 기계적으로 뽑은 초안이다. 사람이 고른 정답이 아니다. **계정주가 묶음을 검토하기 전에는 이 숫자를 믿지 않는다.** 검토가 끝난 사례는 `status` 를 `owner-reviewed-<날짜>` 로 바꾼다.

## 파일

| 파일 | 내용 |
|---|---|
| `eval_set_v1.json` | 평가 묶음(사례 53개). `rules` 에 정답 규칙 전문, `cases` 에 사례 |
| `<시각 또는 이름>/results.json` | 한 번 돌린 결과. 사례마다 상위 k 결과(섹션·문서·BM25 순위·벡터 순위·RRF), 정답 여부, 필터 안 정답 수, 동점, 재현 확인 |
| `<시각 또는 이름>/summary.md` | 범위별·출처별 표와 사례별 표 |
| `../../tools/retrieval_eval_build.py` | 묶음 만들기(읽기 전용, LLM·임베딩 없음) |
| `../../tools/retrieval_eval.py` | 평가 실행(읽기 전용, LLM 없음, 질의 임베딩만 bge-m3) |
| `../../tests/test_retrieval_eval.py` | 지표 계산과 묶음 꼴 시험(데모 DB 필요 없음) |

## 사례를 만든 방법

질의는 되도록 **기록된 실제 글**을 쓰고, 모자란 범위는 **코퍼스 글에서 정해진 규칙으로 만든 합성 질의**로 채웠다. 합성 질의는 LLM 을 쓰지 않고, `query_source` 가 `synthetic:` 으로 시작한다.

| 범위 | 실제 | 합성 | 질의 출처 | 필터(시스템과 같게) | k |
|---|---|---|---|---|---|
| `s2_main` 본 질문 | 0 | 11 | 3급 프로젝트 소제목 | tier 3, 2차, 직군, ct_band, PUB 제외 | 5 (`s2.search_k.main`) |
| `s2_tail1` 꼬리 1 | 3 | 10 | 실제: 데모 면접(세션 1)의 본 질문 답변 / 합성: 장애 회고 공개판 제목 | tier 2, 2차, 직군, 주제 | 2 (`s2.search_k.tail`) |
| `s2_tail2` 꼬리 2 | 1 | 12 | 실제: 데모 면접의 꼬리 1 답변 / 합성: tier 2 상황 섹션 앞 300자 | tier 1, 2차, 주제(대체 경로) | 2 |
| `s1_units` 코딩 3번 | 2 | 9 | 실제: `coding_result.s1_trace` 의 벡터·BM25 질의 그대로 / 합성: 단위 코드 설명서의 설명 글 | tier 0, 직군, `UNT-A`·`CRT-JDC` 접두어 | 3 (`coding.search_k`) |
| `s0_jdcheck` 1차 강점 | 5 | 0 | 데모 DB `resume_text_units` 의 요약(경력 수행 직무·보유기술) | tier 0, 1차, `CRT-JDC-<직군>`, 레벨 | 5 (`retrieval_pairs.top_k`) |

- 검색은 지원 건이 있어야 하고 코퍼스 판을 지원 건의 공고에서 읽는다(R11). 모든 사례를 1110c 공고에 묶인 데모 지원 건에 묶었다. FE 사례는 3번(JP-FE-01), BE 사례는 1번(JP-BE-03), S1·S0 의 실제 사례는 기록이 나온 지원 건(3·4·5번)이다. 사례마다 `application_id`·`posting_code` 에 적었다.
- 실제 화상 답변은 데모 DB 세션 1(지원 건 3)뿐이다. `data/remeasure*/` 의 측정 기록은 답변은 많지만 **본 질문·꼬리 문서 ID 가 남아 있지 않아** 정답을 메타데이터로 이을 수 없어서 쓰지 못했다(아래 "계정주가 정할 것").
- 꼬리 1 의 "본 질문 사건의 상세판(paired_doc) 먼저" 경로는 키 조회라(정답이 정해져 있다) 재지 않았다. 재는 것은 그 뒤의 일반 필터 검색(`find`)이다. 꼬리 2 도 "related 먼저" 경로가 아니라 대체 경로(tier 1, 2차, 같은 주제)를 잰다.
- 화상 꼬리 검색의 BM25 질의는 시스템에서 `답변 + 에이전트 말` 이다. 여기서는 에이전트 말을 비워 둔다(규칙판과 같다).
- S1 실제 사례는 기록된 질의를 그대로 넣었고, 다시 돌린 상위 10이 기록과 같은지 확인한다(`replay_same_topk`). S0 도 기록된 `resume_evidence` 와 비교한다.

## 정답 규칙

사례마다 `gold_rule` 에 같은 글이 들어 있다. `gold_level` 이 `doc` 이면 문서 단위, `chunk` 이면 섹션 단위로 잰다.

- **s2_tail1 실제** — 본 질문 문서 M = 그 본 질문 turn 의 `meta.doc_ids[0]`. M 에 `paired_doc` 이 있으면(장애 회고 공개판) 정답 = {M.paired_doc}(같은 사건의 상세판, 07a 3.2). M 이 `PRJ-<제품>-3*` 이면 정답 = {`PRJ-<제품>-2`}(같은 제품의 2급 프로젝트). 문서 단위.
- **s2_tail2 실제** — 꼬리 1 turn 의 `meta.doc_ids[0]` = T. 정답 = T 의 모든 섹션 `related` 가운데 tier 1 문서(`toolbox._related_tier1` 과 같은 규칙). 문서 단위.
- **s2_main 합성** — 제품마다·직군(FE·BE)마다, 3급 프로젝트에서 제목에 `>` 가 있고 `ct_band='중'` 인 첫 섹션 S. 질의 = 마지막 `>` 뒤 소제목(앞 번호와 끝 `(하|중|상)` 을 뗀 글). 정답 = {S}(섹션 단위). FAC 는 FE 섹션이 없어 11건이다.
- **s2_tail1 합성** — 제품마다·직군마다, 상세판에 그 직군 섹션이 있는 첫 장애 회고 공개판 P. 질의 = P 의 제목에서 `<제품명> 장애 회고: ` 와 ` (공개판)` 을 뗀 글. 정답 = {P.paired_doc}. 문서 단위.
- **s2_tail2 합성** — 제품마다 서로 다른 tier 2 문서 2개에서, `related` 에 tier 1 문서가 있는 첫 상황(situation) 섹션 C. 질의 = C 본문 앞 300자. 정답 = C.related 가운데 tier 1·2차 문서. 문서 단위.
- **s1_units 실제** — 질의 유형 집합 A = 1·2번 리뷰 요약의 사용 알고리즘 ∪ 약점 태그 ∪ 틀린 유형(needed). 정답 = 검색 대상(UNT-A·CRT-JDC, 지원 직군, tier 0) 섹션 가운데 유형이 A 와 겹치는 것. 유형은 `app/s1/retrieve.hit_types` 와 같다(UNT-A 는 `algo` 칸, JDC 는 "연결 알고리즘 유형" 줄). 섹션 단위.
- **s1_units 합성** — FE 섹션이 있는 알고리즘 유형 a 마다 첫 UNT-A 문서 U. 벡터 질의 = U 의 "### 설명서" 부분(가상 설명서와 같은 꼴), BM25 질의 = 유형 이름 + 직군 JD 역량 키워드(`search_units` 와 같은 꼴). U 자신은 `exclude_doc_ids` 로 뺀다. 정답 = 같은 필터 안에서 유형에 a 가 들어 있는 섹션. 섹션 단위.
- **s0_jdcheck 실제** — 정답 = `CRT-JDC-<직군>` 항목 가운데 "역량 키워드" 낱말이 하나라도 질의 글에 (대소문자 무시) 그대로 들어 있는 것. 일치한 낱말은 사례의 `matched_keywords` 에 있다. 낱말 일치 규칙이라 BM25 쪽에 유리하다. 섹션 단위.

## 지표

`tools/retrieval_eval.py` 의 `score()`. 순위 목록은 섹션 단위면 결과 섹션 순서, 문서 단위면 결과에 처음 나온 순서의 문서(중복 없이)다.

- recall@k = 상위 k 안의 정답 수 / 정답 수. 정답이 k 보다 많으면 1 이 될 수 없다(S1 실제·꼬리 2 실제).
- success@k = 상위 k 안에 정답이 하나라도. hit@1 = 1위가 정답. MRR = 1/첫 정답 순위(k 안에서만).
- nDCG@k = 이진 관련도, 이상값은 정답 min(정답 수, k)개가 앞에 있을 때. precision@k = 상위 k 안 정답 수 / k.
- 범위별 평균, 출처(실제·합성)별 평균, 전체 평균, 범위 평균(macro)을 낸다.
- 진단: 정답이 필터 안에 들어올 수 있는지(`gold_docs_in_pool`), 상위 k 안과 자르는 자리의 RRF 동점, 기록과의 재현.

## 돌리는 법

interview 폴더에서. DB 주소는 직접 넘긴다(.env 를 읽지 않는다). LangSmith 추적은 도구가 끈다.

```
# 묶음을 다시 만든다(같은 DB·같은 코퍼스면 같은 묶음이 나온다)
python tools/retrieval_eval_build.py --db postgresql://postgres:1234@localhost:5434/interview

# 평가. 결과는 data/retrieval_eval/<시각>/
set PYTHONHASHSEED=0        (PowerShell: $env:PYTHONHASHSEED="0", bash: export PYTHONHASHSEED=0)
python tools/retrieval_eval.py --db postgresql://postgres:1234@localhost:5434/interview
python tools/retrieval_eval.py --db ... --scope s2_tail1 --scope s2_tail2 --fusion on --out data/retrieval_eval/<이름>
python tools/retrieval_eval.py --db ... --exact-vector off

# 시험(데모 DB 필요 없음)
python -m pytest tests/test_retrieval_eval.py -q
```

- `--fusion on`: 꼬리 범위를 toolbox 와 같은 `fused_search()` 로 돌린다. 단 시스템의 개념 나누기는 사내 LLM 이라 쓰지 않고 **문장 나누기**로 대신한다(`split_sentences`, 문장 4개까지). 문장이 `min_concepts`(2) 미만이면 시스템처럼 보통 검색으로 간다. 그래서 이 숫자는 "실제 Fusion" 이 아니다. 실제 개념 나누기로 재려면 `tools/fusion_compare/` 를 쓴다.
- `--exact-vector on|off`: `search.exact_vector` 를 이 실행 안에서만 바꾼다. 설정 파일은 고치지 않는다.
- **`PYTHONHASHSEED` 를 고정하고 돌린다.** `search()` 는 RRF 점수가 같은 섹션의 순서를 정하지 않아 순서가 파이썬 해시 씨앗(실행마다 다름)에 따라 바뀐다. 씨앗을 고정하지 않으면 hit@1·MRR 이 실행마다 조금 달라질 수 있다. 동점 사례는 summary.md 에 나온다.
- 도구는 연결을 읽기 전용(`default_transaction_read_only = on`)으로 열고, 검색 함수가 하는 SELECT 만 한다. DB 에 쓰지 않는다. Ollama 에 bge-m3 가 떠 있어야 한다.

## 기준 결과 (2026-11-24, 데모 DB, PYTHONHASHSEED=0)

`20261124-baseline/` (설정 그대로: fusion 은 검색 함수 단독이라 꺼진 상태, exact_vector=true).

| 범위 | n | recall@k | success@k | hit@1 | MRR | nDCG@k |
|---|---|---|---|---|---|---|
| s2_main (합성 11) | 11 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| s2_tail1 (실제 3 + 합성 10) | 13 | 0.92 | 0.92 | 0.77 | 0.85 | 0.87 |
| └ 실제 3 | 3 | 0.67 | 0.67 | 0.67 | 0.67 | 0.67 |
| s2_tail2 (실제 1 + 합성 12) | 13 | 0.76 | 0.85 | 0.77 | 0.81 | 0.79 |
| s1_units (실제 2 + 합성 9) | 11 | 0.49 | 0.82 | 0.64 | 0.71 | 0.65 |
| s0_jdcheck (실제 5) | 5 | 0.64 | 1.00 | 0.60 | 0.80 | 0.64 |
| 전체 | 53 | 0.78 | 0.91 | 0.77 | 0.84 | 0.81 |

- `20261124-exact-off/`: exact_vector=false 로 돌려도 53건 모두 같은 결과였다.
- `20261124-fusion-on/`(꼬리만, 문장 나누기): 꼬리 1 실제의 hit@1 0.67→0.33, 꼬리 2 합성의 recall 0.79→0.75. 합성 꼬리 1 질의(제목)는 한 문장이라 Fusion 이 쓰이지 않아 같다. 문장 나누기는 시스템의 개념 나누기가 아니므로 Fusion 판단에 쓰지 않는다.
- 해석할 때: 합성 본 질문·꼬리 1 은 제목·소제목으로 같은 문서를 찾는 쉬운 시험이라 1.0 에 가깝다(검색이 망가졌는지 보는 바닥 시험). 실제 사례는 11건뿐이다.

## 사례를 더하는 법

1. 가능하면 `retrieval_eval_build.py` 에 규칙을 더한다(같은 DB 면 같은 묶음이 나오게). 새 규칙은 `RULES` 에 글로 적고 사례의 `gold_rule` 에 그 글을 넣는다.
2. 손으로 더할 때는 `eval_set_v1.json` 의 `cases` 에 아래 칸을 다 채운다. 시험(`test_retrieval_eval.py`)이 꼴을 본다.
   - `id`(겹치지 않게), `scope`(`s2_main`·`s2_tail1`·`s2_tail2`·`s1_units`·`s0_jdcheck`), `query`, `bm25_query`(없으면 null = query 와 같음)
   - `query_source`: `real:<어디서>` 또는 `synthetic:<규칙>`. 실제 글이 먼저다. 합성은 코퍼스 글에서 규칙으로만 만든다
   - `filters`: `app.rag.search.Filters` 칸 이름 그대로(시스템이 그 범위에서 쓰는 필터), `k`: 시스템의 k
   - `application_id`·`posting_code`·`corpus_version`: 그 판에 고정된 공고의 지원 건
   - `gold_doc_ids`, 섹션 단위면 `gold_chunk_ids`, `gold_level`, `gold_rule`(메타데이터에서 어떻게 뽑았는지. 지어낸 정답은 넣지 않는다)
   - `status`: `draft-needs-owner-review`
3. 새 코퍼스 판을 잴 때는 그 판에 고정된 공고의 지원 건으로 묶음을 다시 만든다(`retrieval_eval_build.py` 의 `DEPT_APP` 과 `corpus_version`).
4. 묶음을 크게 바꾸면 `eval_set_v2.json` 으로 새로 만든다. 이전 결과와 비교할 수 있게 v1 은 고치지 않는다.

## 계정주가 검토할 것

- 정답 규칙이 "관련 있다"를 제대로 대신하는지. 특히 꼬리 1 실제에서 본 질문이 3급 프로젝트일 때 정답을 `PRJ-<제품>-2` 하나로 둔 것(t1r-s1-i3 은 같은 주제의 장애 상세판 INC-TKT-10 을 찾아 0점이 됐고, 실제 면접도 그 문서를 썼다), S0 의 낱말 일치 규칙, S1 의 "같은 유형이면 관련" 규칙.
- 합성 사례를 묶음에 둘지, 실제 사례만 셀지.
- 실제 화상 사례를 늘리려면 측정 기록(`tests/test_remeasure_s2.py` 가 만드는 JSON)에 turn 의 `doc_ids` 를 남겨야 한다. 지금은 남기지 않는다.

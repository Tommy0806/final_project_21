# 꼬리 검색 RAG-Fusion 끔/켬 비교 도구

`s2.tail_fusion.enabled` 를 끈 상태와 켠 상태로 **같은 실제 답변**을 꼬리 검색·꼬리 질문 생성에 넣고, 근거와 질문이 얼마나 달라지는지 사내 모델로 판정한다. 2026-11-23 에 10건을 돌렸고, 계정주는 이 결과를 보고 Fusion 을 켜기로 했다(settings.yaml `tail_fusion.enabled: true`).

## 무엇을 재나

사례 하나는 `data/remeasure_card8/8b` 의 실제 측정 답변 하나다(지원자 역할 모델 v3, good). 꼬리 1 사례는 본 질문 답변이고, 꼬리 2 사례는 꼬리 1 답변이다. 사례마다 끈 쪽과 켠 쪽을 한 번씩 돌린다(세션은 따로). 검색과 질문 생성은 `Toolbox.search_evidence` → `write_question` 그대로(규칙판 경로)다.

| 지표 | 뜻 | 판정 |
|---|---|---|
| 개념 직접(coverage2) | 켠 쪽이 나눈 개념 가운데, 찾은 근거 섹션 하나라도 그 개념을 직접 다룬(2점) 비율 | 사내 모델, 0·1·2 |
| 답변 관련(answer_rel) | 근거 섹션이 직전 답변 전체와 얼마나 관련 있나(섹션 평균) | 사내 모델, 0·1·2 |
| 이어짐(on_topic) | 꼬리 질문이 직전 답변의 방법·판단에서 이어지나 | 사내 모델, 0·1·2 |
| 근거 사용(uses_ev) | 상황 카드·질문이 근거 문서의 상황을 다루나 | 사내 모델, 0·1·2 |
| 안전틀·고쳐 씀·카드 | 질문 점검 결과(`checks`) | 코드 기록 |
| 시간 | 검색 시간, 검색부터 질문까지 걸린 시간(초) | 잰 값 |

판정할 때는 켠 쪽이 나눈 개념 목록 하나로 두 쪽 근거를 함께 본다. 근거 순서는 사례 ID 를 씨앗으로 섞고, 어느 쪽 근거인지 판정 모델에 알리지 않는다.

## 돌리는 법

interview 폴더에서 돌린다.

```
python tools/fusion_compare/run_compare.py                      # 10건 전부. 결과는 data/fusion_compare/<오늘 날짜>/raw/
python tools/fusion_compare/run_compare.py --out data/fusion_compare/2026-12-01 c01 c08   # 일부만
python tools/fusion_compare/summarize.py data/fusion_compare/2026-12-01                    # summary.md·summary.json
```

- `--src`: 측정 기록 폴더(기본 `data/remeasure_card8/8b`). `--out`: 결과 폴더(기본 `data/fusion_compare/<오늘 날짜>`).
- `raw/cNN.json` 이 이미 있으면 그 사례는 건너뛴다. 중간에 끊겨도 다시 돌리면 이어서 한다.
- `summarize.py` 는 `raw/` 만 읽는다. LLM·DB 를 부르지 않으므로 몇 번이든 다시 돌려도 된다.
- 필요한 것: Ollama 에 사내 모델(설정 `llm.internal.model`, 11-23 은 `qwen3:8b`)과 bge-m3, 시험 DB·Redis(`tests/conftest.py` 의 주소). 같은 폴더의 `myseed.py` 가 측정용 공고를 만든다.

## 걸리는 시간

10건에 약 80분(qwen3:8b, 11-23 실행). 사례 하나에 끈 쪽·켠 쪽이 각 80~360초(평균 125초·130초), 그 뒤 판정 호출이 개념 수 × 근거 섹션 수만큼 이어진다. 켠 쪽은 개념 나누기에 평균 37초가 더 든다.

## 쓸 때 조심할 것

- **사내 모델을 계속 부른다. 실제 면접이 진행 중일 때 돌리지 않는다.** 같은 Ollama 를 쓰는 면접의 꼬리 질문·답변 평가가 느려지고, 문항당 시간 상한(`agent.item_seconds`)에 걸릴 수 있다.
- **LangSmith 추적은 끈 채로 돈다.** 스크립트 첫머리에서 `LANGSMITH_TRACING`·`LANGCHAIN_TRACING_V2` 를 `false` 로 두고, 켜져 있으면 멈춘다. `.env` 는 이미 정한 환경변수를 덮지 않는다. 추적을 켜고 재려면 계정주가 정한다.
- 가짜 LLM(`LLM_FAKE=1`)으로는 돌지 않는다(멈춘다).
- 꼬리 경로는 tier 1·2 문서를 다루므로 개념 나누기·질문 생성·판정이 모두 사내 모델이다(R4). 기밀 글을 외부로 보내지 않는다.
- **시험 DB 에 쓴다.** 측정용 공고 `JP-T-GD` 와 지원 건·면접 세션·LLM 호출 기록을 만들고, 사례마다·끝에 공고째 지운다. 데모 DB 는 쓰지 않는다. 다른 시험(pytest)과 같은 시험 DB 를 쓰므로 pytest 와 동시에 돌리지 않는다.

## 한계

- **사례 10건뿐이다**(꼬리 1 7건, 꼬리 2 3건, 지원자 역할 모델 good 답변만). 차이 몇 건으로 평균이 크게 움직인다.
- **판정 모델이 qwen3:8b 하나다.** 사람 판정과 맞춰 보지 않았다. 판정 프롬프트는 이 스크립트의 `REL`·`QUAL` 이다.
- **paired_doc 경로가 없다.** 사례를 만들 때 본 질문·꼬리 1 turn 의 `doc_ids` 를 비워 둔다(측정 기록에 문서 ID 가 남아 있지 않다). 그래서 꼬리 1 의 "본 질문 사건의 상세판(paired_doc) 먼저"와 꼬리 2 의 "꼬리 1 1위 문서의 related(tier 1) 먼저"가 돌지 않고, 두 쪽 모두 일반 필터 검색만 비교한다. 실제 면접에서는 상세판이 앞에 끼어들므로 차이가 이보다 작을 수 있다.
- Fusion 이 "쓰인" 사례만 있다(10건 모두 개념 2개 이상). 개념이 하나뿐인 답변에서 라우터가 끄는 경우는 재지 않았다.
- 꼬리 질문 생성은 사내 모델이 매번 다르게 쓸 수 있다. 같은 사례를 다시 돌리면 질문·판정이 달라질 수 있다.

## 2026-11-23 결과

`data/fusion_compare/2026-11-23/` (raw 10건, summary.md·summary.json, run.log). 끔 → 켬:

| 지표 | 끔 | 켬 |
|---|---|---|
| 개념 직접(coverage2) | 0.59 | 0.72 |
| 답변 관련(answer_rel) | 0.90 | 1.25 |
| 이어짐(on_topic) | 1.2 | 1.6 |
| 근거 사용(uses_ev) | 1.2 | 1.6 |
| 검색부터 질문까지(초, 평균) | 125.4 | 130.5 |
| 검색만(초, 평균) | 8.4 | 43.1 |

`python tools/fusion_compare/summarize.py data/fusion_compare/2026-11-23` 로 같은 숫자가 다시 나온다(11-24 확인: summary.json·summary.md 가 바이트 단위로 같다).

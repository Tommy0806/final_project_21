# 0단계 — 읽기와 뼈대

빈 폴더에서 시작한다. 이 단계에서는 문서를 읽고, 폴더 뼈대와 실행 환경만 만든다. 기능은 만들지 않는다.

## 읽을 것

- `CLAUDE.md`, `docs/claude/decisions.md`
- `docs/trd/통합-TRD.md` 전체(길다. 0부와 00장은 꼼꼼히, 나머지는 장마다 무엇이 있는지 파악)
- `docs/trd/README.md`(가진 문서와 참고 파일 목록)
- `reference/README.md`와 `reference/` 아래 파일. `reference/prototype/`에 이전 실험 코드(에이전트화 전)가 있으면 폴더 구성, 적재 순서, 씨앗 자료의 위치를 훑어본다(읽기만. `reference/README.md`의 "이전 실험 코드" 절)
- `fixtures/README.md`

## 할 일

1. **문서와 참고 파일이 있는지 확인한다.** `docs/trd/README.md`의 목록과 대조해 "있음 / 없음"으로 적는다. 없는 것을 지어내지 않는다.
2. **참고 자료와 TRD의 차이를 적는다.** `reference/README.md`의 "TRD와 다른 곳" 표를 확인하고, 이전 실험 코드에서 더 찾은 차이가 있으면 덧붙인다. 차이는 모두 TRD 쪽으로 정리한다.
3. **폴더 뼈대를 만든다.** 제안(다르게 하려면 이유를 보고):

```
app/            서버 (FastAPI)
  api/          지원자·관리자 API
  graphs/       LangGraph: d/, application/, ranking/ (그래프 세 묶음)
  agents/       S1·S2 에이전트와 도구, 규칙판(대체 경로)
  rag/          검색(BM25 ∥ bge-m3 → RRF), 적재
  grading/      코딩 채점 서버
  jobs/         Celery 작업(날짜 신호, 안내, 삭제)
  prompts/      프롬프트(판 이름 포함)
  db/           접속, 쿼리
config/         settings.yaml (기준값·간격·test_mode)
migrations/     Alembic (sql/NNNN_*.sql + NNNN_down.sql)
load/           load_docs, load_context, load_resumes
web/            화면 (지원자·관리자)
tests/          단위·API·날짜·DB·화면·전 구간
```

4. **실행 환경을 만든다.** Python 3.12. `requirements-trd.lock-py312-*.txt`로 설치한다. **Docker와 PostgreSQL은 계정주가 따로 주는 지시서(`docs/claude/infra.md`)를 따른다. 그 지시서가 없으면 컨테이너·compose 파일을 만들지 않고, 띄우거나 내리지도 않으며, 계정주에게 묻는다.** PostgreSQL은 계정주가 띄워 둔 것을 쓴다. **포트 숫자를 compose·코드·설정·시험에 적지 않는다.** 접속은 `DATABASE_URL`·`REDIS_URL`로만 읽는다(N80). DB에 pgvector 확장이 없거나 만들 권한이 없으면 멈추고 계정주에게 알린다.
5. **`.env.example`을 만든다.** 변수 이름만 적고 값은 비운다: `DATABASE_URL`, `REDIS_URL`, `ANTHROPIC_API_KEY`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `OAUTH_REDIRECT_BASE_URL`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM`, `MAIL_REDIRECT_TO`, 음성·추적 키. `.gitignore`에 `.env`와 운영 코퍼스 폴더(`data/`)를 넣는다. 실제 `.env`는 계정주가 만든다. 읽지 않는다.
6. **`config/settings.yaml`을 만든다.** `docs/claude/decisions.md`의 설정값 절 그대로. 기준값을 코드에 적지 않는다(R8).
7. **시험 틀을 만든다.** `pytest`가 도는 빈 시험 하나, "지금 시각"을 바꿔 끼우는 시계(OP-05), 시험 이름에 요구사항 ID를 적는 규칙.
8. **씨앗 자료를 찾아 보고한다.** 기술 사전(`skills`·별칭), 루브릭, 알고리즘 유형 18개와 등급별 허용표, 코딩 점수표가 `reference/prototype/`의 어디에 어떤 형식으로 있는지 찾아 적는다. 찾으면 가져와도 되는지 묻고, 못 찾으면 "없음"으로 적는다. 지어내지 않는다. 사내 모델(이름·크기)과 OCR 엔진도 정해야 할 것으로 적는다. 문제 은행·답변 평가 배점·1차 프롬프트 v6는 그대로 가져오기로 정해졌다(`reference/README.md`).

## 지킬 규칙

- 이전 실험 코드를 복사해 시작하지 않는다. 구성만 참고한다.
- `reference/`, `corpus/`, `corpus_extra/`, `fixtures/`를 고치지 않는다.
- 회사명은 정돌테크다. 참고 자료나 본보기 화면 사진에 다른 회사명이 있어도 옮기지 않는다.

## 완료 기준

- 계정주가 띄워 둔 DB에 `DATABASE_URL`로, Redis에 `REDIS_URL`로 접속된다.
- 빈 시험이 통과한다.
- 뼈대 폴더와 `.env.example`, `config/settings.yaml`, `.gitignore`가 있다.
- 기능 코드는 0줄이다.

## 보고 형식

① 있는 문서·없는 문서 ② 참고 자료와 TRD의 차이 ③ 만든 뼈대 ④ 계정주가 정할 것(없는 자료 목록 포함). 추측은 "확인 못 함"으로 적는다.

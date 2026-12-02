# 정돌테크 채용 자동화 시스템 (시험 판)

공고를 열고(D), 지원자가 이력서 PDF로 지원하면 **1차 서류(S0) → 코딩(S1) → AI 화상 면접(S2) → 종합(S3)** 으로 이어지는 채용 흐름을 LangGraph로 자동화한 시스템입니다.
**결정은 사람이 합니다.** 사람이 판단하는 곳은 세 곳(공고 게시, 1차 합격 선택, 최종 선발)이고, AI 결론은 참고 값입니다.

> 이것은 **시험 판**입니다. 자동화가 끝까지 도는 것을 보이는 것이 목적이고, 판매용에서 바꿀 것은 설정값으로 남겨 두었습니다. 실제 지원자를 받기 전 확인 목록은 [배포 전 확인](#9-배포-전-확인)에 있습니다.

---

## 1. 흐름 한눈에

```
[D] 문서 편입 → 인력 요청 검토 → 공고 초안 → (사람) 공고 게시
        │
[지원] 이력서 PDF 올리기 → 확인·수정 → 제출
        │
[S0] 1차 서류: 이력서 칸마다 검색 → 평가 → (사람) 1차 합격 선택
        │
[S1] 코딩 테스트 3문항 (3번은 1·2번 결과로 AI가 출제·검증)
        │
[S2] AI 화상 면접 10문항 (본 질문 → 꼬리 질문, 기술 점수)
        │
[S3] 종합 보고서·순위 판 → (사람) 최종 선발
```

- 상태 변경과 안내 발송은 LangGraph **코드 노드 한 곳**에서만 합니다. LLM 출력으로 상태를 바꾸지 않습니다.
- 기한은 담당자가 넣는 **접수 마감 하나**로 정하고, 나머지 날짜는 설정의 간격(6·7·14·35·42일)으로 계산합니다. 날짜가 되면 예약 작업(Celery beat)이 "날짜가 됐다"는 신호만 보냅니다.
- 기밀 문서(tier 1·2) 원문은 **사내 모델(Ollama)만** 읽습니다. 외부 LLM(Anthropic)에는 이름·학교·연락처 등을 가린 글만 갑니다.

## 2. 폴더

| 위치 | 내용 |
|---|---|
| `app/` | 서버 코드. `graph/`(LangGraph 그래프: D·S0·S1·S2·S3), `d/`·`s0/`·`s1/`·`s2/`·`s3/`(단계별 로직), `llm/`(LLM 호출 한 곳 `router.py`), `prompts/`, `rag/`(검색), `api/`(HTTP), `web/`(화면), `jobs/`(예약 작업) |
| `config/settings.yaml` | 모든 기준값·상한·간격·모델 이름. **코드에는 숫자를 쓰지 않습니다** |
| `migrations/` | DB 스키마(올리기·되돌리기 SQL) |
| `tools/` | 마이그레이션, 데모 데이터, 화면 점검, 측정 요약 도구 |
| `tests/` | 시험(요구사항 ID를 시험 이름에 적음) |
| `data/` | 측정 결과·실행 기록(지워도 시스템에는 영향 없음) |
| `../corpus/`, `../fixtures/`, `../reference/` | 회사 문서 코퍼스, 가상 지원자, 이전 실험 자료. **읽기 전용** |

## 3. 준비물

| 항목 | 비고 |
|---|---|
| Python **3.12** | 가상환경은 저장소 루트의 `.venv` |
| PostgreSQL + **pgvector** | 접속은 `DATABASE_URL`로만 |
| Redis | 작업 큐·타이머·음성 캐시. 접속은 `REDIS_URL`로만 |
| Ollama + 사내 모델 | `ollama pull qwen3:8b`(사내 LLM, `llm.internal.model`), `ollama pull bge-m3`(임베딩) |
| Java(JDK) | 코딩 테스트의 Java 채점 |
| 처음 실행 때 자동으로 내려받는 모델 | 교차 인코더·NLI, faster-whisper(음성 인식), DeepFace 가중치 |

GPU가 있으면 Ollama가 자동으로 씁니다(`ollama ps`의 PROCESSOR 칸으로 확인). 음성 인식은 `stt.device`(지금 `cpu`)로 정합니다.

### 환경변수 (저장소 루트 `finalproject/.env` 하나만)

비밀 값과 접속 주소는 **`finalproject/.env` 한 파일에만** 둡니다. 다른 위치에 `.env`나 그 사본·예시 파일을 만들지 않습니다. `app/settings.py`가 시작할 때 이 파일을 읽고, 이미 설정된 환경변수가 우선합니다. **`.env`는 저장소에 올리지 않습니다.**

```
DATABASE_URL=postgresql://<사용자>:<비밀번호>@<호스트>:<포트>/interview
REDIS_URL=redis://<호스트>:<포트>/1
ANTHROPIC_API_KEY=...          # 외부 LLM (기본 모델 claude-sonnet-5-5)
ELEVENLABS_API_KEY=...         # 면접관 음성
LANGSMITH_API_KEY=...          # 추적 (7절 참고)
GOOGLE_CLIENT_ID=... GOOGLE_CLIENT_SECRET=... OAUTH_REDIRECT_BASE_URL=...   # 구글 로그인
SMTP_HOST=... SMTP_PORT=... SMTP_USER=... SMTP_PASSWORD=... MAIL_FROM=...
MAIL_REDIRECT_TO=...           # 시험 모드에서 모든 메일을 이 주소로 돌려 받음
ADMIN_SEED_PASSWORD=...        # 데모 관리자 비밀번호(없으면 admin-1234)
```

## 4. 설치와 첫 실행

아래 명령은 `interview/` 폴더에서 실행합니다(Windows Git Bash 기준).

```bash
# 1) 패키지 (저장소 루트의 가상환경)
python -m venv ../.venv
../.venv/Scripts/python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
../.venv/Scripts/python -m pip install -r ../requirements-trd.lock-py312-win.txt     # 리눅스: ...-linux.txt

# 2) DB 스키마 올리기
../.venv/Scripts/python tools/migrate.py            # 올리기(up)
../.venv/Scripts/python tools/migrate.py status     # 적용된 판 확인
../.venv/Scripts/python tools/load_seed.py seed/skills.json   # 표준 기술 사전 씨앗(finalproject/seed, 다시 돌려도 행이 늘지 않음)
../.venv/Scripts/python tools/relink_skills.py      # 이미 적재한 이력서의 기술내역을 다시 연결(--fixtures: 가상 지원자 38명 연결 비율만 잼)

# 3) 데모 데이터 (관리자 계정 kim.hr + 가상 지원자 + 열린 공고)
../.venv/Scripts/python tools/seed_demo.py           # 기본: N15 T01
../.venv/Scripts/python tools/seed_demo_postings.py  # 프론트엔드·AI 공고 추가(데모 DB에서만)

# 4) 서버
../.venv/Scripts/python -m uvicorn app.main:factory --factory --port 8000

# 5) 예약 작업(날짜 신호·기한 처리·보관 기간 삭제) — 다른 창에서
../.venv/Scripts/celery -A app.jobs.celery_app worker --pool=solo -B --loglevel=info
```

> ⚠ `tools/migrate.py down`을 **인자 없이 실행하면 모든 표를 지웁니다.** 데모·운영 DB에서는 쓰지 마세요. 되돌릴 때는 `down --to <판>`으로 범위를 정하고, 왕복 시험(`roundtrip`)은 전용 시험 DB에서만 합니다.

서버가 뜨면 `http://localhost:8000/healthz`가 `{"ok": true}`를 돌려줍니다. 백엔드 코드를 고친 뒤에는 서버를 다시 띄워야 합니다(자동 재시작 없음).

## 5. 사용 방법

### 지원자

| 화면 | 주소 | 하는 일 |
|---|---|---|
| 채용 홈 | `/` (`/jobs`) | 회사 소개, 열린 공고 카드 |
| 회원가입·로그인 | `/signup`, `/login` | 이메일 또는 구글 |
| 지원서 작성 | `/jobs/{공고코드}/apply` | 이력서 PDF 올리기 → 읽어 낸 내용 확인·수정 → 동의 → 제출 |
| 내 지원 현황 | `/me`, `/me/applications` | 단계별 상태, 알림, 지원 취소, 1차 결과 |
| 코딩 테스트 | `/interview/{지원번호}/coding` | 3문항(Python·Java) |
| 화상 면접 | `/interview/{지원번호}/ready` → `/live` → `/done` | 장치 확인·본인 확인 → 10문항(음성 질문, 상황 카드, 답변 확인) |

### 관리자 (계정이면 모든 기능을 쓸 수 있고, 누가 했는지 기록합니다)

| 화면 | 주소 | 하는 일 |
|---|---|---|
| 로그인 | `/admin/login` | 데모 계정 `kim.hr` |
| 문서 올리기 | `/admin/docs` | 회사 문서를 코퍼스 운영 폴더에 편입 |
| 인력 요청 검토 | `/admin/staffing` | AI가 정리한 인력 요청 확인 |
| 공고 | `/admin/job-postings` | 공고 초안 확인·수정 → **게시(사람)**. 게시 시점의 코퍼스 판에 고정 |
| 지원자 | `/admin/applicants` | 지원자별 서류 평가, 원본 PDF, 수정본 |
| 결과 | `/admin/results` | 1차 합격 선택(사람), 코딩 결과, 화상 결과, 종합 요약 |
| 최종 선발 | `/admin/final` | 순위 판·보고서를 보고 **최종 선발(사람)** |

### 날짜를 기다리지 않고 흐름을 끝까지 보려면

시험 판은 실제 날짜를 기다립니다. 전 구간을 빠르게 보려면 시간 이동을 쓰는 전 구간 시험(`tests/test_e2e.py`)을 돌립니다(8절).

## 6. 주요 설정 (`config/settings.yaml`)

| 키 | 지금 값 | 뜻 |
|---|---|---|
| `test_mode` | `true` | 시험 모드(메일 돌려 받기, 시험 지원자 목록) |
| `agent.lead_s2` | `true` | S2를 에이전트판(면접관 에이전트 ⇄ 도구)으로. `false`면 규칙판 |
| (환경변수) `AGENT_LEAD_S1` | 없음 = 켬 | S1 3번 출제를 에이전트판으로. `0`이면 규칙판 |
| `llm.internal.model` | `qwen3:8b` | 사내 모델(기밀 처리). 11-21 계정주 결정(이전 qwen3.5:4b) |
| `s2.q_max_chars` / `s2.card_max_chars` | 110 / 200 | 질문·상황 카드 글자 수 |
| `answer.confirm_seconds`, `answer.max_chars` | 30 / 3000 | 답변 확인 시간·최대 글자 |
| `tracing.langsmith_full` | `true` | 추적 범위(7절). **실제 지원자 전에 `false`** |
| `stt.device` | `cpu` | 음성 인식 장치 |

기준 점수(합격선 등)는 `hiring_policy`·`gate_coding_by_grade` 표와 이 파일에만 있습니다.

## 7. LangSmith 추적과 LangGraph Studio

### LangSmith 추적(10단계, 11-20)
- **켜고 끄는 것은 계정주가 직접 합니다**(`finalproject/.env`의 `LANGSMITH_TRACING`). LangSmith가 필요한 측정·작업은 시작 전에 계정주에게 언제·무엇에 쓰는지 알리고 승인받습니다.
- 모든 LLM 호출이 지나는 `app/llm/router.py`에서 `app/llm/trace.py`로 추적합니다(일반 호출·에이전트 호출 모두). 그래프 실행에는 `phase:D|S0|S1|S2|S3`, `application_id:…`, `run_id:…` 태그가 붙고, LLM 호출에는 `purpose:…`, `route:internal|external` 태그가 붙습니다. 태그에는 번호만 넣습니다(개인정보 없음).
- `tracing.langsmith_full: true`(시험 판): 기밀(tier 1·2) 호출의 본문까지 남습니다. `false`: tier 1·2 호출의 입력·출력은 `[추적 제외 …]`로 바뀝니다. **실제 회사 문서·실제 지원자를 받기 전에 false로 바꿉니다.**
- 서버가 뜰 때 추적이 켜져 있으면 경고 한 줄을 남깁니다.
- 시험(`pytest`)은 `.env`가 켜져 있어도 추적하지 않습니다. 추적하며 돌릴 때만 `TRACE_TESTS=1`을 붙입니다(예: `REAL_LLM=1 TRACE_TESTS=1 pytest tests/test_e2e_paper.py`).
- 아직 안 한 것: 보관 기한 파기 때 LangSmith의 추적 기록도 지우는 것(LG-44·OP-22).

### LangGraph Studio
- 준비된 것: `langgraph-cli[inmem]`(설치함, 요구 패키지 목록에는 아직 없음), `langgraph.json`(환경변수는 `../.env` = `finalproject/.env`만), 입구 모듈 `app/studio.py`(그래프 6개를 체크포인터 없이 컴파일).
- 띄우기(PowerShell, `interview` 폴더):
  ```powershell
  $env:PYTHONUTF8 = "1"                       # .env 를 UTF-8 로 읽게(없으면 cp949 오류)
  $env:DATABASE_URL = "postgresql://postgres:1234@localhost:5434/interview"   # .env 에 없으면
  $env:REDIS_URL = "redis://localhost:6380/1"
  ..\.venv\Scripts\langgraph.exe dev --port 2025
  ```
  브라우저: `https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2025`
- 그래프마다 Input·Resume에 무엇을 넣는지, D부터 S3까지 이어 돌리는 순서는 **[STUDIO-MANUAL.md](STUDIO-MANUAL.md)**에 있습니다(준비 도구 `tools/studio_prep.py`).

## 8. 시험

`DATABASE_URL`은 반드시 **전용 시험 DB**(예: `interview_test`, Redis는 다른 번호)를 가리키게 합니다. 시험은 시험 DB의 데이터를 지우고 다시 만듭니다.

```bash
export DATABASE_URL=postgresql://.../interview_test REDIS_URL=redis://.../2

../.venv/Scripts/python -m pytest -q                         # 전체(가짜 LLM, 실제 모델 호출 없음)
../.venv/Scripts/python -m pytest -q tests/test_e2e.py       # 전 구간: 공고 → 지원 → S0~S3 → 최종(시간 이동)
REAL_LLM=1 ../.venv/Scripts/python -m pytest -q tests/test_e2e_real.py   # 실제 Anthropic·사내 모델로 전 구간(약 30분+)
../.venv/Scripts/python tools/migrate.py roundtrip           # 마이그레이션 왕복(시험 DB에서만)
../.venv/Scripts/python tools/page_smoke.py                  # 화면 21개를 열어 자바스크립트 오류 확인(서버 실행 중)
```

13단계 재측정(실제 LLM, 긴 시간):
```bash
REMEASURE=1 REAL_LLM=1 REMEASURE_RUNS=10 ../.venv/Scripts/python -m pytest -q tests/test_remeasure_s2.py
REMEASURE=1 REAL_LLM=1 REMEASURE_S1_RUNS=30 ../.venv/Scripts/python -m pytest -q tests/test_remeasure_s1.py
../.venv/Scripts/python tools/remeasure_summary.py           # data/remeasure/summary.md
```
`REMEASURE_PEOPLE`(지원자·직무), `REMEASURE_VERSIONS`(agent·rule), `REMEASURE_INTERNAL_MODEL`(사내 모델 비교), `REMEASURE_OUT`(결과 폴더)로 조건을 바꿀 수 있습니다. 꼬리 질문 글은 `tools/tail_view.py <결과 폴더>`로 직전 질문·답변과 나란히 봅니다.

## 9. 배포 전 확인

실제 회사 문서와 실제 지원자를 받기 전에 아래를 모두 바꿉니다.

| 항목 | 지금(시험 판) | 바꿀 것 |
|---|---|---|
| LangSmith 전체 추적 | `tracing.langsmith_full: true` | `false`(기밀·감정 호출 추적 0건) |
| 시험 모드 | `test_mode: true` | `false`(메일 돌려 받기 끔, 시험 지원자 목록 닫힘) |
| 코딩 채점 | 서버에서 직접 실행 | **격리 컨테이너**로(판매용) |
| 외부 음성 | ElevenLabs 무료 요금제 | 상용 요금제(설정값) |
| 데모 관리자 | `kim.hr` / 기본 비밀번호 | 지우거나 비밀번호 교체 |
| 비밀 값 | `.env` | 배포 환경의 비밀 저장소 |

배포 방식(컨테이너·DB 구성)은 계정주가 주는 인프라 지시서(`docs/claude/infra.md`)를 따릅니다.

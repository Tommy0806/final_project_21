<div align="center">

# Head-on

### Humans decide. Code changes state. LLMs write.
### 판단은 사람이, 상태 변경은 코드가, 글은 LLM이.

**An AI-assisted hiring system: AI prepares everything from job posting to resume screening, coding test, video interview and final report, and the hiring manager makes every final call.**
<br>
공고 게시부터 서류 · 코딩 · 화상 면접 · 종합 보고서까지 AI가 준비하고, 합격 결정은 채용담당자가 내리는 AI 채용 보조 시스템

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-1.2-1C3C3C)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL_17-pgvector-4169E1?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-DC382D?logo=redis&logoColor=white)
![Claude](https://img.shields.io/badge/Claude-external-D97757)
![Ollama](https://img.shields.io/badge/Ollama-qwen3:8b-000000)
![Docker](https://img.shields.io/badge/Docker_Compose-2496ED?logo=docker&logoColor=white)

`4 people · 38 days · 1 local PC (GTX 1660 SUPER 6GB)` &nbsp;|&nbsp; 2026.10.21 – 2026.11.27

</div>

---

## 어떤 프로젝트인가요 (Overview)

채용 평가는 지원자마다 기준이 흔들리기 쉽고, 이력서와 면접 기록을 사람이 일일이 검토하느라 시간이 많이 듭니다. 게다가 사내 기밀 문서를 외부 AI에 그대로 보내기도 어렵습니다.

Head-on은 이 세 가지를 한 번에 다루는 시스템입니다. 가상 회사 **정돌테크** 의 채용 흐름을 [LangGraph](https://github.com/langchain-ai/langgraph)로 끝까지 자동화하되, **사람이 판단하는 곳(human-in-the-loop)은 세 곳으로 남겼습니다.** 공고 게시(posting), 1차 합격 선택(shortlist), 최종 선발(final selection)입니다. AI의 결론은 어디까지나 참고 값입니다.

> 이 저장소는 **시험 판(test edition)** 입니다. 자동화가 끝까지 도는 것을 보이는 것이 목적이고, 판매용에서 바꿀 것은 설정값으로 남겨 두었습니다. 회사 이름과 지원자 데이터는 모두 가상입니다.

## 한눈에 보기 (At a Glance)

| | |
|---|---|
| **LangGraph graphs** | 9 (document ingestion · resume screening · coding · video interview · final report · ranking · closing · notice · withdrawal) |
| **ReAct agents** | 3 (document supervisor · coding-problem author · video interviewer) |
| **Screens** | 24 designed, applicant and admin screens implemented |
| **Requirements** | 801, each with an ID, acceptance criteria and a verification method |
| **Tests** | 498 test functions (66 files), requirement IDs recorded in test names |
| **DB migrations** | 14 versions, one up/down SQL pair each |
| **Document corpus** | 396 documents · 2,184 sections · 68 skill cards (baseline 1110c) |

## 채용 흐름 (Hiring Flow)

```mermaid
flowchart LR
    D["D<br/>Document ingestion<br/>Posting draft"] --> P(["Human<br/>Publish posting"])
    P --> A["Apply<br/>Resume PDF"]
    A --> S0["S0<br/>Resume screening"]
    S0 --> H1(["Human<br/>Shortlist"])
    H1 --> S1["S1<br/>Coding test, 3 problems"]
    S1 --> S2["S2<br/>AI video interview, 10 questions"]
    S2 --> S3["S3<br/>Final report & ranking"]
    S3 --> H2(["Human<br/>Final selection"])
```

| Stage | 하는 일 |
|---|---|
| **D** · Document ingestion | 회사 문서를 코퍼스(corpus)에 편입하고, 인력 요청(staffing request)을 정리해 공고 초안을 만듭니다. 게시는 사람이 합니다 |
| **S0** · Resume screening | 이력서의 칸마다 근거를 검색(retrieval)해 요건별로 평가합니다 |
| **S1** · Coding test | 코딩 3문항. 3번은 1 · 2번 결과를 바탕으로 AI가 출제하고 검증합니다 |
| **S2** · AI video interview | 면접관 에이전트가 음성으로 질문하고, 본 질문 뒤에 follow-up 질문을 이어 갑니다 |
| **S3** · Final report & ranking | 근거를 단 종합 보고서와 순위 판(ranking snapshot)을 만듭니다. 최종 선발은 사람이 합니다 |

## 설계 원칙 (Design Principles)

문서 전체에 불변 규칙(invariants) 11개(R1 – R11)를 두고, 어느 단계에서도 바꾸지 않았습니다. 그중 핵심입니다.

| Principle | 내용 |
|---|---|
| **Humans decide** | 합격 · 불합격을 AI가 확정하지 않습니다. 기한에 따른 자동 불합격은 AI 판단이 아니라 미리 정한 규칙입니다 |
| **Single writer for state** | 상태 변경과 안내 발송은 LangGraph 코드 노드에서만 합니다. LLM 출력으로 상태를 바꾸지 않습니다 |
| **No composite score** | 코딩 점수와 화상 면접 점수를 합치거나 가중하지 않습니다 |
| **Confidential stays on-prem** | 기밀 등급(tier 1 · 2) 원문은 로컬 모델(Ollama)만 읽습니다 |
| **Mask before external calls** | 외부 LLM에는 이름 · 학교 · 연락처 · 주소 등을 가린(masked) 글만 보냅니다 |
| **Guardrails live in code** | 호출 상한(call limit)은 프롬프트가 아니라 도구와 카운터가 막습니다. 에이전트가 고르고 도구가 거절합니다 |
| **Config over constants** | 기준값 · 상한 · 간격 · 모델 이름은 `config/settings.yaml`에만 있고 코드에는 쓰지 않습니다 |
| **Append-only records** | 결정 · 보고서 · 순위 판은 덮어쓰지 않고 새 행을 더합니다. DB 트리거(trigger)가 변경을 거부합니다 |

## AI 구성 (AI Architecture)

```mermaid
flowchart LR
    G["LangGraph graphs & agents"] --> R{"LLM router<br/>(single entry point)"}
    R -->|"Confidential, tier 1-2"| L["Local · Ollama<br/>qwen3:8b"]
    R -->|"Masked text only"| C["External · Claude"]
    G --> V["Hybrid search · RAG<br/>BM25 + bge-m3 → RRF"]
```

- **LLM router (single entry point):** 모든 LLM 호출이 `app/llm/router.py`를 지나며 기록이 남습니다. 외부로 나가기 직전에 등급 · 금지어 · 개인정보를 검사하고, 걸리면 그 호출만 규칙 방식(rule-based fallback)으로 이어 갑니다.
- **Hybrid search:** BM25와 bge-m3 벡터 검색을 RRF(Reciprocal Rank Fusion)로 결합합니다. 근거는 `(corpus_version, chunk_id)`로 추적(citation tracking)하고, 공고는 게시 시점의 코퍼스 판에 고정됩니다.
- **Output validation:** pydantic 스키마와 NLI(natural language inference)로 LLM 출력과 근거를 확인합니다.
- **Voice (STT / TTS):** Faster-Whisper(STT)와 ElevenLabs(TTS)를 WebRTC · SSE 화면과 연결했습니다.
- **Interrupt & resume:** `interrupt`와 PostgresSaver 체크포인트(checkpoint)로 사람이 결정하는 지점에서 멈췄다가 이어 갑니다.

## 기술 스택 (Tech Stack)

| Area | Stack |
|---|---|
| Backend | Python 3.12 · FastAPI · pydantic v2 · psycopg 3 · Celery (beat) |
| AI / LLM | LangGraph 1.2 · Anthropic Claude (external) · Ollama qwen3:8b (local) · bge-m3 · bge-reranker-v2-m3 · mDeBERTa NLI · DeepFace |
| Voice | Faster-Whisper · ElevenLabs |
| Data | PostgreSQL 17 · pgvector · Redis |
| Frontend | Static HTML · JavaScript · SSE · WebRTC |
| Dev env & QA | Docker Compose · LangSmith · pytest |

## 저장소 구조 (Repository Structure)

```text
.
├─ interview/              system code
│  ├─ app/                 graph/ d/ s0/ s1/ s2/ s3/ llm/ rag/ api/ web/ jobs/ ...
│  ├─ config/              settings.yaml (all thresholds, limits, model names)
│  ├─ migrations/sql/      DB schema (one up/down pair per version)
│  ├─ tests/               tests (requirement IDs in test names)
│  └─ tools/               migration, demo data, evaluation, screen smoke test
├─ docs/
│  ├─ trd/                 integrated TRD · DB TRD · screen spec · system map
│  └─ claude/              decision table (N1 – N91) · step-by-step guides
├─ corpus/                 company document corpus, 19 files (read-only)
├─ fixtures/               synthetic applicants (19 JSON · 19 PDF · expected JSON)
├─ reference/              earlier experiments (read-only reference)
└─ images/ · seed/ · requirements-trd*.txt
```

## 실행해 보기 (Getting Started)

자세한 설치와 설정은 **[interview/README.md](interview/README.md)** 에 있습니다. 요약하면 다음과 같습니다.

**Prerequisites:** Python 3.12 · PostgreSQL + pgvector · Redis · Ollama (`qwen3:8b`, `bge-m3`) · Java (for coding-test grading)

```bash
cd interview

# 1) Install packages
python -m venv ../.venv
../.venv/Scripts/python -m pip install -r ../requirements-trd.lock-py312-win.txt   # Linux: ...-linux.txt

# 2) DB schema and demo data
../.venv/Scripts/python tools/migrate.py
../.venv/Scripts/python tools/seed_demo.py

# 3) Run the server
../.venv/Scripts/python -m uvicorn app.main:factory --factory --port 8000
```

비밀 값(`DATABASE_URL`, `REDIS_URL`, `ANTHROPIC_API_KEY` 등)은 저장소 루트의 `.env`에서만 읽으며, **저장소에는 올리지 않습니다.** 서버가 뜨면 `http://localhost:8000/healthz`로 확인합니다.

### 시험 (Testing)

시험은 시험 전용 DB에서만 돌립니다. 기본 시험은 LLM을 Mock으로 바꿔 실제 모델을 호출하지 않습니다.

```bash
../.venv/Scripts/python -m pytest -q                       # everything
../.venv/Scripts/python -m pytest -q tests/test_e2e.py     # full flow: posting -> apply -> S0..S3 -> final selection
../.venv/Scripts/python tools/migrate.py roundtrip         # migration up/down round trip (test DB only)
```

## 문서 (Docs)

| Document | 내용 |
|---|---|
| [Integrated TRD](docs/trd/통합-TRD.md) | 기능 · 비기능 요구사항 한 권. 요구사항 801개마다 ID · 수용 기준 · 검증 방법 |
| [DB TRD](docs/trd/DB-TRD.md) · [DB ERD TRD](docs/trd/DB-ERD-TRD.md) | 표와 칸 설계, 보관 규칙, 거부 코드 |
| [Screen spec](docs/trd/화면-동작-정의서.md) | 화면 24개의 요소 · 동작 · 오류 문구 |
| [System map](docs/trd/system-map.html) | 표와 FK 연결, LangGraph 흐름, 날짜 신호 (브라우저로 열기) |
| [Decision table](docs/claude/decisions.md) | 결정 N1 – N91의 현재 값 |
| [Document index](문서-목록-README.md) | 모든 설계 문서와 읽는 순서 |

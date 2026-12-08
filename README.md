<div align="center">

# Head-on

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

`4명 · 38일 · 로컬 PC 1대(GTX 1660 SUPER 6GB)` &nbsp;|&nbsp; 2026.10.21 – 2026.11.27

</div>

---

## 어떤 프로젝트인가요 (Overview)

채용 평가는 지원자마다 기준이 흔들리기 쉽고, 이력서와 면접 기록을 사람이 일일이 검토하느라 시간이 많이 듭니다. 게다가 사내 기밀 문서를 외부 AI에 그대로 보내기도 어렵습니다.

Head-on은 이 세 가지를 한 번에 다루는 시스템입니다. 가상 회사 **정돌테크** 의 채용 흐름을 [LangGraph](https://github.com/langchain-ai/langgraph)로 끝까지 자동화하되, **사람이 판단하는 곳(human-in-the-loop)은 세 곳으로 남겼습니다.** 공고 게시, 1차 합격 선택, 최종 선발입니다. AI의 결론은 어디까지나 참고 값입니다.

> 이 저장소는 **시험 판**입니다. 자동화가 끝까지 도는 것을 보이는 것이 목적이고, 판매용에서 바꿀 것은 설정값으로 남겨 두었습니다. 회사 이름과 지원자 데이터는 모두 가상입니다.

## 한눈에 보기 (At a Glance)

| | |
|---|---|
| **LangGraph 그래프** | 9개 (문서 편입 · 1차 서류 · 코딩 · 화상 면접 · 종합 · 순위 · 마감 · 안내 · 철회) |
| **ReAct 에이전트** | 3종 (문서 감독 · 코딩 출제 · 화상 면접관) |
| **화면** | 24개 설계, 지원자 · 관리자 화면 구현 |
| **요구사항** | 801개, 항목마다 ID · 수용 기준 · 검증 방법 |
| **시험** | 테스트 함수 498개 (파일 66개), 요구사항 ID를 시험 이름에 기록 |
| **DB 마이그레이션** | 14판, 올리기 · 되돌리기 SQL 한 쌍씩 |
| **회사 문서 코퍼스** | 396문서 · 2,184섹션, 기술 카드 68장 (기준 판 1110c) |

## 채용 흐름 (Hiring Flow)

```mermaid
flowchart TB
    subgraph R1[" "]
        direction LR
        D["D<br/>문서 편입<br/>공고 초안"] --> P(["사람<br/>공고 게시"]) --> A["지원<br/>이력서 PDF"] --> S0["S0<br/>1차 서류"] --> H1(["사람<br/>1차 합격 선택"])
    end
    subgraph R2[" "]
        direction LR
        S1["S1<br/>코딩 테스트<br/>3문항"] --> S2["S2<br/>AI 화상 면접<br/>10문항"] --> S3["S3<br/>종합 보고서<br/>순위"] --> H2(["사람<br/>최종 선발"])
        H2 ~~~ X[" "]
    end
    R1 -->|"1차 합격 선택 이후"| R2
    classDef box fill:#161b22,stroke:#8b949e,color:#f0f6fc
    classDef human fill:#0f2d26,stroke:#3fb68b,color:#f0f6fc
    class D,A,S0,S1,S2,S3 box
    class P,H1,H2 human
    style R1 fill:none,stroke:none
    style R2 fill:none,stroke:none
    style X fill:none,stroke:none
```

| 단계 | 하는 일 |
|---|---|
| **D** · 문서 편입 | 회사 문서를 코퍼스에 편입하고, 인력 요청을 정리해 공고 초안을 만듭니다. 게시는 사람이 합니다 |
| **S0** · 1차 서류 | 이력서의 칸마다 근거를 검색해 요건별로 평가합니다 |
| **S1** · 코딩 테스트 | 코딩 3문항. 3번은 1 · 2번 결과를 바탕으로 AI가 출제하고 검증합니다 |
| **S2** · AI 화상 면접 | 면접관 에이전트가 음성으로 질문하고, 본 질문 뒤에 꼬리 질문을 이어 갑니다 |
| **S3** · 종합 보고서 · 순위 | 근거를 단 종합 보고서와 순위 판을 만듭니다. 최종 선발은 사람이 합니다 |

## 설계 원칙 (Design Principles)

문서 전체에 불변 규칙 11개(R1 – R11)를 두고, 어느 단계에서도 바꾸지 않았습니다. 그중 핵심입니다.

| 원칙 | 내용 |
|---|---|
| **결정은 사람** | 합격 · 불합격을 AI가 확정하지 않습니다. 기한에 따른 자동 불합격은 AI 판단이 아니라 미리 정한 규칙입니다 |
| **상태 변경은 코드 한 곳** | 상태 변경과 안내 발송은 LangGraph 코드 노드에서만 합니다. LLM 출력으로 상태를 바꾸지 않습니다 |
| **종합 점수 없음** | 코딩 점수와 화상 면접 점수를 합치거나 가중하지 않습니다 |
| **기밀은 사내 모델만** | 기밀 등급(tier 1 · 2) 원문은 로컬 모델(Ollama)만 읽습니다 |
| **외부에는 마스킹한 글만** | 외부 LLM에는 이름 · 학교 · 연락처 · 주소 등을 마스킹(masking)한 글만 보냅니다 |
| **상한과 기준값은 코드가 막음** | 호출 상한은 프롬프트가 아니라 도구와 카운터가 막습니다. 에이전트가 고르고 도구가 거절합니다 |
| **숫자는 설정 한 곳에** | 기준값 · 상한 · 간격 · 모델 이름은 `config/settings.yaml`에만 있고 코드에는 쓰지 않습니다 |
| **쌓기만 한다** | 결정 · 보고서 · 순위 판은 덮어쓰지 않고 새 행을 더합니다. DB 트리거가 변경을 거부합니다 |

## 시스템 구성 (System Architecture)

![Head-on 시스템 구성도: 사용자, app, ai, infra](docs/images/system-architecture-v2.png)

사용자, 앱(app), AI(ai), 저장소(infra)로 나눠 **로컬 PC 한 대** 위에서 구성했습니다. DB와 Redis만 Docker Compose 컨테이너로 띄우고, 서버와 모델은 로컬 PC에서 직접 실행합니다.

## AI 구성 (AI Architecture)

```mermaid
flowchart LR
    G["LangGraph 그래프 · 에이전트"] --> R{"LLM 라우터<br/>(호출은 이곳 한 곳)"}
    R -->|"기밀 tier 1 · 2"| L["로컬 · Ollama<br/>qwen3:8b"]
    R -->|"마스킹한 글만"| C["외부 · Claude"]
    G --> V["검색 · RAG<br/>BM25 + bge-m3 → RRF"]
```

- **LLM 라우터(router) 한 곳:** 모든 LLM 호출이 `app/llm/router.py`를 지나며 기록이 남습니다. 외부로 나가기 직전에 등급 · 금지어 · 개인정보를 검사하고, 걸리면 그 호출만 규칙 방식으로 이어 갑니다.
- **하이브리드 검색(hybrid search):** BM25와 bge-m3 벡터 검색을 RRF(Reciprocal Rank Fusion)로 결합합니다. 근거는 `(corpus_version, chunk_id)`로 추적하고, 공고는 게시 시점의 코퍼스 판에 고정됩니다.
- **출력 검증:** pydantic 스키마와 NLI(natural language inference)로 LLM 출력과 근거를 확인합니다.
- **음성(STT · TTS):** Faster-Whisper와 ElevenLabs를 WebRTC · SSE 화면과 연결했습니다.
- **중단 · 재개(interrupt):** `interrupt`와 PostgresSaver 체크포인트로 사람이 결정하는 지점에서 멈췄다가 이어 갑니다.

## 기술 스택 (Tech Stack)

| 영역 | 사용 기술 |
|---|---|
| 백엔드 | Python 3.12 · FastAPI · pydantic v2 · psycopg 3 · Celery(beat) |
| AI / LLM | LangGraph 1.2 · Anthropic Claude(외부) · Ollama qwen3:8b(로컬) · bge-m3 · bge-reranker-v2-m3 · mDeBERTa NLI · DeepFace |
| 음성 | Faster-Whisper · ElevenLabs |
| 데이터 | PostgreSQL 17 · pgvector · Redis |
| 화면 | 정적 HTML · JavaScript · SSE · WebRTC |
| 개발환경 · 검증 | Docker Compose · LangSmith · pytest |

## 저장소 구조 (Repository Structure)

```text
.
├─ interview/              시스템 코드
│  ├─ app/                 graph/ d/ s0/ s1/ s2/ s3/ llm/ rag/ api/ web/ jobs/ ...
│  ├─ config/              settings.yaml (모든 기준값)
│  ├─ migrations/sql/      DB 스키마 (올리기 · 되돌리기 한 쌍)
│  ├─ tests/               시험 (요구사항 ID를 시험 이름에 기록)
│  └─ tools/               마이그레이션 · 데모 데이터 · 측정 · 화면 점검
├─ docs/
│  ├─ trd/                 통합 TRD · DB TRD · 화면 동작 정의서 · 구조도
│  └─ claude/              결정 표(N1 – N91) · 단계별 작업 지침
├─ corpus/                 회사 문서 코퍼스 19개 (읽기 전용)
├─ fixtures/               가상 지원자 (JSON 19명 · PDF 19명 · 정답 JSON)
├─ reference/              이전 실험 자료 (읽기 전용 참고)
└─ images/ · seed/ · requirements-trd*.txt
```

## 실행해 보기 (Getting Started)

자세한 설치와 설정은 **[interview/README.md](interview/README.md)** 에 있습니다. 요약하면 다음과 같습니다.

**준비물:** Python 3.12 · PostgreSQL + pgvector · Redis · Ollama(`qwen3:8b`, `bge-m3`) · Java(코딩 채점용)

```bash
cd interview

# 1) 패키지
python -m venv ../.venv
../.venv/Scripts/python -m pip install -r ../requirements-trd.lock-py312-win.txt   # 리눅스: ...-linux.txt

# 2) DB 스키마와 데모 데이터
../.venv/Scripts/python tools/migrate.py
../.venv/Scripts/python tools/seed_demo.py

# 3) 서버
../.venv/Scripts/python -m uvicorn app.main:factory --factory --port 8000
```

비밀 값(`DATABASE_URL`, `REDIS_URL`, `ANTHROPIC_API_KEY` 등)은 저장소 루트의 `.env`에서만 읽으며, **저장소에는 올리지 않습니다.** 서버가 뜨면 `http://localhost:8000/healthz`로 확인합니다.

### 시험 (Testing)

시험은 시험 전용 DB에서만 돌립니다. 기본 시험은 LLM을 Mock으로 바꿔 실제 모델을 호출하지 않습니다.

```bash
../.venv/Scripts/python -m pytest -q                       # 전체
../.venv/Scripts/python -m pytest -q tests/test_e2e.py     # 공고 → 지원 → S0 ~ S3 → 최종 선발 전 구간
../.venv/Scripts/python tools/migrate.py roundtrip         # 마이그레이션 왕복 (시험 DB에서만)
```

## 문서 (Docs)

| 문서 | 내용 |
|---|---|
| [통합 TRD](docs/trd/통합-TRD.md) | 기능 · 비기능 요구사항 한 권. 요구사항 801개마다 ID · 수용 기준 · 검증 방법 |
| [DB TRD](docs/trd/DB-TRD.md) · [DB ERD TRD](docs/trd/DB-ERD-TRD.md) | 표와 칸 설계, 보관 규칙, 거부 코드 |
| [화면 동작 정의서](docs/trd/화면-동작-정의서.md) | 화면 24개의 요소 · 동작 · 오류 문구 |
| [구조도](docs/trd/system-map.html) | 표와 FK 연결, LangGraph 흐름, 날짜 신호 (브라우저로 열기) |
| [결정 표](docs/claude/decisions.md) | 결정 N1 – N91의 현재 값 |
| [문서 목록](문서-목록-README.md) | 모든 설계 문서와 읽는 순서 |

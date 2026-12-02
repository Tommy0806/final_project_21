# 정돌테크 AI 채용 면접 시스템 — 실행·시험·PC 이전 설명서

기준일 2026-11-24, 10·11절 2026-11-26 갱신. 지금 PC(`C:\big21\finalproject`)의 상태를 그대로 적었습니다. 새 PC에서도 **같은 경로 `C:\big21\finalproject`** 에 두는 것을 권합니다(문서·도구·Claude Code 기억 폴더가 이 경로를 씁니다).

차례
1. 무엇이 어디에 있나
2. 서버 띄우기와 쓰기
3. 터미널에서 시험하기
4. git에 올릴 것과 올리면 안 되는 것(.gitignore)
5. 이 PC에서 반드시 챙겨 갈 것
6. 도커 DB 옮기기
7. 새 PC 설치 순서
8. 옮긴 뒤 확인
9. 자주 막히는 곳
10. 11-24~26에 더한 도구와 설정(녹화 도구·새 설정·검색 평가·RAG-Fusion 비교)
11. 백업 파일 목록

---

## 1. 무엇이 어디에 있나

| 위치 | 내용 |
|---|---|
| `finalproject/.env` | **비밀 값 전부**(API 키, DB·Redis 주소). 이 파일 하나만 쓴다. git에 올리지 않는다 |
| `finalproject/.venv` | 파이썬 3.12 가상환경(새 PC에서 다시 만든다) |
| `finalproject/interview/` | 시스템 코드. `app/`(서버), `config/settings.yaml`(모든 기준값), `migrations/`(DB 스키마 0001~0014), `tests/`, `tools/` |
| `finalproject/interview/data/` | 실행 중 생기는 파일. **`uploads/`(지원서 PDF·편입 문서 1,263개), `photos/`, `corpus/`(운영 코퍼스), `audio/`** 는 DB와 짝이라 DB와 함께 옮겨야 한다. 측정 기록(`measure_records.md`, `test_records.md`, `remeasure*/`, `paper_e2e_*.json`)도 여기 있다 |
| `finalproject/interview/문서/` | 이번에 만든 문서 PDF 8개(TRD 5개·대조표·구조 문서·코드 지도)와 원본 `src/` |
| `finalproject/docs/` | 확정 TRD(`docs/trd/`), 계정주 결정(`docs/claude/decisions.md`), 단계 파일 |
| `finalproject/corpus/`, `corpus_extra/`, `fixtures/`, `reference/`, `seed/` | 읽기 전용 자료(회사 문서 씨앗, 가상 지원자, 이전 실험, 기술 사전 씨앗) |
| 도커 컨테이너 `interview-s2-db` | PostgreSQL 17 + pgvector 0.8.7, 포트 **5434**, 볼륨 `interview_s2_pgdata`. DB: `interview`(데모, 약 1.8GB), `interview_test`(시험, 약 180MB) |
| 도커 컨테이너 `interview-s2-redis` | Redis 7, 포트 **6380**, 볼륨 `interview_s2_redisdata`. 데모 1번, 시험 2번 |
| Ollama | `qwen3:8b`(사내 LLM), `bge-m3`(임베딩) |

같은 PC에 있는 다른 컨테이너(`interview` 5432, `interview-redis` 6379, `my-dse-graph`, `my-datastax-studio`)는 **이 시스템이 쓰지 않습니다.**

---

## 2. 서버 띄우기와 쓰기

### 2.1 `.env`에 꼭 있어야 하는 줄
> 11-24 확인: 지금 `.env`에는 **`DATABASE_URL` 줄이 없습니다.** 그래서 서버는 띄울 때마다 `DATABASE_URL`을 따로 넣어 주었습니다. `tools/migrate.py` 같은 도구도 이 줄이 없으면 `KeyError: 'DATABASE_URL'`로 멈춥니다. 아래 첫 줄을 `.env`에 넣어 두세요.

```
DATABASE_URL=postgresql://postgres:1234@localhost:5434/interview
REDIS_URL=redis://localhost:6380/1
ANTHROPIC_API_KEY=...
ELEVENLABS_API_KEY=...
LANGSMITH_API_KEY=...            # 추적을 쓸 때만
LANGSMITH_TRACING=true|false     # 실제 지원자를 받기 전에 false
```
그 밖의 키(구글 로그인, SMTP, `ADMIN_SEED_PASSWORD`)는 `interview/README.md` 3절. 새 PC에서도 `.env`는 **`finalproject/.env` 한 곳에만** 둡니다.

### 2.2 띄우기 (PowerShell)
```powershell
cd C:\big21\finalproject\interview
$env:PYTHONUTF8 = "1"
..\.venv\Scripts\python -m uvicorn app.main:factory --factory --port 8000 --host 127.0.0.1
```
- 확인: 브라우저나 `curl http://127.0.0.1:8000/healthz` → `{"ok": true}`
- 서버 창에 "LangSmith 추적이 켜져 있습니다" 경고가 보이면 추적이 켜진 것입니다.
- 코드를 고쳤으면 서버를 껐다 다시 띄웁니다(자동 재시작 없음). 화면(HTML)만 고쳤으면 브라우저 Ctrl+F5.

Git Bash에서는:
```bash
cd /c/big21/finalproject/interview
PYTHONUTF8=1 ../.venv/Scripts/python -m uvicorn app.main:factory --factory --port 8000 --host 127.0.0.1
```

### 2.3 예약 작업(날짜 신호) — 필요할 때만, 다른 창에서
```powershell
cd C:\big21\finalproject\interview
..\.venv\Scripts\celery -A app.jobs.celery_app worker --pool=solo -B --loglevel=info
```
날짜가 되면 1차 시작·마감·발표가 저절로 넘어갑니다. 시험 판에서는 이것 대신 공고 상세의 **"다음 날짜로 넘기기"** 버튼으로 한 단계씩 넘겨도 됩니다.

### 2.4 쓰기
| 주소 | 용도 |
|---|---|
| `http://127.0.0.1:8000/` | 채용 홈(지원자) |
| `http://127.0.0.1:8000/dev` | 시험 지원자로 바로 들어가기(지원 건 버튼), 관리자 로그인 |
| `http://127.0.0.1:8000/admin/job-postings` | 공고 목록·상세(날짜 넘기기, 기술 사전) |
| `http://127.0.0.1:8000/admin/docs` | 문서 편입(PDF 올리기)·문서 확인 |
| `http://127.0.0.1:8000/admin/staffing` | 인력 요청 검토 → 공고 초안 |
| `http://127.0.0.1:8000/admin/applicants` | 지원자·1차 평가 결과 |
| `http://127.0.0.1:8000/admin/final` | 최종 선발 |

관리자 계정: `kim.hr` / `admin-1234`(데모). 시험 지원자는 `/dev`에서 지원 건 번호를 누르면 들어갑니다(시험 계정은 비밀번호가 무작위라 로그인 화면으로는 못 들어갑니다).

전형을 빨리 진행하려면: 공고 상세 → "다음 날짜로 넘기기"를 누를 때마다 수정 마감 → **1차 평가 시작** → 1차 확정 → 전형 마감 → 발표 순으로 넘어갑니다. 1차 합격과 최종 선발은 사람이 화면에서 고릅니다.

### 2.5 DB를 처음부터 만들 때(옮기지 않고 새로 시작할 때만)
```powershell
cd C:\big21\finalproject\interview
..\.venv\Scripts\python tools\migrate.py              # 스키마 올리기(up)
..\.venv\Scripts\python tools\migrate.py status       # 0014 까지 올라갔는지
..\.venv\Scripts\python tools\load_seed.py seed\skills.json   # 기술 사전(경로는 finalproject/seed 를 찾아 씀)
..\.venv\Scripts\python tools\seed_demo.py            # 관리자·가상 지원자·공고
..\.venv\Scripts\python tools\seed_demo_postings.py   # 공고 추가
```
> ⚠ `tools/migrate.py down` 을 **인자 없이** 실행하면 모든 표가 지워집니다. 데모·시험 DB에는 `up`만 씁니다. 되돌리기 시험(`roundtrip`)은 버려도 되는 DB(`interview_mig`)에서만.

---

## 3. 터미널에서 시험하기

시험은 **언제나 시험 DB `interview_test`(5434)와 Redis 2번**을 씁니다(`tests/conftest.py`가 강제로 정함). 데모 DB는 건드리지 않습니다. 시험은 시험 DB의 데이터를 지우고 다시 만듭니다. **시험 두 개를 동시에 돌리지 마세요**(시험 DB가 하나라 서로 깨뜨립니다).

```powershell
cd C:\big21\finalproject\interview
..\.venv\Scripts\python -m pytest -q                                  # 전체(가짜 LLM, 약 65분, 지금 545개 + 건너뜀 46)
..\.venv\Scripts\python -m pytest -q tests\test_coding_screen.py      # 파일 하나
..\.venv\Scripts\python -m pytest -q -k "IV42 or RAG20"              # 요구사항 ID로 골라서
..\.venv\Scripts\python -m pytest -q tests\test_e2e.py                # 전 구간(공고 → 지원 → S0~S3 → 최종)
..\.venv\Scripts\python tools\page_smoke.py --base http://127.0.0.1:8000   # 화면 21개 자바스크립트 오류 확인(서버 실행 중, 시험 모드)
```
- 가짜 LLM 시험은 외부 API를 부르지 않습니다(비용 0).
- 실제 모델로 도는 시험(비용·시간 큼, LangSmith 추적 정책은 계정주가 정함):
  ```powershell
  $env:REAL_LLM = "1"; ..\.venv\Scripts\python -m pytest -q tests\test_e2e_real.py      # 약 30분+
  ```
  `TRACE_TESTS=1`을 붙일 때만 시험이 LangSmith에 남습니다.
- 결과 기록: `tools/test_record.py`가 `data/test_records.md`에 남깁니다.
- 알려진 불안정 시험: `tests/test_d_api.py::test_DOC24_duplicate_upload…` 가 가끔 정리 단계에서 오류를 냅니다(뒤에서 도는 편입 작업과의 순서 문제). 그 파일만 다시 돌리면 통과합니다.

---

## 4. git에 올릴 것과 올리면 안 되는 것

지금 `finalproject`는 git 저장소가 아닙니다. 올리려면:
```powershell
cd C:\big21\finalproject
git init
git add .
git status          # .env, .venv, data/uploads 가 목록에 없는지 꼭 확인
git commit -m "정돌테크 면접 시스템 2026-11-24"
git remote add origin <비공개 저장소 주소>
git push -u origin main
```
**저장소는 비공개(private)로 만드세요.** 기밀 등급 코퍼스(`corpus/`)와 가상 지원자 자료가 들어 있습니다.

### 4.1 `.gitignore` (저장소 루트 `finalproject/.gitignore` 로 만들어 두었습니다)
| 막는 것 | 이유 |
|---|---|
| `.env`, `.env.*` | API 키·비밀번호 |
| `.venv/`, `__pycache__/`, `.pytest_cache/`, `*.pyc` | 새 PC에서 다시 만든다 |
| `interview/.langgraph_api/` | Studio 실행 중 생기는 임시 파일 |
| `interview/data/uploads/`, `interview/data/photos/` | 지원서 원본 PDF·사진(개인정보). DB 백업과 함께 따로 옮긴다 |
| `interview/data/corpus/`, `interview/data/audio/`, `interview/data/shots/` | 운영 코퍼스 사본·음성 캐시·화면 캡처. DB 백업과 함께 옮긴다 |
| `interview/data/*.out`, `*.log`, `*.start`, `*.end`, `*.done` | 실행 로그 |
| `backups/`, `db-backup/` | 압축 백업(크다) |
| `.claude/settings.local.json` | 개인 설정 |

### 4.2 꼭 올려야 하는 것
`interview/` 전체(위에서 막은 것 빼고) — 특히 `app/`, `config/`, `migrations/`, `tests/`(+`tests/golden/`), `tools/`, `README.md`, `STUDIO-MANUAL.md`, `langgraph.json`, `pytest.ini`, `문서/`, 그리고 `interview/data/` 안의 측정·시험 기록(`measure_records.md`, `test_records.md`, `remeasure*/`, `paper_e2e_*.json`, `real_e2e_report*.json`).
루트의 `CLAUDE.md`, `docs/`, `corpus/`, `corpus_extra/`, `fixtures/`, `reference/`, `seed/`, `requirements-trd*.txt`, `.claude/settings.json`(편집 금지 폴더 설정), 계정주 문서(`*.md`, `*.html`, `*.pdf`, `images/`, 논문 PDF 2개).

---

## 5. 이 PC에서 반드시 챙겨 갈 것 (git으로 안 가는 것)

| 무엇 | 어디 | 방법 |
|---|---|---|
| **`.env`** | `C:\big21\finalproject\.env` | USB·비밀번호 관리자 등으로 직접 옮김. 메일·메신저·git에 올리지 않음 |
| **DB 백업** | 6절에서 만드는 `db-backup\` | 직접 옮김 |
| **실행 파일 묶음** | `interview\data\uploads`, `photos`, `corpus`, `audio` | 6.3절 압축 |
| 모델 캐시(선택, 다시 받으면 수 GB·수십 분) | `C:\Users\mega\.cache\huggingface`, `C:\Users\mega\.deepface`, `C:\Users\mega\.EasyOCR` | 그대로 복사하면 새 PC에서 다시 받지 않음 |
| Ollama 모델(선택) | 새 PC에서 `ollama pull` 이 더 간단 | — |
| Claude Code 기억(선택) | `C:\Users\mega\.claude\projects\C--big21-finalproject\memory\` | 새 PC에서도 같은 경로(`C:\big21\finalproject`)를 쓰면 이 폴더를 같은 자리에 복사 |
| 이전 백업(선택) | `C:\big21\finalproject\backups\` | 필요하면 복사 |

---

## 6. 도커 DB 옮기기

**권장 방식: `pg_dump`로 DB를 파일로 뽑아 새 PC에서 되살린다.** PostgreSQL·pgvector 판이 같으면 그대로 되고, 볼륨 통째 복사보다 안전합니다.

> ⚠ PowerShell의 `>`로 바이너리 백업을 받으면 파일이 깨집니다. 아래처럼 **컨테이너 안에서 파일로 만든 뒤 `docker cp`로 꺼내세요.**
> ⚠ Git Bash에서 실행하면 `/tmp/...`가 Windows 경로로 바뀌어 실패합니다. 아래 명령은 PowerShell에서 실행하거나, Git Bash라면 먼저 `export MSYS_NO_PATHCONV=1`.
> 11-24에 이 순서로 만든 백업이 `finalproject\db-backup\`에 있습니다(크기·sha256·확인할 값은 그 폴더의 `README.md`).

### 6.1 이 PC에서 (백업)
먼저 서버·Celery·시험을 모두 끕니다.
```powershell
cd C:\big21\finalproject
mkdir db-backup
# ① 역할(사용자) — postgres, doc_agent. pg_dump 는 역할을 담지 않으므로 따로 뽑는다
docker exec interview-s2-db sh -c "pg_dumpall -U postgres --globals-only > /tmp/globals.sql"
docker cp interview-s2-db:/tmp/globals.sql db-backup\globals.sql
# ② 데모 DB(필수)
docker exec interview-s2-db pg_dump -U postgres -Fc -d interview -f /tmp/interview.dump
docker cp interview-s2-db:/tmp/interview.dump db-backup\interview.dump
# ③ 시험 DB(선택 — 없으면 새 PC에서 2.5절 순서로 만들어도 됨)
docker exec interview-s2-db pg_dump -U postgres -Fc -d interview_test -f /tmp/interview_test.dump
docker cp interview-s2-db:/tmp/interview_test.dump db-backup\interview_test.dump
# ④ 크기 확인(데모는 수백 MB 이상이어야 정상)
dir db-backup
```
Redis는 옮기지 않아도 됩니다(작업 대기열·타이머·음성 캐시라 새로 비어 있어도 됨). 진행 중이던 화상 면접 세션이 있으면 끝낸 뒤 옮기세요.

### 6.2 새 PC에서 (되살리기)
Docker Desktop을 설치한 뒤:
```powershell
# 컨테이너를 지금과 같은 이름·포트·볼륨으로 만든다
docker volume create interview_s2_pgdata
docker volume create interview_s2_redisdata
docker run -d --name interview-s2-db --restart unless-stopped -e POSTGRES_PASSWORD=1234 -e POSTGRES_DB=interview -p 5434:5432 -v interview_s2_pgdata:/var/lib/postgresql/data pgvector/pgvector:pg17
docker run -d --name interview-s2-redis --restart unless-stopped -p 6380:6379 -v interview_s2_redisdata:/data redis:7-alpine

cd C:\big21\finalproject
# ① 역할 (postgres 가 이미 있다는 오류 한 줄은 무시)
docker cp db-backup\globals.sql interview-s2-db:/tmp/globals.sql
docker exec interview-s2-db psql -U postgres -f /tmp/globals.sql
# ② 데모 DB (POSTGRES_DB=interview 로 빈 DB가 이미 있다)
docker cp db-backup\interview.dump interview-s2-db:/tmp/interview.dump
docker exec interview-s2-db pg_restore -U postgres -d interview /tmp/interview.dump
# ③ 시험 DB
docker exec interview-s2-db createdb -U postgres interview_test
docker cp db-backup\interview_test.dump interview-s2-db:/tmp/interview_test.dump
docker exec interview-s2-db pg_restore -U postgres -d interview_test /tmp/interview_test.dump
# ④ 되돌리기 시험용 빈 DB(선택)
docker exec interview-s2-db createdb -U postgres interview_mig
```
비밀번호 `1234`·포트 5434·6380은 지금 코드(`tests/conftest.py`)와 문서가 쓰는 값입니다. 바꾸면 `.env`와 `conftest.py`의 주소도 같이 바꿔야 합니다. 운영 배포 방식은 계정주 지시서 `docs/claude/infra.md`를 따릅니다(아직 없음).

### 6.3 실행 파일 묶음 옮기기
이 PC에서:
```powershell
cd C:\big21\finalproject\interview
tar -czf ..\db-backup\data-files.tgz data/uploads data/photos data/corpus data/audio
```
새 PC에서(코드를 받은 뒤):
```powershell
cd C:\big21\finalproject\interview
tar -xzf ..\db-backup\data-files.tgz
```
DB 안의 지원서·문서 기록이 이 파일들을 가리키므로 **DB와 같은 시점의 것**이어야 합니다.

---

## 7. 새 PC 설치 순서

1. **기본 프로그램**: Python **3.12**, Git, Docker Desktop, Ollama, Java(JDK 17, 코딩 채점용), Microsoft Edge(화면 점검·PDF 문서 만들기).
2. **코드**: `git clone <저장소> C:\big21\finalproject`
3. **`.env`**: 옮겨 온 파일을 `C:\big21\finalproject\.env` 에 둔다.
4. **가상환경**:
   ```powershell
   cd C:\big21\finalproject
   py -3.12 -m venv .venv
   .venv\Scripts\python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
   .venv\Scripts\python -m pip install -r requirements-trd.lock-py312-win.txt
   .venv\Scripts\python -m pip install "langgraph-cli[inmem]"     # Studio 를 쓸 때만
   ```
   GPU(CUDA)로 torch 를 쓰려면 torch 줄만 CUDA 판 주소로 바꿉니다.
5. **Ollama 모델**: `ollama pull qwen3:8b` · `ollama pull bge-m3`
6. **모델 캐시**: 5절에서 복사한 폴더를 `C:\Users\<새 사용자>\` 아래 같은 이름으로 둔다(안 하면 첫 실행 때 자동으로 받음: 교차 인코더 bge-reranker-v2-m3, NLI mDeBERTa, faster-whisper large-v3-turbo, DeepFace, EasyOCR).
7. **DB**: 6.2절.
8. **실행 파일 묶음**: 6.3절.
9. **확인**: 8절.

---

## 8. 옮긴 뒤 확인

```powershell
cd C:\big21\finalproject\interview
..\.venv\Scripts\python tools\migrate.py status            # 0014 까지 적용
docker exec interview-s2-db psql -U postgres -d interview -c "SELECT count(*) FROM company_docs; SELECT count(*) FROM applications; SELECT posting_code, status FROM job_postings;"
#   회사 문서 396개, 공고 JP-AI-01·JP-BE-01·JP-BE-03·JP-FE-01 (open) 이 보여야 함(11-24 기준)
$env:PYTHONUTF8 = "1"; ..\.venv\Scripts\python -m uvicorn app.main:factory --factory --port 8000
#   다른 창에서: curl http://127.0.0.1:8000/healthz  →  {"ok": true}
..\.venv\Scripts\python tools\page_smoke.py --base http://127.0.0.1:8000   # 화면 21개, 오류 0
..\.venv\Scripts\python -m pytest -q tests\test_coding_screen.py           # 짧은 시험 하나
```
전체 시험(약 65분)까지 통과하면 옮기기가 끝난 것입니다.

---

## 9. 자주 막히는 곳

| 증상 | 원인·해결 |
|---|---|
| 서버가 `KeyError: 'REDIS_URL'`로 안 뜸 | `.env`에 `REDIS_URL=redis://localhost:6380/1` 줄이 없음 |
| `.env`를 읽다 cp949 오류 | `$env:PYTHONUTF8 = "1"` 을 먼저 |
| 관리자 버튼(날짜 넘기기·게시)이 500 오류 | 11-23 이전 코드. 지금 코드는 고쳐져 있음(서버를 새 코드로 다시 띄우기) |
| 8000번 포트를 이미 누가 씀 | `netstat -ano | findstr :8000` 로 PID 확인 후 그 프로그램을 끄거나 `--port 8001` |
| 시험이 서로 깨짐 | 시험을 두 개 이상 동시에 돌림. 하나씩 |
| 화면이 옛 모양 | 브라우저 Ctrl+F5 |
| 꼬리 질문이 아주 느림 | Ollama가 GPU를 못 씀(`ollama ps`의 PROCESSOR 칸 확인). 8b는 6GB GPU에서 느린 편 |
| Google 로그인에서 `redirect_uri_mismatch` | Google Cloud Console → API 및 서비스 → 사용자 인증 정보 → 이 시스템의 OAuth 클라이언트(웹 애플리케이션) → **승인된 리디렉션 URI**에 서버 주소 그대로 추가: `http://127.0.0.1:<포트>/api/auth/social/google/callback` (localhost 로 쓰면 그 주소도). 11-25 에 8001 번 주소를 추가해 해결. 포트·주소를 바꾸면 다시 추가하고, 동의 화면이 "테스트"면 로그인할 계정을 테스트 사용자에 넣는다 |
| 실제 지원자를 받기 전 | `LANGSMITH_TRACING=false`, `config/settings.yaml`의 `tracing.langsmith_full: false`, `test_mode: false`, 관리자 비밀번호 교체(`README.md` 9절) |

---

## 10. 11-24~26에 더한 도구와 설정

### 10.1 Playwright 시연 녹화 도구
설치(한 번): `..\.venv\Scripts\python -m pip install playwright==1.65.1` 뒤 `..\.venv\Scripts\python -m playwright install chromium`(이 판이 쓰는 Chromium·ffmpeg 를 받는다). `requirements-trd.txt`에도 적혀 있다.

| 도구 | 하는 일 | 명령(`interview` 폴더, PowerShell) |
|---|---|---|
| `tools/demo_record.py` | 공고 만들기(D, JARVIS 논문 편입)부터 지원 → S0 → S1(코딩 모범 답안) → S2(화상, 모범 답안을 글로) → S3·최종 선발까지 관리자·지원자 화면을 오가며 단계별 webm 7개로 녹화. 실제 LLM 을 부른다(약 140회, 75분) | `$env:PYTHONUTF8="1"; ..\.venv\Scripts\python tools\demo_record.py` |
| 이어서 찍기 | 중간에 멈추면 그 단계부터 | `..\.venv\Scripts\python tools\demo_record.py --from-stage 5 --state data\demo_video\<폴더>\state.json` |
| `tools/demo_tour_docs.py` | 이미 끝난 문서 편입 한 건을 관리자 화면으로 둘러보는 1분 영상(LLM 호출 없음) | `..\.venv\Scripts\python tools\demo_tour_docs.py --run 1 --posting JP-AI-02` |

- 결과: `interview\data\demo_video\<YYYYMMDD-HHMM>\` 에 단계별 `NN_*.webm` 과 기다린 구간을 적은 `NN_*.timeline.json`(편집 때 잘라낼 구간).
- 서버(8001)가 시험 모드로 떠 있어야 한다. 녹화 중에는 같은 서버로 다른 면접·날짜 넘기기를 하지 않는다(데모 DB 를 같이 쓴다).
- LangSmith 추적은 `.env`를 따른다(켜져 있으면 녹화 중 모든 호출이 남는다).
- 녹화하면 데모 DB 에 새 공고·지원 건이 쌓인다. 다시 찍으려면 녹화 전 백업으로 되돌린다(11절).
- 자세한 옵션: `interview\tools\demo_record_README.md`
- 11-26 완성본: `data\demo_video\20261125-2150\`(원본 단계별 영상), `data\demo_video\20261126\Final.webm`(4분 배속 편집본, 구간별 배속은 같은 폴더 `Final_plan.json`).

### 10.2 새 설정값(`interview\config\settings.yaml`)
| 키 | 지금 값 | 뜻 |
|---|---|---|
| `s2.tail_fusion.enabled` | `true` | 화상 꼬리 1·2 검색에 RAG-Fusion(답변 개념 2개 이상이면 개념별 검색 + RRF). 11-23 비교 뒤 켬 |
| `search.exact_vector` | `true` | 벡터 검색을 정확한 거리 계산으로(근사 색인 안 씀) |
| `s0.rerank` | `true` | 1차 서류 근거에 bge-reranker 점수를 참고로 붙임(S0-13, 순위·판정 불변) |
| `s3.judge_max_tokens` | `8000` | 종합 평가(judge) 응답 한도. 3500 이면 잘려서 보고서가 "지연"이 됐다(11-25) |
| `coding.recursion_limit_graph` | `25` | S1 그래프 단계 상한(코드에서 설정으로 옮김) |
| `test_mode` | `true` | 켜져 있으면 시험 지원 건에서만: 코딩 "모범 답안 채우기"(코드·설명 한 자씩), 화상 모범 답안(평가 근거 기반, 외부 모델 — R4 시험 모드 예외), 날짜 넘기기. 실제 지원자를 받기 전 `false` |

### 10.3 검색 품질 평가 도구(`tools/retrieval_eval.py`)
- 평가 세트: `interview\data\retrieval_eval\eval_set_v1.json`(53건, **계정주 검토 전 초안**). 설명: `data\retrieval_eval\README.md`.
- 실행(DB 는 읽기만, LLM 없음, 질의 임베딩만 bge-m3):
  ```powershell
  $env:PYTHONHASHSEED="0"; ..\.venv\Scripts\python tools\retrieval_eval.py --db postgresql://postgres:1234@localhost:5434/interview
  ```
  선택: `--fusion on|off`, `--exact-vector on|off`, `--scope s1_units`(범위만), `--out <폴더>`. 결과: `data\retrieval_eval\<시각>\summary.md`(범위별 recall@k·hit@1·MRR·nDCG).
- 평가 세트 다시 만들기: `..\.venv\Scripts\python tools\retrieval_eval_build.py --db postgresql://postgres:1234@localhost:5434/interview`
- 11-24 기준값: 전체 recall@k 0.78, MRR 0.84. 가장 약한 곳은 코딩 3번 단위 코드 검색(0.49).

### 10.4 RAG-Fusion 비교 도구(`tools/fusion_compare/`)
- 화상 꼬리 질문을 RAG-Fusion 끔/켬으로 같은 답변 10건에 돌려 근거 관련성·질문 품질·시간을 비교(사내 qwen3:8b 가 판정). **약 80분, 사내 모델을 계속 쓰므로 면접 중에는 돌리지 않는다.** 시험 DB 에 측정용 공고를 넣고 지우므로 pytest 와 동시에 돌리지 않는다.
  ```powershell
  ..\.venv\Scripts\python tools\fusion_compare\run_compare.py                               # 10건 → data\fusion_compare\<오늘>\raw\
  ..\.venv\Scripts\python tools\fusion_compare\summarize.py data\fusion_compare\<오늘>       # summary.md·summary.json
  ```
- 11-23 결과: `data\fusion_compare\2026-11-23\`(개념 직접 비율 0.59→0.72, 꼬리 질문 이어짐 1.2→1.6, 문항당 +5초). 자세한 것: `tools\fusion_compare\README.md`.

---

## 11. 백업 파일 목록(`C:\big21\finalproject\db-backup\`, 11-26 기준)

| 파일 | 만든 때 | 내용 | 되살리기 |
|---|---|---|---|
| `globals.sql` | 11-24 15:34 | DB 역할(postgres, doc_agent) | 6.2절 ① |
| `interview.dump` | 11-24 15:37 | 데모 DB(PC 이전용 첫 백업) | 6.2절 ② |
| `interview_test.dump` | 11-24 15:37 | 시험 DB | 6.2절 ③ |
| `data-files.tgz` | 11-24 17:15 | `interview/data` 의 uploads·photos·corpus·audio | 6.3절 |
| `interview_20261125_before_demo_record.dump` | 11-25 17:19 | 데모 DB, 시연 녹화 직전(편입 기록 0, 공고 4개, 지원 건 5) — 녹화를 다시 찍을 때 이 상태로 되돌린다 | 6.2절 ②와 같은 방법 |
| `interview_20261125_after_demo_record1.dump` | 11-25 20:53 | 데모 DB, 첫 녹화 직후(실패한 첫 판) | 필요할 때만 |
| `README.md` | 11-24 | 11-24 백업의 크기·sha256·되살린 뒤 맞아야 할 값 | — |

- 첫 녹화 때 운영 코퍼스에 생긴 문서 21개는 `C:\big21\finalproject\backups\demo_record1_runtime_corpus_20261125\`에 옮겨 두었다.
- **주의: 지금(11-26) 데모 DB 의 최신 상태 — 두 번째 녹화 결과(JARVIS 편입 문서 27개, 공고 JP-AI-02, 지원 건 6, 정상 종합 보고서)와 그때 생긴 `interview\data\corpus\*HWLOOP*` 파일 — 는 아직 백업이 없다.** PC 를 옮기기 직전에 6.1절과 6.3절 순서로 새로 백업한다.
- 데모 DB 를 녹화 전으로 되돌리는 법(11-25 에 쓴 순서): 서버 끄기 → `docker cp` 로 덤프 넣기 → `psql -c "DROP DATABASE interview" -c "CREATE DATABASE interview"` → `pg_restore -d interview` → 데모 Redis 비우기 `docker exec interview-s2-redis redis-cli -n 1 flushdb` → 녹화로 생긴 `data\corpus` 파일 옮기기 → 서버 다시 띄우기. **되돌리기 전에 지금 상태를 먼저 백업한다.**

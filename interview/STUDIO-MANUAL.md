# LangGraph Studio 매뉴얼 — D부터 S3까지 Input·Resume으로 돌려 보기

Studio에서 그래프 하나를 고르고 **Input**(처음 상태)을 넣어 **Submit**하면 그 그래프가 돕니다. 그래프가 사람을 기다리는 곳(⏸ interrupt)에서 멈추면, 화면의 **Resume** 칸에 재개 값(JSON)을 넣어 이어 갑니다.

이 매뉴얼은 그래프마다 다음을 적습니다.
- Input 칸이 무슨 뜻인지
- 어디서 멈추는지
- Resume에 무엇을 넣는지
- 돌리기 전에 DB에 무엇이 있어야 하는지

## 0. 먼저 알아 둘 것(중요)

| | |
|---|---|
| **진짜로 바뀝니다** | Studio 그래프는 운영 그래프와 같은 코드라서 **데모 DB(`interview`)의 행을 실제로 만들고 상태를 바꿉니다.** 예: 문서 편입, 공고 게시, 1차 결정, 화상 세션, 보고서. |
| **진짜 LLM을 부릅니다** | Anthropic(외부)과 Ollama `qwen3:8b`(사내, 11-21부터. 4b보다 약 2.5배 느림)를 부릅니다. 외부 호출은 비용이 듭니다. `.env`에서 LangSmith를 켜 두었다면 Studio 실행도 추적됩니다. |
| **체크포인트는 Studio 메모리에** | Studio(`langgraph dev`)는 자기 메모리에 상태를 둡니다. 서버를 끄면 멈춰 있던 thread가 사라집니다. 이때 DB에는 그때까지 한 일이 남아 있어서, 같은 지원 건을 처음부터 다시 돌리면 "이미 끝났다"류로 거절될 수 있습니다. |
| **한 지원 건은 한 곳에서만** | 웹 앱(uvicorn·Celery)이 같은 지원 건을 돌리는 동안 Studio에서 같은 건을 돌리지 마세요. 둘이 같은 DB 행을 건드립니다. |
| **그래프 사이를 잇는 일은 그래프 밖에 있습니다** | 운영에서는 날짜 신호(T+7·T+14·T+35·T+42), 지원서 제출, 코딩 응시 시작, S2가 끝난 뒤 S3 시작을 웹 앱과 예약 작업이 합니다. Studio에서는 이 일을 `tools/studio_prep.py`나 웹 화면으로 직접 해 줘야 합니다(아래 순서에 적었습니다). |
| **Resume 형식 검사가 없습니다** | 운영에서는 웹 API가 재개 값 형식을 검사합니다(LG-33). Studio의 Resume은 그 검사 없이 그래프로 바로 들어가므로, 아래 예시 형식을 그대로 지켜 주세요. |

### 띄우기(PowerShell, `interview` 폴더)
```powershell
$env:PYTHONUTF8 = "1"                                                      # .env 를 UTF-8 로 읽게 (cp949 오류 방지)
$env:DATABASE_URL = "postgresql://postgres:1234@localhost:5434/interview"   # .env 에 넣으셨으면 생략
$env:REDIS_URL = "redis://localhost:6380/1"
..\.venv\Scripts\langgraph.exe dev --port 2025                            # 2024 는 이 컴퓨터의 다른 서버가 쓰고 있음
```
브라우저에서는 `https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2025`를 엽니다.

### 준비 도구(다른 PowerShell 창, 같은 환경변수)
```powershell
..\.venv\Scripts\python.exe tools\studio_prep.py ids      # 지금 쓸 수 있는 번호(run_id·application_id·session_id·report_id)와 공고 날짜
```
- 관리자 번호(`admin`, `decided_by`)는 `ids`의 첫 줄에 나옵니다. 데모 DB에서는 `1`(kim.hr)입니다.
- `ids`는 읽기만 합니다. `doc`·`at`·`coding`은 DB를 바꿉니다.

---

## 1. 전체 순서(D → S3)

```
D  d_document   논문 → 사내 문서 → [⏸확인] → [⏸인력 요청] → 공고 초안 → [⏸게시]
   (웹)          지원자가 채용 홈에서 PDF로 지원                      ← 그래프 밖
   (준비)        at <공고> 7.1   (1차 시작일)                         ← 그래프 밖
S0 s0_screening 지원 건마다: 읽기 → 나누기 → 요건 → 검색 → 점수 → [⏸1차 결정]
   (준비)        at <공고> 14.1  → 같은 thread 에 Resume {"kind":"expire"} → 확정 → handoff
   (준비)        coding <지원 건>  (지원자가 코딩 '시작'을 누른 것)
S1 s1_coding    [⏸2번 끝] → 채점 → 3번 준비 → [⏸3번 끝] → 결과 저장(화상 대기)
S2 s2_interview 시작 조건 → [⏸장치 점검] → 동의·본인 확인 → 준비 → 1·2번 → 기술 문항(에이전트) …[⏸답변]… → 끝
S3 s3_report    읽기 → judge ⇄ verify → 보고서 → [⏸최종 결정]
   s3_ranking   공고 순위
```
지금 데모 DB에는 **화상 대기(`coding`) 지원 건 2개**(application_id 1·2)가 있습니다. 그래서 **S2와 S3는 바로** 해 볼 수 있습니다. D도 바로 됩니다. S0·S1은 지원서가 있어야 합니다(1-1).

---

## 2. D — `d_document` (문서 편입 → 공고)

**준비**: 문서 작업 한 건을 만듭니다. 웹에서 올리면 웹 앱이 바로 그래프를 시작해 버리므로, Studio에서는 이 도구로 만듭니다.
```powershell
..\.venv\Scripts\python.exe tools\studio_prep.py doc ..\2611.24681v1.pdf
```

**Input**
```json
{"run_id": 12}
```
| 칸 | 뜻 |
|---|---|
| `run_id` | 위에서 나온 문서 작업 번호(`doc_runs.run_id`). 나머지 칸(`status`·`resume`·`result`·`postings`·`published`·`done`)은 그래프가 채우니 비워 둡니다. |

**흐름과 멈춤**
1. `agent`: 문서 편입 에이전트(Anthropic)가 읽기 → 분류 → 사내 문서 생성 → 번역 → 직무 카드·JD·인력 요청 제안. 10분 이상 걸릴 수 있습니다(실제 E2E에서 약 14분).
   - 기술 문서면 `wait_confirm`에서 멈추고, 비기술 문서면 `wait_approval`에서 멈춥니다.
2. ⏸ **`wait_confirm`(문서 확인)**: 담당자가 만들어진 문서를 확인했다는 뜻입니다.
   ```json
   {"admin": 1}
   ```
   → 코퍼스에 반영하고, 인력 요청이 있으면 다음으로 갑니다.
3. ⏸ **`wait_staffing`(인력 요청 확정)**: 재개 값이 깁니다. 도구로 만들어 붙이세요.
   ```powershell
   ..\.venv\Scripts\python.exe tools\studio_prep.py staffing 12 BE
   ```
   - 도구는 LLM 제안의 첫 요청을 **백엔드 신입 1·주니어 1, 한 공고로 묶기**로 바꿔 줍니다(총인원 2~10명 규칙). 출력된 `{"kind":"confirm","admin":1,"final":{...}}`를 Resume에 붙입니다.
   - 거부하려면 `{"kind":"reject","admin":1,"reason":"사유"}`.
   - 규칙에 어긋나면(예: 총인원 1명) 결과에 `STAFFING_INVALID`가 남고, **같은 자리에서 다시 멈춥니다.** 고친 값으로 다시 Resume하면 됩니다.
4. `draft_postings`: 공고 초안(LLM)을 만들고 점검합니다.
5. ⏸ **`wait_publish`(게시)**: 멈춤 값의 `postings`에 게시할 공고 코드가 나옵니다. 공고마다 한 번씩 넣습니다.
   ```json
   {"posting_code": "JP-BE-04", "admin": 1}
   ```
   - 공고 점검에 걸리면 결과에 오류가 남고 다시 멈춥니다. 그때는 관리자 화면에서 "다시 생성"을 누른 뒤 다시 Resume합니다.

**결과**: `job_postings`에 공고가 `open`으로 게시됩니다.

### 1-1. 지원(그래프 밖)
- 웹 앱을 띄우고(README 4절) 채용 홈에서 그 공고에 지원합니다.
- 로그인 화면의 가상 지원자 목록에서 고르면 됩니다.
  - "새 지원자"를 고르고 이력서 PDF로 `fixtures/pdf/JP-BE-*.pdf`를 올려도 됩니다.
  - "이력서 PDF 올라감"으로 표시된 가상 지원자를 고르고 지원서를 제출해도 됩니다.
- 지원 건은 `submitted` 상태로 생깁니다. 번호는 `ids`로 확인합니다.

---

## 3. S0 — `s0_screening` (1차 서류)

**준비**: 공고 날짜를 1차 시작일 뒤로 옮깁니다(운영에서는 T+7 날짜 신호).
```powershell
..\.venv\Scripts\python.exe tools\studio_prep.py at JP-BE-04 7.1
```

**Input**(지원 건마다 새 thread)
```json
{"application_id": 5}
```
| 칸 | 뜻 |
|---|---|
| `application_id` | 1차를 볼 지원 건. 상태가 `submitted`이고 공고가 T+7 뒤여야 합니다. |
| `existing_eval` | 이미 1차 평가가 있으면 그 `evaluation_id`를 넣어 **평가를 건너뛰고 결정 대기로 바로** 갑니다. 처음이면 넣지 않습니다. |
| 나머지 | 그래프가 채웁니다. |

**흐름**: `ingest` → `split_store`(이력서를 칸 단위로 나눔) → `sparse_check`(기재 부족 알림) → `qualify`(평가 레벨) → `retrieve`(칸마다 검색) → `score`(LLM 평가 저장) → ⏸ `hr_screen`

⏸ **`hr_screen`(담당자 1차 결정)**: 몇 번이든 바꿀 수 있고, 결정은 쌓이기만 합니다.
```json
{"phase": "S0", "graph_version": "s0-1", "decision": "pass", "decided_by": 1, "reason": "요건 충족"}
```
- `decision`은 `pass`·`fail`·`hold` 중 하나입니다.
- `phase`·`graph_version`이 다르면 무시되고 `flags`에 기록됩니다.
- 넣고 나면 다시 `hr_screen`에서 멈춥니다(T+14까지 바꿀 수 있게).

**확정(T+14)**: 날짜를 옮기고 **같은 thread에** expire를 넣습니다.
```powershell
..\.venv\Scripts\python.exe tools\studio_prep.py at JP-BE-04 14.1
```
```json
{"kind": "expire"}
```
- 마지막 결정이 합격이면 → `coding_waiting`(코딩 대기)이 되고 `handoff`(코딩용 약점 요약, LLM)를 만듭니다.
- 그 밖(불합격·보류·미결정)은 → `screen_rejected`가 됩니다.

---

## 4. S1 — `s1_coding` (코딩)

**준비**: 지원자가 코딩 응시 "시작"을 누른 것처럼 세션을 만듭니다. 1·2번 문제가 배정됩니다.
```powershell
..\.venv\Scripts\python.exe tools\studio_prep.py coding 5
```
- 공고가 응시 기간(T+14 ~ T+35) 안이어야 합니다.
- 도구가 출력한 값을 Input에 넣습니다.

**Input**
```json
{"application_id": 5, "session_id": 3}
```

**흐름과 멈춤**
1. ⏸ **`wait_ct2`**: 지원자가 1·2번을 푸는 중입니다. 코드 제출은 웹의 코딩 화면에서 합니다. Studio에는 "2번이 끝났다" 신호만 넣습니다.
   ```json
   {"kind": "ct2_done"}
   ```
   - 제출 없이 넘기면 1·2번은 0점으로 채점됩니다.
   - 시간 끝 신호는 `{"kind": "timeout"}`입니다. 이 경우 3번 없이 결과 저장으로 갑니다.
2. `grade`(1·2번 점수 → 등급) → `assign_slot3`(3번 출제: 리뷰·HyDE·검색·출제·검증, LLM 여러 번. 실패하면 같은 등급의 대체 문제)
3. ⏸ **`wait_ct_end`**: 3번을 푸는 중입니다.
   ```json
   {"kind": "ct3_done"}
   ```
4. `finalize`: 리뷰·난이도 조정(LLM)을 하고 결과를 저장합니다. 상태가 `coding`(화상 대기)이 됩니다.

---

## 5. S2 — `s2_interview` (화상 면접) ← 데모 DB에서 지금 바로 가능

**Input**
```json
{"graph_version": "s2-agent-1", "application_id": 1, "flags": []}
```
| 칸 | 뜻 |
|---|---|
| `graph_version` | `s2-agent-1`(에이전트판, 운영 기본)이나 `s2-rule-1`(규칙판). 한 지원 건은 한 판으로만 이어 갈 수 있습니다. |
| `application_id` | 상태가 `coding`이나 `interview`이고, 응시 기간 안이며, 끝난 화상 세션이 없는 지원 건. 지금 데모 DB에서는 **1 또는 2**입니다. |
| `flags` | 빈 목록 `[]`. 그래프가 무시된 재개 같은 기록을 쌓습니다. |

**흐름과 멈춤**
1. `gate`: 시작 조건을 봅니다. 안 맞으면 `rejected`에 이유가 남고 끝납니다. 예: `STATUS_NOT_READY`, `OUTSIDE_EXAM_WINDOW`, `ALREADY_FINISHED`.
2. ⏸ **`device_check`(장치 점검)**: 최대 3번입니다.
   ```json
   {"phase": "S2", "ok": true}
   ```
   - `{"phase":"S2","ok":false}`로 3번 실패하면 `wait_staff`(담당자 대기)로 갑니다. 거기서 `{"phase":"S2","signal":"T35"}`를 넣으면 불참 처리됩니다.
3. `consent_gate`(외부 AI 동의가 없으면 끝) → `identity_verify`(시험 지원자는 건너뜀) → `prepare`(세션, 주제 순서, 1·2번 질문)
4. ⏸ **답변(`q1_ask` → `q2_ask` → `agent`/`tools` …)**: 멈출 때마다 화면에 질문이 보입니다. 멈춤 값에는 `item`(문항 번호), `kind`(`q1`·`q2`·`main`·`tail1`·`tail2`·`supp`), `question`, `situation`(꼬리 질문 상황 카드)이 들어 있습니다. **멈춤 값의 `item`을 그대로** 넣으세요.
   ```json
   {"phase": "S2", "item": 3, "status": "ok", "text": "먼저 지연이 어디서 생기는지 구간별 p95를 찍어 확인하겠습니다. ...", "source": "text"}
   ```
   | 칸 | 뜻 |
   |---|---|
   | `status` | `ok`(답함)·`timeout`(시간 초과)·`silent`(무응답)·`no_stt`(음성 인식 실패) |
   | `text` | 답변 글. 길고 구체적일수록 꼬리 질문이 나옵니다. |
   | `source` | `voice`·`text`. 기록만 하고 점수에는 쓰지 않습니다(R6). |
   | `input_ms`, `raw`, `edit_ratio` | 넣지 않아도 됩니다. 기록만 합니다. |

   - 기술 문항은 에이전트(Anthropic)가 도구로 본 질문·꼬리·보충을 고르고, 채점은 사내 모델과 외부 모델이 합니다.
   - 한 면접은 1·2번과 기술 8문항, 그리고 꼬리·보충 질문으로 보통 **멈춤이 10~14번** 나옵니다.
5. `finish`: 결과(`tech_score`)를 저장하고 끝납니다.
   - **주의(11-21 바로잡음): Studio에서도 `finish`가 S3 보고서를 바로 만듭니다.** `app/studio.py`가 S3 그래프(메모리 체크포인트)를 명시해 넘기므로(11-22: 그래프 없는 대체 경로 삭제, R2) judge(외부 Anthropic) → 보고서까지 만들고 최종 결정 대기에서 멈춥니다. 그 결정 대기는 Studio 화면에 보이지 않으므로, 결정은 아래 6절처럼 `s3_report`를 새 thread로 열어 `existing_report_id`로 이어 갑니다. 공고 순위 요청 처리(`rank`)도 이때 같이 돕니다.

---

## 6. S3 — `s3_report`·`s3_ranking` (종합 보고서·순위)

**`s3_report` Input**
```json
{"application_id": 1, "version": 1}
```
| 칸 | 뜻 |
|---|---|
| `application_id` | 화상 면접이 끝난(`interview_session.status='finished'`) 지원 건 |
| `version` | 보고서 판. 처음이면 `1`, 다시 만들면 `ids`의 "마지막 판 + 1" |
| `existing_report_id` | 이미 있는 보고서로 **결정만** 하려면 그 `report_id`(이때는 judge를 건너뜀) |

**흐름**: `load` → `checks` → `judge`(Anthropic, 최대 3회) ⇄ `verify`(코드 검사 V1~V10) → `report`(저장) → ⏸ `hr_decide`

⏸ **`hr_decide`(최종 결정)**: `report_id`는 멈춤 값에 나옵니다.
```json
{"phase": "S3", "graph_version": "s3-1", "decision": "pass", "decided_by": 1, "report_id": 7, "reason": "근거 충분"}
```
- `decision`은 `pass`·`fail`·`hold`입니다.
- 발표일 확정은 `{"kind": "expire"}`입니다(운영에서는 T+42 신호). 데모에서는 먼저 `at <공고> 42.1`로 날짜를 옮기세요.

**`s3_ranking` Input**(공고 순위)
```json
{"posting": "JP-BE-03", "mode": "insert", "inserted": 0}
```
- `mode`가 `insert`면 대기 중인 순위 요청을 하나씩 처리합니다.
- `mode`가 `final`이면 확정 패스를 돕니다.
- 멈춤은 없습니다.

---

## 7. 막힐 때

| 보이는 것 | 뜻·할 일 |
|---|---|
| `rejected: STATUS_NOT_READY`, `OUTSIDE_EXAM_WINDOW` | 지원 건 상태나 공고 날짜가 그 단계가 아닙니다. `ids`로 상태와 T+일을 보고, 필요하면 `at`으로 날짜를 옮기세요. |
| `ALREADY_FINISHED`, `ALREADY_STARTED` | 그 지원 건은 이미 그 단계를 끝냈습니다. 다른 지원 건으로 하세요. |
| `decision_ignored:…`(flags) | `phase`나 `graph_version`이 틀렸습니다. S0은 `S0`·`s0-1`, S3은 `S3`·`s3-1`입니다. |
| `STAFFING_INVALID` | 인력 요청이 규칙에 어긋납니다. 총인원 2~10명, 레벨마다 필수 요건 1개 이상이어야 합니다. 같은 자리에서 다시 Resume하세요. |
| `KeyError: 'DATABASE_URL'` | 환경변수가 없습니다. 0절 "띄우기"를 보세요. |
| `UnicodeDecodeError: 'cp949'` | `$env:PYTHONUTF8 = "1"`을 먼저 넣으세요. |
| `Failed to fetch` | 포트를 확인하세요(2024는 다른 서버가 쓰고 있어 2025 사용). 브라우저의 로컬 네트워크 허용도 확인하세요. |
| 서버를 껐다 켰더니 thread가 없음 | Studio 체크포인트는 메모리에만 있습니다. 새 thread로 시작하되, 이미 DB에 진행된 만큼은 다시 하지 않습니다. 예: S0은 `existing_eval`, S3은 `existing_report_id`로 결정 대기부터 시작합니다. |

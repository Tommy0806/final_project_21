# DB ERD · TRD — 정돌테크 면접 시스템

> 2026-11-15 기준. 결정 N1~N91 반영. 이 문서는 Claude Code가 1단계(DB 단계(1단계))에서 migration을 쓸 때 읽는 기준 문서다.
> 요구사항 ID(`DB-01`~)의 원문·수용 기준·검증은 `spec/08-DB.md`에 있고, 이 문서는 **표와 칸 단위**로 그것을 풀어 쓴 것이다. 둘이 다르면 `통합-TRD.md`와 `docs/claude/decisions.md`가 이기고, 다르다는 것을 단계 보고에 적는다.

## 0. 읽는 법

- **DB는 빈 폴더에서 처음부터 새로 만든다**(계정주 11-15). 이전 구현의 DB를 올려 고치는 것이 아니다.
- **최종 스키마 = 4절(이전 스키마 0036의 표 90개) − 아래 "만들지 않는 것" + 6절의 변경 + 5절의 새 표 17개.** 표는 107개 안팎이다. `system-map.html`을 브라우저로 열면 그림으로 본다.
- **4절은 본보기다.** 이전 구현이 쓰던 표와 칸이고, 이름을 그대로 쓰는 것이 기본이다(적재 형식·참고 자료와 맞추기 위해). 4절에 있다고 무조건 만들지는 않는다.
- **이름은 제안이다.** 5·6절의 새 표·칸·뷰·트리거·거부 코드 이름은 1단계에서 "만들 것 표"로 정리해 계정주 승인을 받은 뒤 확정한다(R9). 다르게 지으면 이유를 보고한다.

### 만들지 않는 것

| 대상 | 이유 |
|---|---|
| `schedules`, `schedule_changes` | 날짜는 공고의 칸 7개가 정한다. 지원자별 일정이 없다 |
| `exam_window_log` | 시험 판은 전형 마감을 고칠 수 없다(N66). 날짜를 당기는 기록은 `test_clock_advances`가 맡는다 |
| `coding_invite`의 `token_hash`·`used_at`·`revoked_at` | 1회용 응시 링크를 쓰지 않는다(N26). 응시 안내는 `applicant_notice`의 한 종류다. 장치 점검(`device_check`)이 `coding_invite`에 걸려 있으므로, 이 표를 없애고 `device_check`를 지원 건에 바로 걸지 1단계에서 정해 보고한다 |
| `hiring_policy`의 `invite_days`·`hold_days`·`notice_days` | 링크 기한, 보류 3일 자동 불합격을 쓰지 않는다(N26·N37·N53) |
| `v_invite_expired`, `v_hold_expired`, `INVITE_*`·`HOLD_NOT_EXPIRED` 거부 코드, 행위자 `system:hold_expired` | 위와 같다 |
| `job_postings`의 `career_level`(단수), `opens_at`·`closes_at`(date) | `career_levels` 배열과 날짜 7개가 대신한다 |
| 결정 표의 text 결정자 칸 | 관리자 계정 FK로 만든다 |
| `alembic_version`, `checkpoint_*` | 직접 만들지 않는다. Alembic과 LangGraph PostgresSaver가 만든다 |
| 합산 점수 칸·뷰 | 종합 점수는 없다(R3) |
- **값이 없는 것**은 임의로 채우지 않는다(13절).
- 이전 실험 자료(`reference/`)와 이 문서가 다르면 이 문서가 이긴다.
- 접속은 `DATABASE_URL` 환경변수로만 읽는다. 포트 숫자를 코드·설정·compose·시험 코드에 적지 않는다(N80).

## 1. 원칙

| # | 원칙 | 뜻 | 요구사항 |
|---|---|---|---|
| 1 | 저장소는 PostgreSQL 하나 | 표, 벡터(pgvector), LangGraph 체크포인트(PostgresSaver)가 같은 DB에 있다. 다른 벡터 DB·파일 체크포인트 0개 | DB-01, N74 |
| 2 | 판단은 사람, 상태 변경은 코드, 글은 LLM | DB는 트리거와 CHECK로 규칙을 한 번 더 막는다. 규칙마다 거부 시험 1개 이상 | DB-03, R1·R2 |
| 3 | 날짜는 공고 한 행에 실제 시각으로 | 설정값은 간격일 뿐이고, 공고를 만들 때 날짜 7개를 계산해 공고 행에 저장한다. 잠금·평가 시작·자동 불합격·응시 기간은 이 칸만 읽는다. 지원자마다 다른 기한은 없다 | DB-50, N66 |
| 4 | 보관 기한은 지원 건의 한 칸(`retain_until`) | 끝 상태가 될 때 8절 규칙표로 채우고, 삭제 작업은 이 칸만 본다 | DB-34, N55 |
| 5 | 시스템이 한 일은 이름으로 남긴다 | 허용 행위자 목록(9절) 밖의 시스템 결정은 DB가 거부한다 | DB-42 |
| 6 | 공고는 게시할 때의 코퍼스 판에 고정된다 | 문서는 추가만 하고, 검색은 '처음 들어온 판 ≤ 공고의 판'인 청크만 본다 | DB-23, R11 |
| 7 | 평가에 쓰지 않는 칸은 평가 뷰에 나오지 않는다 | 개정 번호, 기재 부족, 답변 출처·수정률, 감정 수치, 인적사항, 카드 기록, 기준선 근처, 감독 로그, 시험 표시(`is_test`), 에이전트 기록은 채점·보고서·순위 뷰에 없어야 한다(뷰 의존성 시험) | DB-64·DB-66, R5·R6 |
| 8 | 쌓기만 하는 표 | 사람·시스템 결정, 보고서, 순위 판, 코퍼스 판, 지원서 개정, 날짜 넘김 기록, 삭제 기록은 UPDATE·DELETE를 거부한다 | DB-04, R10 |
| 9 | 스키마는 DB 단계(1단계)만 바꾼다 | 다른 단계에서 표·칸이 필요하면 멈추고 DB 단계(1단계)에 요청한다. migration은 올리기와 되돌리기를 모두 둔다 | DB-07·DB-08, R9 |
| 10 | 단일 회사 시험 판 | 회사(테넌트) 칸을 두지 않는다 | DB-09 |

환경: `pgvector/pgvector:pg17`, Python 3.12, psycopg3, Alembic(`sql/NNNN_*.sql` + `NNNN_down.sql`). 임베딩 bge-m3 1024차원, HNSW 코사인(m 16, ef_construction 64). BM25는 검색 코드가 계산하고 DB에는 순위와 RRF 값만 저장한다(DB-10~12).

## 2. 전체 관계

```
products ──< company_docs ──< doc_chunks ──< chunk_versions >── corpus_versions
    │              ▲ run_id                                         ▲ corpus_version(게시 때 고정)
    │          doc_runs ──< staffing_requests ──< job_postings >────┘
    │              └──< doc_run_tool_calls        │   └──< posting_headcounts
    └───────────────────────────────────────────> │   └──< test_clock_advances
                                                  │
applicant_accounts ──< applicant_oauth_identities │
    │   └──< application_drafts ──< resume_files ──< resume_extract_runs
    │              │ application_id
candidates ──< applications >─────────────────────┘
                   ├──< application_revisions · resumes(+ 하위 9표) · applicant_consents
                   ├──< screening_* (1차) ──< screening_decisions
                   ├──< coding_session ──< coding_attempt ──< coding_submission ──< coding_grading_jobs
                   │        └── coding_result(출제 이유)
                   ├──< interview_session ──< interview_turn ──< interview_eval · interview_evidence · interview_card_hits
                   ├──< proctor_events · exam_heartbeat · device_check
                   ├──< final_report ──< final_report_ref      ──< final_decisions
                   ├──< llm_ranking(공고 단위 llm_ranking_run)
                   └──< applicant_notice · notifications · inquiries
admin_accounts: 결정·확정·게시·문서 확인·날짜 넘김의 행위자가 가리킨다
```

- 모든 단계 기록은 지원 건(`applications.application_id`)에 이어진다(DB-06).
- D가 만드는 행은 공고(`job_postings`)까지만 닿는다. D가 쓰는 DB 역할은 지원자·이력서·평가 표에 권한이 없다.
- 개인정보는 `candidate_pii`에만 있다. 평가·검색이 읽는 표에는 없다(DB-61).

## 3. 공고의 날짜 7개

접수 마감을 T로 둔다. 담당자가 넣는 것은 `apply_until` 하나이고 나머지는 코드가 설정 간격으로 채운다(N66). 시험 판은 전형 마감·발표일을 고칠 수 없다(`close_editable`·`announce_editable` = false).

| 칸 | 값 | 이 시각에 일어나는 일 | 행위자 | 0036에 |
|---|---|---|---|---|
| `apply_until` | T (담당자 입력) | 새 지원 마감 | — | 있음 |
| `edit_until` | T + 6일 | 지원서 수정 마감. 이후 저장은 `RESUME_EDIT_CLOSED` | — | 새 칸 |
| `screen_start_at` | T + 7일 | 1차 평가 일괄 시작 | 예약 신호 → S0 | 새 칸 |
| `screen_due_at` | T + 14일 | 1차 확정. 마지막 결정으로 상태 확정, 합격 외(보류·미결정)는 불합격. 불합격 안내 | `system:screen_expired` · `system:auto_notice` | 새 칸 |
| `exam_from` | T + 14일 | 응시 안내 자동 발송, 응시 기간 시작 | `system:auto_invite` | 있음 |
| (보관 기한) | T + 17일 | 1차 불합격자·1차 전 철회자 자료 삭제 | `system:retention` | `retain_until` |
| `close_at` | T + 35일 | 전형 마감. 미응시는 불참. 순위 확정 뒤 최종 결정이 열린다 | 예약 신호 → 코드 노드 | 있음 |
| (보관 기한) | T + 38일 | 불참자 자료 삭제(전형 마감 + 3일) | `system:retention` | `retain_until` |
| `announce_at` | T + 42일 | 발표일. 최종 확정. 보류·미결정은 불합격 | `system:final_expired` | 새 칸 |
| (안내) | T + 43일 | 최종 합격·불합격 안내(사이트 알림 + 이메일). 보관 기한을 여기서부터 센다 | `system:auto_notice` | `applicant_notice` |
| (보관 기한) | T + 46일 | 최종 불합격자 자료 삭제(안내 + 3일). 합격자는 안내 + 365일 | `system:retention` | `retain_until` |

- DB 검사 `POSTING_DATES_ORDER`: apply_until < edit_until < screen_start_at ≤ screen_due_at ≤ exam_from < close_at ≤ announce_at.
- 게시한 공고의 날짜는 바꿀 수 없다. 예외는 시험 모드의 "다음 날짜로 넘기기" 하나다(DB-52, N84). 넘기면 남은 날짜 전부를 간격을 유지한 채 앞당기고 `test_clock_advances`에 기록한다.
- 예약 작업(Celery beat + Redis, N75)은 신호만 보내고 상태 변경은 코드 노드가 한다. 작업마다 대상을 고르는 뷰가 있다(DB-72).

## 4. 이전 스키마 (migration 0036) — 표 90개, 칸 767개 · 이름과 칸의 본보기

표기: **PK** 기본 키, `→표.칸` FK, `NN` NOT NULL. 설명이 비어 있는 표는 0036에 설명이 없는 것이다. 6절에서 바뀌는 표는 제목에 ※를 붙였다. 설명에 적힌 migration 번호(0032 등)는 이전 구현의 번호이니 무시한다. 0절의 「만들지 않는 것」은 여기 있어도 만들지 않는다.

### 4.1 공고·기준 (15개)

#### `algo_type`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `key` | text | **PK** |  |
| `name` | text | NN |  |
| `aliases` | text[] | NN |  |

#### `exam_window_log`

응시 기간 끝(close_at) 연장 기록 (0035, append-only). 단축·삭제는 없다

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `log_id` | bigint | **PK** |  |
| `posting_code` | text | →`job_postings.posting_code` NN |  |
| `old_close_at` | timestamptz | NN |  |
| `new_close_at` | timestamptz | NN |  |
| `changed_by` | text | NN |  |
| `reason` | text | NN |  |
| `at` | timestamptz | NN |  |
| `txid` | bigint | NN |  |

#### `gate_coding_by_grade`

코딩 3번 추천 기준(D17, 11-11 14:1x 등급별). hiring_policy와 같은 정책 값, 등급마다 1행

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `grade` | text | **PK** |  |
| `min_q3` | numeric(5,2) | NN |  |
| `note` | text |  |  |

#### `grade_allowed_type`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `version` | integer | **PK** |  |
| `grade` | text | **PK** |  |
| `algo_key` | text | **PK** →`algo_type.key` |  |

#### `hiring_policy` ※

기간·기준 값 한 곳 (단일 회사 1행). 보관 3일은 채용절차법 확인 전 값

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `id` | smallint | **PK** |  |
| `invite_days` | smallint | NN |  |
| `device_tries` | smallint | NN |  |
| `notice_days` | smallint | NN |  |
| `hold_days` | smallint | NN |  |
| `retain_days` | smallint | NN | 불합격·불참 보관 일수. 3일 확정 (계정주 11-11 B1) |
| `gate_tech` | numeric(5,2) | NN |  |
| `preliminary_top` | smallint | NN |  |
| `updated_by` | text |  |  |
| `updated_at` | timestamptz | NN |  |
| `fill_score_min` | numeric(5,2) | NN |  |
| `expected_minutes` | smallint | NN | 마지막 시작 시각 계산용 예상 소요(코딩 + 화상, 분). 잠정 150 (0035). 확정되면 값과 expected_minutes_note 를 바꾼다 |
| `expected_minutes_note` | text | NN |  |

#### `job_descriptions` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `posting_code` | text | **PK** →`job_postings.posting_code` |  |
| `version` | integer | **PK** |  |
| `body` | text | NN |  |
| `is_active` | boolean | NN |  |
| `updated_at` | timestamptz | NN |  |

#### `job_families`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `code` | text | **PK** |  |
| `name` | text | NN |  |

#### `job_postings` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `posting_code` | text | **PK** |  |
| `job_family` | text | →`job_families.code` NN |  |
| `title` | text | NN |  |
| `career_level` | text | NN |  |
| `min_relevant_months` | integer | NN |  |
| `max_relevant_months` | integer |  |  |
| `required_langs` | text[] | NN |  |
| `status` | text | NN |  |
| `opens_at` | date |  |  |
| `closes_at` | date |  |  |
| `topic` | text |  |  |
| `hrq_doc` | text |  |  |
| `headcount` | smallint |  |  |
| `headcount_note` | text |  |  |
| `apply_until` | timestamptz |  |  |
| `close_at` | timestamptz |  | 선택: 미리 정한 전형 마감 (없으면 담당관이 closed_at으로 닫음) |
| `closed_at` | timestamptz |  | 공고 종료 = 담당관이 직접 닫음 (계정주 11-11 A5). 넣은 뒤 고치지 않음. 마감 = least(close_at, closed_at) |
| `closed_by` | text |  |  |
| `close_reason` | text |  |  |
| `exam_from` | timestamptz |  | 응시 기간 시작 (0035). 있으면 지원 건 기한 = min(close_at, 재량 마감)이고 발송 + invite_days 는 쓰지 않는다. 링크는 now ≥ exam_from 일 때만 시작할 수 있다 |
| `source` | text | NN | 공고를 만든 경로 (0035). create_posting() 한 함수만 쓴다: manual = 관리자 화면, doc_agent = 문서 편입 에이전트 |

#### `posting_skills`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `posting_code` | text | **PK** →`job_postings.posting_code` |  |
| `skill_id` | integer | **PK** →`skills.skill_id` |  |
| `kind` | text | NN |  |

#### `rubrics`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `rubric_id` | text | **PK** |  |
| `version` | integer | **PK** |  |
| `stage` | text | NN |  |
| `body` | jsonb | NN |  |

#### `schedule_changes`

사용 안 함 (11-11). schedules 변경 이력

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `change_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `kind` | text | NN |  |
| `action` | text | NN |  |
| `old_starts_at` | timestamptz |  |  |
| `new_starts_at` | timestamptz |  |  |
| `changed_by` | text | NN |  |
| `changed_at` | timestamptz | NN |  |

#### `schedules`

사용 안 함 (11-11 계정주: 코딩 → 화상 한 접속, 날짜 지정 없음). 0017·0018 기록 보관용으로만 남김

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `application_id` | bigint | **PK** →`applications.application_id` |  |
| `kind` | text | **PK** |  |
| `starts_at` | timestamptz | NN |  |
| `entered_by` | text | NN |  |
| `updated_at` | timestamptz | NN |  |

#### `skill_aliases`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `alias` | text | **PK** |  |
| `skill_id` | integer | →`skills.skill_id` NN |  |

#### `skill_field_map`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `field_raw` | text | **PK** |  |
| `field_std` | text | NN |  |

#### `skills`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `skill_id` | integer | **PK** |  |
| `name` | text | NN |  |
| `category` | text | NN |  |
| `subcategory` | text |  |  |
| `is_coding_lang` | boolean | NN |  |

### 4.2 지원자·이력서 (15개)

#### `applications` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `application_id` | bigint | **PK** |  |
| `candidate_id` | bigint | →`candidates.candidate_id` NN |  |
| `posting_code` | text | →`job_postings.posting_code` NN |  |
| `status` | text | NN |  |
| `as_of` | date | NN |  |
| `submitted_at` | timestamptz | NN |  |
| `retain_until` | timestamptz |  |  |

#### `candidate_pii` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `candidate_id` | bigint | **PK** →`candidates.candidate_id` |  |
| `name` | text | NN |  |
| `gender` | text |  |  |
| `birth_date` | date |  |  |
| `phone` | text |  |  |
| `email` | text |  |  |
| `address` | text |  |  |
| `github_url` | text |  |  |
| `purge_after` | date |  |  |

#### `candidates`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `candidate_id` | bigint | **PK** |  |
| `candidate_code` | text | NN |  |
| `created_at` | timestamptz | NN |  |

#### `handoff`

1차 합격자의 화상 1·2번 입력 (0032). 합격 전 지원 건은 넣을 수 없다(HANDOFF_BEFORE_PASS)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `application_id` | bigint | **PK** →`applications.application_id` |  |
| `check_in_list` | jsonb | NN |  |
| `weak_value` | text |  |  |
| `weak_basis` | text |  |  |
| `coverage` | jsonb | NN |  |
| `hyde_doc` | text |  |  |
| `is_synthetic` | boolean | NN |  |
| `llm_model` | text |  |  |
| `prompt_version` | text |  |  |
| `flags` | text[] | NN |  |
| `created_at` | timestamptz | NN |  |
| `updated_at` | timestamptz | NN |  |

#### `resume_awards`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `resume_id` | bigint | **PK** →`resumes.resume_id` |  |
| `ord` | smallint | **PK** |  |
| `award_ym` | date |  |  |
| `name` | text | NN |  |
| `issuer` | text |  |  |
| `description` | text |  |  |

#### `resume_careers`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `resume_id` | bigint | **PK** →`resumes.resume_id` |  |
| `ord` | smallint | **PK** |  |
| `company` | text | NN |  |
| `role` | text |  |  |
| `start_ym` | date | NN |  |
| `end_ym` | date |  |  |
| `months` | integer | NN |  |
| `summary_line` | text |  |  |
| `duty_detail` | text |  |  |
| `is_relevant` | boolean |  |  |

#### `resume_certs`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `resume_id` | bigint | **PK** →`resumes.resume_id` |  |
| `ord` | smallint | **PK** |  |
| `acquired_ym` | date |  |  |
| `name` | text | NN |  |
| `issuer` | text |  |  |

#### `resume_educations`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `resume_id` | bigint | **PK** →`resumes.resume_id` |  |
| `ord` | smallint | **PK** |  |
| `start_ym` | date |  |  |
| `end_ym` | date |  |  |
| `school` | text | NN |  |
| `major` | text |  |  |
| `gpa` | numeric(3,2) |  |  |
| `gpa_scale` | numeric(3,1) |  |  |
| `status` | text |  |  |

#### `resume_essays`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `resume_id` | bigint | **PK** →`resumes.resume_id` |  |
| `item` | text | **PK** |  |
| `body` | text | NN |  |

#### `resume_projects`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `resume_id` | bigint | **PK** →`resumes.resume_id` |  |
| `ord` | smallint | **PK** |  |
| `title` | text | NN |  |
| `url` | text |  |  |
| `start_date` | date |  |  |
| `end_date` | date |  |  |
| `team_size` | smallint |  |  |
| `motivation` | text |  |  |
| `env_raw` | text |  |  |
| `role` | text |  |  |
| `process_result` | text |  |  |
| `reflection` | text |  |  |

#### `resume_skill_items`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `resume_skill_id` | bigint | **PK** →`resume_skills.resume_skill_id` |  |
| `token_raw` | text | **PK** |  |
| `skill_id` | integer | →`skills.skill_id` |  |

#### `resume_skills`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `resume_skill_id` | bigint | **PK** |  |
| `resume_id` | bigint | →`resumes.resume_id` NN |  |
| `ord` | smallint | NN |  |
| `field_raw` | text | NN |  |
| `skill_text_raw` | text | NN |  |
| `description` | text |  |  |
| `is_empty` | boolean | NN |  |

#### `resume_text_units`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `unit_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `source_field` | text | NN |  |
| `source_ord` | smallint | NN |  |
| `phase` | text | NN |  |
| `original` | text | NN |  |
| `char_len` | integer |  |  |
| `summary` | text |  |  |
| `summary_model` | text |  |  |
| `summary_prompt_ver` | text |  |  |
| `embedding` | vector(1024) |  |  |
| `embed_model` | text |  |  |
| `created_at` | timestamptz | NN |  |

#### `resume_trainings`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `resume_id` | bigint | **PK** →`resumes.resume_id` |  |
| `ord` | smallint | **PK** |  |
| `start_ym` | date |  |  |
| `end_ym` | date |  |  |
| `institution` | text |  |  |
| `course` | text | NN |  |
| `detail` | text |  |  |

#### `resumes` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `resume_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `form_version` | text | NN |  |
| `file_name` | text |  |  |
| `file_sha256` | text |  |  |
| `headline` | text |  |  |
| `extracted` | jsonb | NN |  |
| `loaded_at` | timestamptz | NN |  |
| `updated_at` | timestamptz |  | 지원자가 지원서를 고친 시각 (0034). 이 칸을 바꾸는 갱신만 마감 검사(RESUME_EDIT_CLOSED)를 받는다 — 시스템의 적재·요약 갱신은 이 칸을 건드리지 않는다 |

### 4.3 회사 문서·검색 (6개)

#### `chunk_versions`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `corpus_version` | text | **PK** →`corpus_versions.corpus_version` |  |
| `chunk_id` | text | **PK** |  |
| `doc_id` | text | NN |  |
| `doc_type` | text | NN |  |
| `tier` | smallint |  |  |
| `stages` | text[] | NN |  |
| `disclosure` | text |  |  |
| `sec` | text |  |  |
| `heading` | text |  |  |
| `chunk_text` | text | NN |  |

#### `company_docs` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `doc_id` | text | **PK** |  |
| `doc_type` | text | NN |  |
| `title` | text | NN |  |
| `tier` | smallint | NN |  |
| `topic` | text | NN |  |
| `disclosure` | text | NN |  |
| `status` | text |  |  |
| `stages` | text[] | NN |  |
| `source_file` | text | NN |  |
| `raw_text` | text | NN |  |
| `meta` | jsonb | NN |  |
| `version` | integer | NN |  |
| `is_active` | boolean | NN |  |
| `updated_at` | timestamptz | NN |  |
| `paired_doc` | text | →`company_docs.doc_id` |  |

#### `corpus_versions` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `corpus_version` | text | **PK** |  |
| `is_active` | boolean | NN |  |
| `loaded_at` | timestamptz | NN |  |
| `chunk_count` | integer | NN |  |
| `note` | text |  |  |

#### `doc_chunks` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `chunk_id` | text | **PK** |  |
| `doc_id` | text | →`company_docs.doc_id` NN |  |
| `ord` | smallint | NN |  |
| `sec` | text | NN |  |
| `heading` | text | NN |  |
| `topic` | text | NN |  |
| `dept` | text[] | NN |  |
| `level` | text[] | NN |  |
| `ct_band` | text | NN |  |
| `related` | text[] | NN |  |
| `forbid` | text[] | NN |  |
| `chunk_text` | text | NN |  |
| `embed_text` | text | NN |  |
| `embedding` | vector(1024) |  |  |
| `embed_model` | text |  |  |
| `algo` | text | →`algo_type.key` |  |

#### `prompt_contexts`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `key` | text | **PK** |  |
| `version` | integer | **PK** |  |
| `body` | text | NN |  |
| `is_active` | boolean | NN |  |
| `updated_at` | timestamptz | NN |  |

#### `retrieval_pairs`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `query_kind` | text | **PK** |  |
| `source_fields` | text[] | NN |  |
| `target_doc_types` | text[] | NN |  |
| `target_tiers` | smallint[] | NN |  |
| `target_stage` | text | NN |  |
| `target_secs` | text[] |  |  |
| `filter_by` | text[] | NN |  |
| `method` | text | NN |  |
| `top_k` | smallint | NN |  |
| `phase` | text | NN |  |
| `status` | text | NN |  |
| `target_doc_ids` | text[] |  |  |
| `exclude_secs` | text[] |  |  |

### 4.4 1차 서류 평가 (7개)

#### `resume_evidence`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `evidence_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `query_kind` | text | →`retrieval_pairs.query_kind` NN |  |
| `unit_ids` | bigint[] | NN |  |
| `hyde_text` | text |  |  |
| `chunk_id` | text | →`chunk_versions.chunk_id` |  |
| `rank` | smallint |  |  |
| `rrf_score` | real |  |  |
| `bm25_rank` | smallint |  |  |
| `vec_rank` | smallint |  |  |
| `created_at` | timestamptz | NN |  |
| `rerank_score` | real |  |  |
| `notes` | text[] | NN |  |
| `corpus_version` | text | →`chunk_versions.corpus_version` |  |

#### `resume_similarity`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `application_id` | bigint | **PK** →`applications.application_id` |  |
| `query_kind` | text | **PK** →`retrieval_pairs.query_kind` |  |
| `unit_id` | bigint | **PK** →`resume_text_units.unit_id` |  |
| `source_field` | text | NN |  |
| `source_ord` | smallint | NN |  |
| `chunk_id` | text | **PK** →`chunk_versions.chunk_id` |  |
| `bm25_rank` | smallint |  |  |
| `vec_rank` | smallint |  |  |
| `dense_mode` | text | NN |  |
| `rerank_score` | real |  |  |
| `created_at` | timestamptz | NN |  |
| `rrf_score` | real |  |  |
| `corpus_version` | text | →`chunk_versions.corpus_version` |  |

#### `screening_dept_matches`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `evaluation_id` | bigint | **PK** →`screening_evaluations.evaluation_id` |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `dept` | text | **PK** |  |
| `hits` | smallint | NN |  |
| `best_rank` | smallint | NN |  |
| `best_rerank` | real |  |  |
| `docs` | text[] | NN |  |
| `source` | text | **PK** |  |

#### `screening_evaluations`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `evaluation_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `rubric_id` | text | →`rubrics.rubric_id` NN |  |
| `rubric_version` | integer | →`rubrics.version` NN |  |
| `rationale` | text |  |  |
| `evidence_ids` | bigint[] | NN |  |
| `llm_model` | text | NN |  |
| `prompt_version` | text | NN |  |
| `verify_status` | text | NN |  |
| `created_at` | timestamptz | NN |  |
| `opinion` | jsonb | NN |  |
| `issues` | text[] | NN |  |
| `dept_opinion` | text |  |  |
| `conclusion` | text |  |  |
| `conclusion_reason` | text |  |  |

#### `screening_filters` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `application_id` | bigint | **PK** →`applications.application_id` |  |
| `rule` | text | **PK** |  |
| `passed` | boolean |  |  |
| `detail` | jsonb | NN |  |
| `checked_at` | timestamptz | NN |  |
| `note` | text |  | 면접 담당자용 비고 (11-09): 필수 요건 없음(언어) / 공고 경력 범위와 다름 / 면접관 확인(미판정 경력). 통과면 NULL |

#### `screening_labels`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `evaluation_id` | bigint | **PK** →`screening_evaluations.evaluation_id` |  |
| `requirement_id` | text | **PK** |  |
| `kind` | text | NN |  |
| `requirement` | text | NN |  |
| `label` | text | NN |  |
| `candidate_quote` | text |  |  |
| `source_field` | text |  |  |
| `chunk_id` | text | →`chunk_versions.chunk_id` |  |
| `reason` | text | NN |  |
| `corpus_version` | text | →`chunk_versions.corpus_version` |  |

#### `screening_similarity_opinions`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `evaluation_id` | bigint | **PK** →`screening_evaluations.evaluation_id` |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `chunk_id` | text | **PK** →`chunk_versions.chunk_id` |  |
| `item` | text | **PK** |  |
| `opinion` | text | NN |  |
| `corpus_version` | text | →`chunk_versions.corpus_version` |  |

### 4.5 결정·상태·안내 (7개)

#### `applicant_notice` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `notice_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `kind` | text | NN |  |
| `stage` | text | NN |  |
| `sent_by` | text | NN |  |
| `sent_at` | timestamptz | NN |  |

#### `coding_invite` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `invite_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `sent_by` | text | NN |  |
| `sent_at` | timestamptz | NN |  |
| `expires_at` | timestamptz | NN |  |
| `token_hash` | text | NN |  |
| `used_at` | timestamptz |  |  |
| `revoked_at` | timestamptz |  | 사용 안 함 (0031: 재발송 없음, 지원 건당 1회). 현장 응시는 같은 링크로 |

#### `device_check`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `invite_id` | bigint | **PK** →`coding_invite.invite_id` |  |
| `try_no` | smallint | **PK** |  |
| `ok` | boolean | NN |  |
| `detail` | jsonb | NN |  |
| `checked_at` | timestamptz | NN |  |
| `phase` | text | NN | 점검한 곳 (코딩 시작 전·화상 S2 직전). 회차는 링크 단위로 합산(최대 device_tries) |

#### `exam_heartbeat`

응시 중 접속 신호의 마지막 시각 (0036). 화면이 exam.heartbeat_seconds 마다 보낸다(같은 키 upsert). 끊김·기간 뒤 추가 시간 판정에만 쓴다 — 점수·순위·상태 전이와 무관

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `application_id` | bigint | **PK** →`applications.application_id` |  |
| `phase` | text | NN |  |
| `last_seen_at` | timestamptz | NN |  |

#### `final_decisions` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `decision_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `decision` | text | NN |  |
| `decided_by` | text | NN |  |
| `decided_at` | timestamptz | NN |  |
| `interview_session_id` | bigint | →`interview_session.session_id` |  |
| `coding_session_id` | bigint | →`coding_session.session_id` |  |
| `reason` | text |  |  |
| `report_id` | bigint | →`final_report.report_id` |  |
| `rank_at_decision` | smallint |  |  |
| `preliminary_at_decision` | boolean |  |  |
| `preliminary_reason_at_decision` | jsonb |  |  |

#### `screening_decisions` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `decision_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `decision` | text | NN |  |
| `decided_by` | text | NN |  |
| `decided_at` | timestamptz | NN |  |
| `evaluation_id` | bigint | →`screening_evaluations.evaluation_id` |  |
| `reason` | text |  |  |

#### `status_transitions` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `from_status` | text | **PK** |  |
| `to_status` | text | **PK** |  |
| `note` | text | NN |  |

### 4.6 코딩 테스트 (8개)

#### `coding_attempt`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `attempt_id` | bigint | **PK** |  |
| `session_id` | bigint | →`coding_session.session_id` NN |  |
| `slot` | smallint | NN |  |
| `problem_id` | text | →`coding_problem.problem_id` NN |  |
| `version` | integer | →`coding_problem.version` NN |  |
| `language` | text |  |  |
| `assigned_reason` | text |  |  |
| `started_at` | timestamptz |  |  |
| `ended_at` | timestamptz |  |  |

#### `coding_case`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `problem_id` | text | **PK** →`coding_problem.problem_id` |  |
| `version` | integer | **PK** →`coding_problem.version` |  |
| `case_no` | integer | **PK** |  |
| `size_group` | smallint | NN |  |
| `input` | text | NN |  |
| `expected` | text | NN |  |
| `is_sample` | boolean | NN |  |
| `in_grading_set` | boolean | NN |  |
| `kills` | text[] | NN |  |

#### `coding_problem`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `problem_id` | text | **PK** |  |
| `version` | integer | **PK** |  |
| `slot` | smallint | NN |  |
| `grade` | text |  |  |
| `type` | text | →`algo_type.key` NN |  |
| `mode` | text | NN |  |
| `origin` | text | NN |  |
| `status` | text | NN |  |
| `statement` | text | NN |  |
| `answer_java` | text |  |  |
| `answer_python` | text |  |  |
| `brute_force` | text |  |  |
| `generator` | text |  |  |
| `checker` | text |  |  |
| `seed` | bigint |  |  |
| `java_call` | text |  |  |
| `java_sig` | text |  |  |
| `time_limit_ms` | jsonb | NN |  |
| `prompt_version` | text |  |  |
| `source_doc_ids` | text[] | NN |  |
| `rewrite_count` | smallint | NN |  |
| `validated_at` | timestamptz |  |  |
| `approved_by` | text |  |  |
| `approved_at` | timestamptz |  |  |
| `created_at` | timestamptz | NN |  |

#### `coding_result` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `session_id` | bigint | **PK** →`coding_session.session_id` |  |
| `q1_partial` | numeric(5,2) |  |  |
| `q2_partial` | numeric(5,2) |  |  |
| `q3_base_grade` | text |  |  |
| `q3_grade` | text |  |  |
| `upgrade_reason` | jsonb |  |  |
| `q3_partial` | numeric(5,2) |  |  |
| `q3_scaled` | numeric(5,2) |  |  |
| `score_table_version` | text |  |  |
| `fallback_flags` | text[] | NN |  |
| `related_doc_ids` | text[] | NN |  |
| `s1_llm_calls` | smallint |  |  |
| `hyde_variant` | text |  |  |
| `critic_ran` | boolean |  |  |
| `critic_reason` | text |  |  |
| `critic_overlap_types` | text[] |  |  |
| `critic_wrong_types` | text[] |  |  |
| `unit_code_gap_types` | text[] |  |  |
| `critic_compare` | jsonb |  |  |
| `no_doc_evidence` | boolean | NN |  |
| `weakness_summary` | jsonb |  |  |
| `interview_band` | text |  |  |
| `s1_trace` | jsonb |  |  |
| `created_at` | timestamptz | NN |  |
| `band_source` | text |  |  |
| `band_score` | numeric(5,2) |  |  |
| `band_items` | jsonb |  |  |
| `band_reason` | text |  |  |
| `rule_band` | text |  |  |
| `band_model` | text |  |  |
| `band_prompt_version` | text |  |  |
| `nli_check` | jsonb |  |  |

#### `coding_review`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `review_id` | bigint | **PK** |  |
| `attempt_id` | bigint | →`coding_attempt.attempt_id` NN |  |
| `rubric_opinions` | jsonb | NN |  |
| `summary` | jsonb |  |  |
| `quality_eval` | jsonb |  |  |
| `explain_opinion` | text |  |  |
| `q3_status` | text |  |  |
| `llm_model` | text |  |  |
| `prompt_version` | text |  |  |
| `created_at` | timestamptz | NN |  |

#### `coding_session`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `session_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `graph_thread_id` | text |  |  |
| `graph_version` | text |  |  |
| `started_at` | timestamptz |  |  |
| `ended_at` | timestamptz |  |  |
| `error_at` | timestamptz |  | 코딩 중 서버 오류로 끊긴 시각 (0035). 담당관 화면 표시용, 상태 전이·점수와 무관 |
| `error_note` | text |  |  |

#### `coding_submission` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `submission_id` | bigint | **PK** |  |
| `attempt_id` | bigint | →`coding_attempt.attempt_id` NN |  |
| `submitted_at` | timestamptz | NN |  |
| `language` | text | NN |  |
| `code` | text | NN |  |
| `note` | text |  |  |
| `note_suspect` | boolean | NN |  |
| `case_verdicts` | jsonb | NN |  |
| `group_scores` | jsonb | NN |  |
| `partial_score` | numeric(5,2) |  |  |

#### `coding_wrong_code`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `problem_id` | text | **PK** →`coding_problem.problem_id` |  |
| `version` | integer | **PK** →`coding_problem.version` |  |
| `wrong_id` | text | **PK** |  |
| `kind` | text |  |  |
| `language` | text | NN |  |
| `code` | text | NN |  |

### 4.7 화상 면접 (7개)

#### `interview_context_eval`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `session_id` | bigint | **PK** →`interview_turn.session_id` |  |
| `item` | smallint | **PK** →`interview_turn.item` |  |
| `model` | text | **PK** |  |
| `score` | real |  |  |
| `weak_claims` | jsonb |  |  |
| `created_at` | timestamptz | NN |  |

#### `interview_eval`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `session_id` | bigint | **PK** →`interview_turn.session_id` |  |
| `item` | smallint | **PK** →`interview_turn.item` |  |
| `scores` | jsonb |  |  |
| `total` | numeric(5,2) |  |  |
| `parse_error` | boolean | NN |  |
| `strength` | text |  |  |
| `weakness` | text |  |  |
| `comment` | text |  |  |
| `good_quote` | text |  |  |
| `good_quote_valid` | boolean |  |  |
| `card_signal_met` | boolean |  |  |
| `card_signal_quote` | text |  |  |
| `card_signal_reason` | text |  |  |
| `ce_answer_relevance` | real |  |  |
| `opinion` | text |  |  |
| `consistency` | text |  |  |
| `follow_check` | text |  |  |
| `evidence_quotes` | jsonb |  |  |
| `eval_model` | text |  |  |
| `eval_prompt_version` | text |  |  |

#### `interview_evidence`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `session_id` | bigint | **PK** →`interview_turn.session_id` |  |
| `item` | smallint | **PK** →`interview_turn.item` |  |
| `role` | text | **PK** |  |
| `corpus_version` | text | →`chunk_versions.corpus_version` NN |  |
| `chunk_id` | text | **PK** →`chunk_versions.chunk_id` |  |
| `ord` | smallint | NN |  |

#### `interview_llm_call` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `call_id` | bigint | **PK** |  |
| `session_id` | bigint | →`interview_session.session_id` NN |  |
| `item` | smallint |  |  |
| `provider` | text | NN |  |
| `model` | text | NN |  |
| `min_tier` | smallint | NN |  |
| `purpose` | text | NN |  |
| `input_tokens` | integer |  |  |
| `output_tokens` | integer |  |  |
| `latency_ms` | integer |  |  |
| `retries` | smallint | NN |  |
| `fail_reason` | text |  |  |
| `created_at` | timestamptz | NN |  |

#### `interview_result`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `session_id` | bigint | **PK** →`interview_session.session_id` |  |
| `tech_score` | numeric(5,2) |  |  |
| `tech_base` | numeric(6,2) |  |  |
| `card_bonus` | numeric(6,2) | NN |  |
| `ref_sum` | numeric(8,2) |  |  |
| `score_rows` | jsonb |  |  |
| `tech_score_v1` | numeric(5,2) |  |  |
| `report` | jsonb |  |  |
| `recommendation` | text |  |  |
| `final_route` | text |  |  |
| `report_model` | text |  |  |
| `report_prompt_version` | text |  |  |
| `created_at` | timestamptz | NN |  |
| `provisional` | boolean | NN | 미평가 문항이 있어 기술 점수가 확정이 아님 → S3가 보류 (0033) |
| `provisional_reason` | text |  |  |

#### `interview_session` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `session_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `thread_id` | text |  |  |
| `graph_version` | text | NN |  |
| `corpus_version` | text | →`corpus_versions.corpus_version` NN |  |
| `start_band` | text | NN |  |
| `band_source` | text | NN |  |
| `topic_order` | text[] | NN |  |
| `consent_api` | boolean | NN |  |
| `q1_source` | text |  |  |
| `status` | text | NN |  |
| `settings` | jsonb | NN |  |
| `started_at` | timestamptz | NN |  |
| `ended_at` | timestamptz |  |  |
| `retain_until` | date |  | 사용 안 함 (0026): 보관 기한은 applications.retain_until |

#### `interview_turn` ※

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `session_id` | bigint | **PK** →`interview_turn.session_id` |  |
| `item` | smallint | **PK** |  |
| `kind` | text | NN |  |
| `track` | text | NN |  |
| `topic` | text |  |  |
| `band` | text |  |  |
| `band_wanted` | text |  |  |
| `depth` | smallint |  |  |
| `retry_of` | smallint | →`interview_turn.item` |  |
| `retry_reason` | text |  |  |
| `retry_mode` | text |  |  |
| `question` | text | NN |  |
| `answer` | text |  |  |
| `answer_status` | text |  |  |
| `min_tier` | smallint | NN |  |
| `jdc_id` | text |  |  |
| `card_ids` | text[] | NN |  |
| `fallback` | boolean | NN |  |
| `checks` | jsonb | NN |  |
| `meta` | jsonb | NN |  |
| `created_at` | timestamptz | NN |  |
| `supp_of` | smallint | →`interview_turn.item` | 보충 질문이 원래 문항으로 삼는 item (10문항에 세지 않음, 0033) |

### 4.8 종합 보고서·순위·감정 참고 (16개)

#### `affect_axis`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `key` | text | **PK** |  |
| `name` | text | NN |  |
| `ord` | smallint | NN |  |
| `active` | boolean | NN |  |
| `kind` | text | NN | emotion = DeepFace 7감정 원값 축, trait = 방사형 지표 5개(표정 기반 관찰값, 0031) |

#### `affect_note`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `note_id` | bigint | **PK** |  |
| `session_id` | bigint | →`interview_affect.session_id` NN |  |
| `item` | smallint | →`interview_affect.item` |  |
| `body` | text | NN |  |
| `model` | text |  |  |
| `prompt_version` | text |  |  |
| `created_at` | timestamptz | NN |  |

#### `final_report`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `report_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `interview_session_id` | bigint | →`interview_session.session_id` NN |  |
| `graph_version` | text | NN |  |
| `corpus_version` | text | →`corpus_versions.corpus_version` NN |  |
| `status` | text | NN |  |
| `checks` | jsonb | NN |  |
| `judge` | jsonb |  |  |
| `conclusion` | text |  |  |
| `conclusion_reason` | text |  |  |
| `auto_hold` | boolean | NN |  |
| `verify` | jsonb | NN |  |
| `flags` | jsonb | NN |  |
| `llm_provider` | text |  |  |
| `llm_model` | text |  |  |
| `prompt_version` | text |  |  |
| `judge_calls` | smallint | NN |  |
| `created_at` | timestamptz | NN |  |

#### `final_report_llm_call`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `call_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `node` | text | NN |  |
| `attempt` | smallint | NN |  |
| `provider` | text | NN |  |
| `model` | text | NN |  |
| `min_tier` | smallint | NN |  |
| `input_hash` | text |  |  |
| `input_tokens` | integer |  |  |
| `output_tokens` | integer |  |  |
| `latency_ms` | integer |  |  |
| `retries` | smallint | NN |  |
| `fail_reason` | text |  |  |
| `created_at` | timestamptz | NN |  |

#### `final_report_ref`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `report_id` | bigint | **PK** →`final_report.report_id` |  |
| `section` | text | **PK** |  |
| `ord` | smallint | **PK** |  |
| `n` | smallint | **PK** |  |
| `src` | text | NN |  |
| `ref_id` | text | NN |  |
| `quote` | text |  |  |
| `talent_id` | text |  |  |

#### `interview_affect`

감정 참고 수치. 채점·판정·AI 추천·judge 입력에 쓰지 않음(D12). 외부 API·MCP·LangSmith로 내보내지 않음

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `session_id` | bigint | **PK** →`interview_turn.session_id` |  |
| `item` | smallint | **PK** →`interview_turn.item` |  |
| `face_frames` | integer | NN |  |
| `face_found` | integer | NN |  |
| `voice_seconds` | real |  | 사용 안 함 (0031: 목소리 감정 제외) |
| `voice_unknown` | real |  | 사용 안 함 (0031) |
| `distance` | real |  | 사용 안 함 (0031: 얼굴↔목소리 거리 [대체됨] → 지표 z값, v_interview_affect_trait_z) |
| `top_axes` | text[] | NN | 사용 안 함 (0031) |
| `low_sample` | boolean | NN |  |

#### `interview_affect_pad`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `session_id` | bigint | **PK** →`interview_affect.session_id` |  |
| `item` | smallint | **PK** →`interview_affect.item` |  |
| `p` | real | NN |  |
| `a` | real | NN |  |
| `d` | real | NN |  |

#### `interview_affect_run`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `session_id` | bigint | **PK** →`interview_session.session_id` |  |
| `consent` | boolean | NN |  |
| `enabled` | boolean | NN |  |
| `status` | text | NN |  |
| `face_model` | text |  |  |
| `face_backend` | text |  |  |
| `voice_model` | text |  | 사용 안 함 (0031) |
| `mapping_version` | text |  |  |
| `agent_status` | text |  |  |
| `agent_model` | text |  |  |
| `agent_tool_calls` | smallint |  |  |
| `agent_llm_calls` | smallint |  |  |
| `fail_reason` | text |  |  |
| `created_at` | timestamptz | NN |  |
| `pad_map_version` | text | →`pad_map_version.version` |  |
| `trait_formula_version` | text | →`trait_formula_version.version` |  |

#### `interview_affect_trait`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `session_id` | bigint | **PK** →`interview_affect.session_id` |  |
| `item` | smallint | **PK** →`interview_affect.item` |  |
| `trait` | text | **PK** →`affect_axis.key` |  |
| `value` | real | NN |  |

#### `interview_affect_value`

감정 원값(DeepFace 얼굴 7감정). 0031부터 face 행만 받음. 채점·judge 입력 아님

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `session_id` | bigint | **PK** →`interview_affect.session_id` |  |
| `item` | smallint | **PK** →`interview_affect.item` |  |
| `modality` | text | **PK** |  |
| `axis` | text | **PK** →`affect_axis.key` |  |
| `value` | real | NN |  |

#### `llm_ranking`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `posting_code` | text | **PK** →`llm_ranking_run.posting_code` |  |
| `version` | integer | **PK** →`llm_ranking_run.version` |  |
| `application_id` | bigint | **PK** →`applications.application_id` |  |
| `position` | smallint | NN |  |
| `source` | text | NN |  |

#### `llm_ranking_run`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `posting_code` | text | **PK** →`job_postings.posting_code` |  |
| `version` | integer | **PK** |  |
| `phase` | text | NN |  |
| `application_id` | bigint | →`applications.application_id` |  |
| `comparisons` | smallint | NN |  |
| `model` | text |  |  |
| `created_at` | timestamptz | NN |  |

#### `pad_map`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `version` | text | **PK** →`pad_map_version.version` |  |
| `emotion` | text | **PK** →`affect_axis.key` |  |
| `p` | real | NN |  |
| `a` | real | NN |  |
| `d` | real | NN |  |

#### `pad_map_version`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `version` | text | **PK** |  |
| `source` | text | NN |  |
| `note` | text |  |  |
| `created_at` | timestamptz | NN |  |

#### `rank_comparison`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `comparison_id` | bigint | **PK** |  |
| `posting_code` | text | →`job_postings.posting_code` NN |  |
| `app_a` | bigint | →`applications.application_id` NN |  |
| `app_b` | bigint | →`applications.application_id` NN |  |
| `asked_order` | text | NN |  |
| `phase` | text | NN |  |
| `winner` | text |  |  |
| `reason` | text |  |  |
| `refs` | jsonb | NN |  |
| `provider` | text | NN |  |
| `model` | text | NN |  |
| `prompt_version` | text |  |  |
| `attempt` | smallint | NN |  |
| `fail_reason` | text |  |  |
| `created_at` | timestamptz | NN |  |

#### `trait_formula_version`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `version` | text | **PK** |  |
| `description` | text | NN |  |
| `created_at` | timestamptz | NN |  |

### 4.9 지원자 계정·문의·동의 (4개)

#### `applicant_accounts` ※

지원자 계정 (0034, E-01). 평문 비밀번호 없음. 후보(candidates)와 1:1로 묶어 같은 공고 중복 지원을 막는다 (D1-A)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `account_id` | bigint | **PK** |  |
| `email` | text | NN |  |
| `password_hash` | text | NN |  |
| `name` | text | NN |  |
| `phone` | text | NN |  |
| `candidate_id` | bigint | →`candidates.candidate_id` | 첫 지원 때 연결. 이후 지원은 같은 후보를 재사용 → UNIQUE(candidate_id, posting_code) |
| `created_at` | timestamptz | NN |  |
| `withdrawn_at` | timestamptz |  |  |
| `rejoin_blocked_until` | timestamptz |  |  |

#### `applicant_consents` ※

어떤 동의를 언제 했는지 기록·화면용 (0034). 같은 키로 덮어써 갱신한다. 동작을 가르는 판단(외부 전송 허용·표정 분석)은 세션 스냅샷 칸(interview_session.consent_api, interview_affect_run.consent)만 읽는다 — 세션 시작 때 이 표에서 한 번 복사한다 (계정주 11-13 읽는 곳 하나)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `application_id` | bigint | **PK** →`applications.application_id` |  |
| `kind` | text | **PK** |  |
| `agreed` | boolean | NN |  |
| `at` | timestamptz | NN |  |

#### `applicant_sessions`

지원자 로그인 세션 (0034). 토큰 원문은 저장하지 않는다

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `token_hash` | text | **PK** |  |
| `account_id` | bigint | →`applicant_accounts.account_id` NN |  |
| `created_at` | timestamptz | NN |  |
| `expires_at` | timestamptz | NN |  |

#### `inquiries`

지원자 문의 (0034). 끊긴 응시 건은 문의·회사 연락으로 회사가 처리한다(D3). 시스템에는 담당관 승인 단계가 없다

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `inquiry_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` |  |
| `kind` | text | NN |  |
| `body` | text | NN |  |
| `created_at` | timestamptz | NN |  |
| `answered_by` | text |  |  |
| `answered_at` | timestamptz |  |  |

### 4.10 시스템 (5개)

#### `alembic_version`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `version_num` | varchar(32) | **PK** |  |

#### `checkpoint_blobs`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `thread_id` | text | **PK** |  |
| `checkpoint_ns` | text | **PK** |  |
| `channel` | text | **PK** |  |
| `version` | text | **PK** |  |
| `type` | text | NN |  |
| `blob` | bytea |  |  |

#### `checkpoint_migrations`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `v` | integer | **PK** |  |

#### `checkpoint_writes`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `thread_id` | text | **PK** |  |
| `checkpoint_ns` | text | **PK** |  |
| `checkpoint_id` | text | **PK** |  |
| `task_id` | text | **PK** |  |
| `idx` | integer | **PK** |  |
| `channel` | text | NN |  |
| `type` | text |  |  |
| `blob` | bytea | NN |  |
| `task_path` | text | NN |  |

#### `checkpoints`

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `thread_id` | text | **PK** |  |
| `checkpoint_ns` | text | **PK** |  |
| `checkpoint_id` | text | **PK** |  |
| `parent_checkpoint_id` | text |  |  |
| `type` | text |  |  |
| `checkpoint` | jsonb | NN |  |
| `metadata` | jsonb | NN |  |

## 5. 새 표 17개 (목표 스키마 · 이름 제안)

| 묶음 | 표 | 한 줄 설명 | 결정 | 요구사항 |
|---|---|---|---|---|
| 계정 | `admin_accounts` | 관리자 사내 로그인 계정 | N31·N62·N78 | DB-45·DB-63 |
| 계정 | `applicant_oauth_identities` | 지원자 계정에 이어진 외부 로그인(Google) | N79 | DB-65 |
| 지원서 | `application_drafts` | 제출 전 지원서 | N1·N10·N33 | DB-60 |
| 지원서 | `resume_files` | 원본 PDF와 증명사진 | N1·N13·N14 | DB-60·DB-74 |
| 지원서 | `resume_extract_runs` | PDF 추출 1회의 감사 기록 | N1·N2 | DB-60·DB-81 |
| 지원서 | `application_revisions` | 제출·수정마다 정제 JSON 사본을 쌓는다 | N10 | DB-04·DB-60 |
| 공고·문서 편입 | `products` | 제품 코드 | N72 | DB-25 |
| 공고·문서 편입 | `doc_runs` | D 그래프 실행 한 건(문서 한 장) | N6·N24·N71 | DB-56·DB-26 |
| 공고·문서 편입 | `doc_run_tool_calls` | 문서 편입 에이전트의 도구 호출 기록(도구 19개) | N24 | DB-56 |
| 공고·문서 편입 | `staffing_requests` | 인력 요청(직무 한 줄이 한 행) | N25·N65 | DB-56 |
| 공고·문서 편입 | `posting_headcounts` | 공고 하나의 레벨별 인원 | N65 | DB-54 |
| 알림·기록 | `notifications` | 관리자 화면 알림 | N52 | DB-71 |
| 알림·기록 | `deletion_log` | 삭제 작업이 무엇을 지웠는지의 기록 | N55 | DB-74 |
| 알림·기록 | `test_clock_advances` | 시험 모드 '다음 날짜로 넘기기' 기록 | N84 | DB-57 |
| 코딩·화상 | `coding_grading_jobs` | 서버 채점 작업의 상태 | N68·N70 | 8.12 |
| 코딩·화상 | `interview_card_hits` | 기술 카드에 닿은 답변 기록 | N51 | DB 탭 10절 |
| 코딩·화상 | `proctor_events` | 응시 감독 로그(DeepFace로 되는 것만) | N57 | 8.12 |

### 5.1 `admin_accounts`

관리자 사내 로그인 계정. 결정·확정·게시·문서 확인의 행위자 칸이 이 계정을 가리킨다. 시험 판은 역할을 권한 검사에 쓰지 않는다(N62). 가입 화면이 없고 명령으로 미리 넣는다(N78). (결정 N31·N62·N78 · 요구사항 DB-45·DB-63)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `account_id` | bigint | **PK** |  |
| `login_id` | text | NN | UNIQUE. 사내 아이디 |
| `password_hash` | text | NN | 해시만 저장(argon2 또는 bcrypt). 평문 0건 |
| `name` | text | NN |  |
| `role` | text | NN | CHECK(hr/recruiter/member/super). 시험 판은 값만 두고 권한 검사에 쓰지 않는다 |
| `is_active` | boolean | NN | 기본 true. false면 로그인 거부 |
| `created_at` | timestamptz | NN |  |
| `last_login_at` | timestamptz | NULL |  |

규칙:

- login_id UNIQUE
- 행위자 칸(decided_by 등)에 빈 문자열·NULL을 넣으면 거부

### 5.2 `applicant_oauth_identities`

지원자 계정에 이어진 외부 로그인(Google). 토큰(access·refresh·id_token)은 저장하지 않는다. (결정 N79 · 요구사항 DB-65)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `identity_id` | bigint | **PK** |  |
| `account_id` | bigint | →`applicant_accounts.account_id` NN |  |
| `provider` | text | NN | CHECK(google). 버튼은 Google 하나 |
| `provider_sub` | text | NN | Google이 주는 사용자 고유 값(sub). 이메일이 아니라 이 값으로 사람을 가린다 |
| `linked_at` | timestamptz | NN |  |
| `last_login_at` | timestamptz | NULL |  |

규칙:

- UNIQUE(provider, provider_sub) — 같은 Google 계정을 두 지원자 계정에 잇지 못한다
- UNIQUE(account_id, provider)
- 토큰 칸을 두지 않는다(스키마 시험으로 확인)

### 5.3 `application_drafts`

제출 전 지원서. extracted = PDF 자동 추출 원값, form = 지원자가 고치는 값. 제출하면 application_id가 채워진다. (결정 N1·N10·N33 · 요구사항 DB-60)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `draft_id` | bigint | **PK** |  |
| `account_id` | bigint | →`applicant_accounts.account_id` NN |  |
| `posting_code` | text | →`job_postings.posting_code` NN |  |
| `status` | text | NN | CHECK(empty/extracting/needs_review/ready/submitted/abandoned) |
| `source` | text | NN | CHECK(pdf/form/fixture). fixture = 시험 지원자(N83) |
| `extracted` | jsonb | NULL | 추출 원값. 지원자가 고쳐도 바뀌지 않는다 |
| `form` | jsonb | NULL | 지원자가 보고 고치는 값. 제출 때 이 값이 확정값이 된다 |
| `issues` | jsonb | NULL | 검증 규칙 V1~V5의 오류·경고 목록(V3 경고 포함) |
| `application_id` | bigint | →`applications.application_id` NULL |  |
| `created_at` | timestamptz | NN |  |
| `updated_at` | timestamptz | NN |  |

규칙:

- UNIQUE(account_id, posting_code)
- DRAFT_POSTING_CLOSED: 접수 중이 아닌 공고의 초안 생성·제출 거부
- DRAFT_ACTIVE_APPLICATION: 진행 중인 지원이 있는 계정의 다른 공고 초안 거부

### 5.4 `resume_files`

원본 PDF와 증명사진. 파일은 저장소에 두고 DB에는 경로와 해시만 둔다. 삭제하면 파일을 지우고 deleted_at만 남긴다. (결정 N1·N13·N14 · 요구사항 DB-60·DB-74)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `file_id` | bigint | **PK** |  |
| `draft_id` | bigint | →`application_drafts.draft_id` NN |  |
| `kind` | text | NN | CHECK(resume_pdf/photo) |
| `storage_path` | text | NN | 저장소 경로. 주소에 지원자 이름을 넣지 않는다 |
| `sha256` | text | NN |  |
| `mime` | text | NN |  |
| `bytes` | bigint | NN |  |
| `pages` | smallint | NULL | PDF만. CHECK(≤ pdf_max_pages 50) |
| `parse_status` | text | NULL | CHECK(ok/ocr/failed) |
| `uploaded_at` | timestamptz | NN |  |
| `deleted_at` | timestamptz | NULL |  |

규칙:

- pages > 50이면 거부
- deleted_at이 채워진 행의 storage_path는 읽을 수 없다(파일 없음)

### 5.5 `resume_extract_runs`

PDF 추출 1회의 감사 기록. LLM에 무엇이 갔는지, 가림 검사로 막힌 적이 있는지를 남긴다. (결정 N1·N2 · 요구사항 DB-60·DB-81)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `run_id` | bigint | **PK** |  |
| `file_id` | bigint | →`resume_files.file_id` NN |  |
| `parser_version` | text | NN |  |
| `used_ocr` | boolean | NN |  |
| `rule_fields` | integer | NN | 규칙 파서가 채운 칸 수 |
| `llm_fields` | integer | NN | LLM이 보완한 칸 수 |
| `llm_called` | boolean | NN |  |
| `provider` | text | NULL | anthropic만(N67) |
| `model` | text | NULL |  |
| `pii_blocked` | boolean | NN | 가림 검사에서 개인정보가 걸려 호출을 막았는지 |
| `status` | text | NN | CHECK(ok/schema_fail/parse_fail) |
| `issues` | jsonb | NULL |  |
| `started_at` | timestamptz | NN |  |
| `finished_at` | timestamptz | NULL |  |

규칙:

- llm_called = true인 행은 provider·model이 NULL일 수 없다

### 5.6 `application_revisions`

제출·수정마다 정제 JSON 사본을 쌓는다. 고치지 않는다. 평가는 마지막 개정만 읽는다. (결정 N10 · 요구사항 DB-04·DB-60)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `application_id` | bigint | **PK** →`applications.application_id` |  |
| `revision` | integer | **PK** | 1부터 1씩 |
| `saved_at` | timestamptz | NN |  |
| `source` | text | NN | CHECK(submit/edit/reupload) |
| `changed_fields` | text[] | NULL |  |
| `snapshot` | jsonb | NN |  |

규칙:

- REVISION_APPEND_ONLY: UPDATE·DELETE 거부, 건너뛴 개정 번호 거부
- RESUME_EDIT_CLOSED: 공고의 edit_until 뒤 INSERT 거부

### 5.7 `products`

제품 코드. 첫 행 7개 = MED·DRN·TKT·PAY·FAC·CSB·COMMON. company_docs.topic, doc_chunks.topic, job_postings.topic이 FK로 가리킨다(지금의 CHECK 목록을 대신한다). (결정 N72 · 요구사항 DB-25)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `code` | text | **PK** | 대문자 3~6자 |
| `name` | text | NN |  |
| `is_public` | boolean | NN | 새 제품은 false로 시작 |
| `source_doc` | text | NULL |  |
| `created_by` | text | NN |  |
| `created_at` | timestamptz | NN |  |

규칙:

- PRODUCT_UNKNOWN: 등록 안 된 코드를 쓰는 문서·청크·공고 거부

### 5.8 `doc_runs`

D 그래프 실행 한 건(문서 한 장). 같은 문서의 재투입을 sha256으로 막는다. status가 confirmed가 되어야 그 문서의 청크가 검색에 나온다(N71). (결정 N6·N24·N71 · 요구사항 DB-56·DB-26)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `run_id` | bigint | **PK** |  |
| `source_doc` | text | NN | 올린 파일 이름 |
| `sha256` | text | NN | UNIQUE |
| `storage_path` | text | NN |  |
| `uploaded_by` | bigint | →`admin_accounts.account_id` NN |  |
| `thread_id` | text | NN | LangGraph thread |
| `graph_version` | text | NN |  |
| `label` | text | NULL | CHECK(tech/non_tech/rejected) |
| `status` | text | NN | CHECK(running/pending_review/confirmed/rejected/held/failed) |
| `llm_calls` | integer | NN | 상한 검사용 누계 |
| `verify_result` | jsonb | NULL | verify_1110 + check_links 결과 |
| `corpus_version` | text | →`corpus_versions.corpus_version` NULL | 이 실행이 만든 판 |
| `reviewed_by` | bigint | →`admin_accounts.account_id` NULL |  |
| `reviewed_at` | timestamptz | NULL |  |
| `reject_reason` | text | NULL |  |
| `created_at` | timestamptz | NN |  |
| `finished_at` | timestamptz | NULL |  |

규칙:

- sha256 UNIQUE(같은 문서 두 번 편입 거부)
- confirmed·rejected 뒤에는 status를 바꿀 수 없다
- reviewed_by 없이 confirmed·rejected로 갈 수 없다

### 5.9 `doc_run_tool_calls`

문서 편입 에이전트의 도구 호출 기록(도구 19개). 호출 순서와 결과 요약, 실패 사유를 남긴다. 표 대신 doc_runs의 jsonb 칸으로 둘지는 DB 단계(1단계)이 정한다. (결정 N24 · 요구사항 DB-56)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `call_id` | bigint | **PK** |  |
| `run_id` | bigint | →`doc_runs.run_id` NN |  |
| `seq` | integer | NN |  |
| `tool` | text | NN |  |
| `args_digest` | text | NULL | 인자 해시(원문 저장 안 함) |
| `ok` | boolean | NN |  |
| `fail_reason` | text | NULL |  |
| `latency_ms` | integer | NULL |  |
| `created_at` | timestamptz | NN |  |

규칙:

- UNIQUE(run_id, seq)
- 쌓기만 한다

### 5.10 `staffing_requests`

인력 요청(직무 한 줄이 한 행). LLM 원본과 담당자 확정본을 따로 둔다. (결정 N25·N65 · 요구사항 DB-56)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `request_id` | bigint | **PK** |  |
| `run_id` | bigint | →`doc_runs.run_id` NN |  |
| `product_code` | text | →`products.code` NN |  |
| `hrq_doc` | text | NULL | 코퍼스에 들어간 HRQ 문서 ID |
| `job_family` | text | →`job_families.code` NN |  |
| `llm_proposal` | jsonb | NN | LLM이 낸 초안(레벨별 인원·요건) |
| `final` | jsonb | NULL | 담당자 확정본 |
| `total_headcount` | smallint | NN | CHECK 2~10 |
| `split_by_level` | boolean | NN | 기본 true. 참이면 확정 때 레벨마다 공고 하나, 거짓이면 한 공고(N65) |
| `status` | text | NN | CHECK(pending/confirmed/rejected) |
| `reject_reason` | text | NULL |  |
| `decided_by` | bigint | →`admin_accounts.account_id` NULL |  |
| `decided_at` | timestamptz | NULL |  |
| `created_at` | timestamptz | NN |  |

규칙:

- STAFFING_HEADCOUNT_RANGE: 총인원 2~10 밖, 레벨별 합계 불일치 거부
- STAFFING_DECISION_IMMUTABLE: 확정·거부 뒤 변경 거부, 결정자 없는 확정 거부

### 5.11 `posting_headcounts`

공고 하나의 레벨별 인원. 나눈 공고는 행 하나, 묶은 공고는 행 여러 개(결정 화면은 합계만 쓴다). (결정 N65 · 요구사항 DB-54)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `posting_code` | text | **PK** →`job_postings.posting_code` |  |
| `career_level` | text | **PK** | CHECK(신입/주니어/시니어) |
| `headcount` | smallint | NN | CHECK ≥ 1 |

규칙:

- 같은 공고 안에 같은 레벨 두 번 불가(PK)
- POSTING_VERSION_IMMUTABLE: 지원자가 생긴 뒤 변경 거부

### 5.12 `notifications`

관리자 화면 알림. 외부 발송 없음. (결정 N52 · 요구사항 DB-71)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `notification_id` | bigint | **PK** |  |
| `to_account` | bigint | →`admin_accounts.account_id` NULL | NULL이면 관리자 전원 |
| `kind` | text | NN | CHECK(staffing_pending/posting_draft/posting_blocked/posting_opened/screen_due/final_due/resume_sparse/doc_review/notice_failed/device_check_failed/report_delayed/job_failed) |
| `posting_code` | text | →`job_postings.posting_code` NULL |  |
| `request_id` | bigint | →`staffing_requests.request_id` NULL |  |
| `application_id` | bigint | →`applications.application_id` NULL |  |
| `run_id` | bigint | →`doc_runs.run_id` NULL |  |
| `body` | text | NN |  |
| `read_at` | timestamptz | NULL |  |
| `created_at` | timestamptz | NN |  |

규칙:

- body에 개인정보(연락처·이메일)를 넣지 않는다

### 5.13 `deletion_log`

삭제 작업이 무엇을 지웠는지의 기록. 지원 건 행이 사라져도 남아야 하므로 FK를 걸지 않고 번호만 둔다. 이름·연락처는 적지 않는다. (결정 N55 · 요구사항 DB-74)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `log_id` | bigint | **PK** |  |
| `application_id` | bigint | NN | FK 아님(지워진 건의 번호) |
| `posting_code` | text | NN |  |
| `end_status` | text | NN | 끝 상태(불합격·불참·철회·합격 만료) |
| `retain_until` | timestamptz | NN | 지울 때의 기한 |
| `deleted_kinds` | text[] | NN | resume/pdf/photo/draft/revisions/screening/coding/interview/report/checkpoint/account |
| `file_count` | integer | NN |  |
| `row_count` | integer | NN |  |
| `actor` | text | NN | system:retention |
| `deleted_at` | timestamptz | NN |  |

규칙:

- 쌓기만 한다

### 5.14 `test_clock_advances`

시험 모드 '다음 날짜로 넘기기' 기록. 게시한 공고의 날짜를 바꾸는 유일한 예외라서 반드시 남긴다. (결정 N84 · 요구사항 DB-57)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `advance_id` | bigint | **PK** |  |
| `posting_code` | text | →`job_postings.posting_code` NN |  |
| `step` | text | NN | CHECK(edit_until/screen_start_at/screen_due_at/close_at/announce_at/final_notice/retention) |
| `shifted_by` | interval | NN | 당긴 시간 |
| `dates_before` | jsonb | NN |  |
| `dates_after` | jsonb | NN |  |
| `job_result` | jsonb | NULL | 그 날짜 작업의 실행 결과 요약 |
| `actor` | text | NN | test:advance |
| `admin_account_id` | bigint | →`admin_accounts.account_id` NN |  |
| `created_at` | timestamptz | NN |  |

규칙:

- test_mode가 꺼져 있으면 INSERT 거부(서버가 404를 먼저 돌려준다)
- 쌓기만 한다

### 5.15 `coding_grading_jobs`

서버 채점 작업의 상태. 제출마다 한 행. 채점 서버(작업 큐)가 가져가 돌리고 결과를 coding_submission에 쓴다. (결정 N68·N70 · 요구사항 8.12)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `job_id` | bigint | **PK** |  |
| `submission_id` | bigint | →`coding_submission.submission_id` NN |  |
| `status` | text | NN | CHECK(queued/running/done/failed/timeout) |
| `queued_at` | timestamptz | NN |  |
| `started_at` | timestamptz | NULL |  |
| `finished_at` | timestamptz | NULL |  |
| `cases_total` | smallint | NULL |  |
| `cases_run` | smallint | NULL |  |
| `cases_skipped` | smallint | NULL | 그룹 내 조기 중단으로 실행하지 않은 수 |
| `elapsed_ms` | integer | NULL | 목표 180초(coding.grading_target_seconds)와 비교 |
| `attempts` | smallint | NN | 재시도 횟수 |
| `error` | text | NULL |  |

규칙:

- UNIQUE(submission_id)
- done 뒤에는 바꿀 수 없다

### 5.16 `interview_card_hits`

기술 카드에 닿은 답변 기록. 점수에 더하지 않는다. 읽는 뷰는 보고서의 카드 칸 전용 하나뿐이고 채점·judge·순위 뷰는 이 표에 의존하지 않는다. (결정 N51 · 요구사항 DB 탭 10절)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `hit_id` | bigint | **PK** |  |
| `session_id` | bigint | →`interview_session.session_id` NN |  |
| `item` | smallint | NN | 문항 번호(interview_turn과 같은 키) |
| `card_doc` | text | →`company_docs.doc_id` NN | tier 0 기술 카드 문서 ID |
| `quote` | text | NN | 답변 인용, 10자 이상 |
| `created_at` | timestamptz | NN |  |

규칙:

- UNIQUE(session_id, item, card_doc)
- CARD_HIT_SCOPE: 그 지원 건의 문항이 아닌 기록, tier 0 카드가 아닌 문서 거부

### 5.17 `proctor_events`

응시 감독 로그(DeepFace로 되는 것만). 채점·judge·순위 뷰에서 제외한다. (결정 N57 · 요구사항 8.12)

| 칸 | 타입 | 키 | 설명 |
|---|---|---|---|
| `event_id` | bigint | **PK** |  |
| `application_id` | bigint | →`applications.application_id` NN |  |
| `phase` | text | NN | CHECK(coding/interview) |
| `session_id` | bigint | →`interview_session.session_id` NULL |  |
| `item` | smallint | NULL | 화상 문항 번호 |
| `kind` | text | NN | CHECK(no_face/multi_face/identity_mismatch/tab_hidden) |
| `detail` | jsonb | NULL |  |
| `at` | timestamptz | NN |  |

규칙:

- 평가 입력 뷰가 이 표를 읽지 않는다(뷰 의존성 시험)
- 쌓기만 한다

## 6. 바뀌는 표 22개

| 표 | 칸·대상 | 변경 | 결정 |
|---|---|---|---|
| `job_postings` | career_level → career_levels | text[] (1개 이상). 경력 범위 검사를 배열 기준으로 | N65 |
|  | topic | CHECK 목록 → FK→products.code | N72 |
|  | status | 기본값 draft. 게시는 publish_posting()만 | N27·N36 |
|  | public_title | text. 지원자용 제목('○○ 개발 신입 모집'). 이미 title 칸이 그 용도면 그것을 쓴다 | N64 |
|  | edit_until · screen_start_at · screen_due_at · announce_at | timestamptz NOT NULL(게시 시). apply_until·exam_from·close_at은 이미 있음 | N10·N66 |
|  | corpus_version | text FK→corpus_versions. 게시 때 고정, 이후 변경 거부 | R11 |
|  | staffing_request_id | bigint FK→staffing_requests NULL(직접 만든 공고는 NULL) | N25 |
|  | published_by · published_at | bigint FK→admin_accounts, timestamptz | N36 |
|  | blocked_reason | text NULL. 남아 있으면 게시 거부 | N27 |
|  | headcount | posting_headcounts 합계와 같아야 한다 | N65 |
| `hiring_policy` | invite_days · hold_days · notice_days | 만들지 않는다 | N26·N37·N53 |
|  | retain_days | 3. 뜻을 '불합격·불참 보관일'로 좁힌다 | N55 |
|  | 추가 칸 | pdf_max_pages 50 · withdraw_retain_days 7 · pass_retain_days 365 · draft_retain_days(값 미정) · coding_minutes 90 · coding_langs | N13·N30·N18 |
|  | 날짜 간격 | edit 6 · screen_start 7 · screen_due 14 · close 35 · announce 42 · close_editable false · announce_editable false. 칸으로 만들지 않고 설정 파일에 둔다(계정주 11-15) | N66 |
| `corpus_versions` | seq | integer UNIQUE. 판 순서 비교 | R11 |
| `doc_chunks` | first_version | text FK→corpus_versions. 검색은 '처음 들어온 판 ≤ 공고의 판'만 본다 | R11 |
|  | topic | CHECK → FK→products | N72 |
|  | section_visibility | text NULL CHECK(situation/hidden/excluded). tier 0·3은 NULL | N50 |
|  | visibility_source | text CHECK(title_rule/llm/human) | N50 |
| `company_docs` | topic | CHECK → FK→products | N72 |
|  | forbid_status | text CHECK(none/proposed/confirmed) · forbid_confirmed_by · forbid_confirmed_at | N50 |
|  | run_id | bigint FK→doc_runs NULL. 초기 코퍼스(파일 19개)는 NULL이고 확인된 것으로 본다 | N71 |
| `applications` | revision | integer. 현재 개정 번호 | N10 |
|  | application_no | integer. 공고 안에서 1번부터. 관리자 목록 정렬과 시험 메일 제목에 쓴다 | N82 |
|  | withdrawn_at · withdrawn_stage | timestamptz NULL · text CHECK(pre_screen/exam) | N17·N30 |
|  | retain_until | 이미 있음. 끝 상태가 될 때 보관 규칙표로 채운다 | N55 |
|  | is_test | boolean 기본 false. 시험 지원자의 지원 건 | N83 |
| `status_transitions` | 행 추가 | submitted → withdrawn(1차 전 철회), 코딩·화상 단계 → withdrawn | N17·N30 |
| `applicant_accounts` | password_hash | NULL 허용(Google로만 가입한 계정) | N79 |
|  | is_test | boolean 기본 false. '시험 지원자로 시작'으로 만든 계정 | N83 |
|  | CHECK | password_hash가 NULL이면 applicant_oauth_identities에 행이 하나 이상 있어야 한다(트리거) | N79 |
| `applicant_consents` | 트리거 | kind = overseas(외부 AI 처리)의 agreed를 false로 바꾸는 갱신 거부(CONSENT_IRREVOCABLE) | N21 |
| `resumes` | revision · source · file_id | integer · text CHECK(pdf/form/fixture) · bigint FK→resume_files NULL | N1 |
| `candidate_pii` | photo_file_id | bigint FK→resume_files NULL | N1 |
| `screening_filters` | sparse · sparse_reason | boolean · text. sparse_check 결과. 평가 입력 뷰는 읽지 않는다 | N34 |
| `screening_decisions` | 결정 창 | screen_due_at 전에는 여러 번 쌓을 수 있고 상태를 바꾸지 않는다. 뒤에는 거부(DECISION_WINDOW_CLOSED) | N53 |
|  | decided_by | text → bigint FK→admin_accounts. 시스템 행은 actor 칸에 system:screen_expired | N31·N37 |
| `final_decisions` | 결정 창 | 전형 마감 뒤 열리고 announce_at 전까지 여러 번. 뒤에는 거부 | N42·N53 |
|  | decided_by | bigint FK→admin_accounts. 시스템 행은 system:final_expired(발표일 전에는 거부) | N42 |
| `coding_invite` | sent_by · expires_at | 1회용 링크 칸(token_hash·used_at·revoked_at)은 만들지 않는다. 표 자체를 둘지는 1단계에서 정한다(0절) | N26 |
| `applicant_notice` | kind | CHECK(exam_invite/screen_fail/final_pass/final_fail) | N44·N56 |
|  | channel | text CHECK(site/email) | N56 |
|  | scheduled_at · sent_at · read_at | 예정 시각, 보낸 시각, 사이트 알림을 읽은 시각 | N56 |
|  | status · attempts · fail_reason | CHECK(pending/sent/failed/skipped). skipped = 시험 모드인데 돌려 받을 주소가 없음 | N52·N82 |
|  | intended_account_id | bigint FK→applicant_accounts. 원래 받는 사람 | N82 |
|  | redirected · sent_to | boolean · text NULL. 시험 모드에서 돌려 보냈는지와 실제로 보낸 주소 | N82 |
|  | UNIQUE | (application_id, kind, channel). 같은 안내가 두 번 나가지 않는다 | N44 |
| `job_descriptions` | source · edited_by | text CHECK(llm/human) · bigint FK→admin_accounts NULL | N27 |
| `coding_submission` | case_verdicts | 케이스 판정 값에 skipped(실행하지 않음)를 더한다. 실제 시간 초과(timeout)와 구분 | N70 |
| `coding_result` | q3_rationale | jsonb. 출제 이유 기록: 등급 계산(평균·상향 신호), 약점 유형과 고른 유형, 고른 까닭(weakness / no_weakness_allowed_table), 지문에 쓴 문서와 유형 선택에 썼는지, 출제 경로(시도 수·에디터·대체·critic 실행/생략 까닭). 이미 있는 upgrade_reason·critic_ran·critic_reason·fallback_flags·related_doc_ids·s1_trace로 만들 수 있으면 칸을 더하지 않는다 | N89·N90·N91 |
| `interview_turn` | answer_source · answer_raw · answer_edit_ratio · answer_input_ms | text CHECK(voice/text) · text · numeric · integer(0037 제안서 그대로) | N57 |
|  | replay_used | boolean 기본 false. 다시 듣기 사용(문항당 1회) | N58 |
| `interview_session` | settings.font_scale | 이미 있는 settings(jsonb)에 font_scale 값(normal/large/xlarge)을 둔다. 새로고침 뒤에도 유지. 칸을 더하지 않는다 | N58 |
| `interview_llm_call` | purpose | 값에 tts 추가(문항, 제공사 elevenlabs, 글자 수, 성공 여부). 기밀 외부 호출 0건 뷰는 tts를 예외로 두고 따로 센다 | N59·N63 |

스키마가 바뀌지 않는 것: LangSmith 예외(N49·N54)는 DB 변경이 없다. 감정 설명 호출의 '사내 모델만' 검사는 그대로다. S1의 새 기록(시간 상한으로 대체 문제, HyDE 실패)과 S2의 '동의 없어 에이전트 건너뜀' 기록은 지금 있는 목록·JSON 칸에 값으로 들어간다. 튜토리얼(N60)은 저장하지 않는다. `schedules`·`schedule_changes`는 기록 보관용으로만 남기고 쓰지 않는다. 코딩 저장 표는 migration 0020~0022 그대로 쓴다.

## 7. 함수와 뷰

| 함수·뷰 | 변경 | 결정 |
|---|---|---|
| `create_posting()` | 레벨 배열·레벨별 인원·접수 마감을 받아 항상 draft로 만든다. 나머지 날짜 6개는 설정 간격으로 계산해 채운다 | N66 |
| `publish_posting()` | 새 함수. 본문·날짜·차단 사유를 검사하고 status를 open으로, corpus_version·published_by·published_at을 기록한다 | N36, R11 |
| `resume_editable() · RESUME_EDIT_CLOSED` | 기준 시각을 공고의 edit_until로 | N10 |
| `시스템 결정 검사` | 허용 행위자: system:screen_expired · system:final_expired · system:auto_invite · system:auto_notice · system:doc_agent · system:auto · system:retention · test:advance(시험 모드에서만). 목록 밖은 거부 | N37·N84 |
| `v_posting_requirements · v_posting_jdc_requirements` | 요건의 level을 내보낸다. 묶은 공고는 필수 요건만 돌려준다 | N73 |
| `v_search_chunks` | first_version·section_visibility·forbid_status를 내보낸다. doc_runs.status = confirmed(또는 run_id NULL)인 문서의 청크만. 꼬리 검색은 tier 1·2이면 forbid_status = confirmed인 문서만 | N50·N71, R11 |
| `v_screen_due (새)` | 공고별 1차 확인 기한과 결정 없는 건 수 | N37 |
| `v_final_due (새)` | 공고별 발표일과 미결정·보류 건 수 | N42 |
| `v_screening_admin (새)` | 1차 결과 + 인적사항 + 기재 부족 + 철회 표시 + 시험 표시. 관리자 화면 전용 | N2·N34 |
| `v_resume_empty_sections (새)` | 빈 영역 목록을 저장 없이 계산 | N34 |
| `v_interview_answer_review (새)` | 문항별 인식 원본·확정 글·수정률·출처 | N57 |
| `v_final_ranking` | 코딩·화상 단계 철회자를 순위·예비·차순위 충원에서 뺀다 | N30 |
| `보고서 표시 뷰` | 문항 점수 65~74 '기준선 근처'를 뷰가 계산(저장 안 함) | N46 |
| `보고서 카드 칸 뷰 (새)` | interview_card_hits + 카드 이름. 관리자 화면 전용 | N51 |
| `v_admin_coding_result (새)` | 관리자 평가 결과 ① 코딩 탭용: 문항별 결과, 그룹 1~5, 출제 이유, 3번 준비 기록 | N85·N86·N89 |
| `v_applicant_coding_result (새)` | 지원자 코딩 결과 화면용: 문항별 통과 수·그룹별 통과 수·실행하지 않은 수·풀이 시간만. 등급·환산 점수·정답·케이스 내용 칸이 없다 | N88 |
| `v_retention_due` | 원본 파일·미제출 초안·개정 사본을 대상에 더한다 | N55 |
| `v_invite_expired · v_hold_expired` | 쓰지 않는다 | N26·N37 |
| `1차 확정 처리` | screen_due_at에 마지막 결정을 읽어 전이. 합격 → coding_waiting + 응시 안내, 그 밖 → 불합격 + 불합격 안내 | N37 |
| `보관 기한 채우기` | 기준 시각 = 안내 발송 시각(최종은 발표일 + 1일). 발송이 실패한 건은 retain_until을 채우지 않는다(삭제 보류) | N55·N56 |

### 7.1 예약 작업이 읽는 뷰 (DB-72)

| 작업 | 시각 | 대상 뷰(이름 제안) | 하는 일 |
|---|---|---|---|
| 수정 마감 | `edit_until` | — (시각 비교만) | 저장 거부가 시작된다. 상태 변경 없음 |
| 1차 시작 | `screen_start_at` | `v_screen_start_due` | 공고의 제출된 지원 건마다 S0 그래프 시작 신호 |
| 1차 확정 | `screen_due_at` | `v_screen_due` | 마지막 결정으로 전이, 안내 예약 |
| 응시 안내 | `exam_from` | `v_notice_due` | 합격자에게 응시 안내 |
| 전형 마감 | `close_at` | `v_no_show_due` | 미응시 → 불참, 순위 실행 신호 |
| 발표 확정 | `announce_at` | `v_final_due` | 마지막 결정으로 전이. 보류·미결정은 불합격 |
| 최종 안내 | `announce_at` + 1일 | `v_notice_due` | 합격·불합격 안내(사이트 + 이메일) |
| 보관 기한 | 매일 | `v_retention_due` | `retain_until`이 지난 건 삭제, `deletion_log` 기록 |

작업은 여러 번 돌아도 결과가 같아야 한다(같은 안내 두 번 금지: `applicant_notice`의 UNIQUE). LLM 호출은 없다.

### 7.2 점검 뷰 — 항상 0건이어야 한다 (DB-80)

| 뷰 | 0건이어야 하는 것 |
|---|---|
| `v_interview_confidential_external` | tier 1·2 근거가 붙었는데 외부로 나간 화상 호출(purpose tts는 예외로 따로 센다) |
| `v_final_confidential_external` | S3의 같은 경우 |
| `v_card_unknown_jdc` | 카드가 가리키는 JDC ID가 없음 |
| 감정 의존성 | 감정 표를 읽는 뷰가 감정 뷰 3개 밖에 있음 |
| (새) 평가 입력 의존성 | 평가 입력 뷰가 감독 로그·답변 출처·개정 번호·기재 부족·`is_test`를 읽음 |
| (새) 1차 외부 호출 | 1차·추출 호출 기록에 개인정보 낱말 |
| (새) 확인 전 문서 노출 | `doc_runs.status`가 confirmed가 아닌 문서의 청크가 `v_search_chunks`에 나옴 |
| (새) 지원자 응답 | 지원자용 뷰(`v_applicant_*`)에 점수·등급·AI 결론·순위 칸이 있음 |

## 8. 보관 규칙

| 끝 상태 | `retain_until` | 함께 지우는 것 |
|---|---|---|
| 1차 불합격, 1차 전 철회 | 불합격 안내 발송(T+14일) + 3일 | 이력서·원본 PDF·사진·초안·개정 사본·1차 평가 기록 |
| 1차 통과 뒤 최종 불합격 | 불합격 안내 발송(발표일 + 1일) + 3일 | 위 + 코딩·화상·보고서 기록, 체크포인트 |
| 불참 | 전형 마감 + 3일 | 위와 같음 |
| 코딩·화상 단계 철회 | 철회 + 7일(`withdraw_retain_days`) | 위와 같음 |
| 최종 합격 | 합격 안내 발송(발표일 + 1일) + 365일(`pass_retain_days`) | 전부 |
| 제출하지 않은 초안 | 접수 마감 + `draft_retain_days`(값 미정) | 초안과 올린 파일 |

- 1차 합격자의 원본 PDF는 남긴다. 1차 통과 뒤 떨어진 사람의 원본 PDF는 안내 뒤 3일에 지운다.
- 안내 발송이 실패한 건은 `retain_until`을 채우지 않는다(삭제 보류). 관리자 알림 `notice_failed`가 간다.
- 삭제 작업은 개인정보·이력서·PDF·제출 코드·답변 글을 지우고 통계에 필요한 익명 행만 남긴다. 무엇을 지웠는지 `deletion_log`에 남긴다(DB-74).
- 지원자의 불합격 결과 화면은 안내 뒤 3일만 열린다(보관 기한과 같다).

## 9. 시스템 행위자

| 행위자 | 하는 일 | 열리는 때 |
|---|---|---|
| `system:screen_expired` | T+14일 1차 확정(합격 외 불합격) | `screen_due_at` 뒤에만. 전에는 `SYSTEM_DECISION_TOO_EARLY` |
| `system:final_expired` | T+42일 최종 확정(보류·미결정 불합격) | `announce_at` 뒤에만 |
| `system:auto_invite` | 응시 안내 발송 | `exam_from` |
| `system:auto_notice` | 결과 안내 발송(1차 불합격, 최종 합격·불합격) | 1차는 T+14일, 최종은 T+43일 |
| `system:doc_agent` | 문서 편입 에이전트의 코퍼스 쓰기 | D 그래프 |
| `system:auto` | 그 밖의 코드 노드 전이(제출, 불참 등) | — |
| `system:retention` (제안) | 보관 기한 삭제 | 매일 |
| `test:advance` | 시험 모드의 날짜 넘기기 | `test_mode`가 켜져 있을 때만 |

`system:hold_expired`(보류 3일 자동 불합격)와 `hold_days`는 쓰지 않는다(N37·N42). 사람이 한 일의 행위자는 `admin_accounts.account_id`다. 시험 판은 역할을 나누지 않고 누가 했는지만 남긴다(N62).

## 10. DB가 거부하는 규칙

### 10.1 0031~0036에 있는 것

| 영역 | 코드 |
|---|---|
| 상태 | STATUS_TRANSITION, STATUS_INSERT, STATUS_NEEDS_DECISION, STATUS_NEEDS_INVITE, STATUS_NEEDS_REPORT |
| 결정 | DECISION_APPEND_ONLY, DECISION_WRONG_STATUS, DECISION_STALE_REPORT, DECISION_OTHER_SESSION, DECISION_OTHER_EVALUATION, POSTING_EVAL_INCOMPLETE, POSTING_RANK_NOT_FINAL, SYSTEM_DECISION |
| 응시 | NO_SHOW_BEFORE_DEADLINE, NO_SHOW_POSTING_OPEN, DEVICE_TRIES, POSTING_CLOSE_IMMUTABLE, HANDOFF_BEFORE_PASS |
| 코딩 | CODING_SESSION_STATUS, PROBLEM_USED, PROBLEM_WRONG_CODES, PROBLEM_GRADING_SET, PROBLEM_WRONG_NOT_KILLED, ATTEMPT_SLOT, ATTEMPT_NOT_APPROVED, ATTEMPT_SAME_TYPE, Q3_GRADE_MISMATCH, RESULT_RELATED_TIER, RESULT_ALGO_KEY |
| 근거 | EVIDENCE_OUT_OF_SCOPE, EVIDENCE_OTHER_VERSION, EVIDENCE_ROUTE, CORPUS_NOT_ACTIVE, CHUNK_VERSION_IMMUTABLE |
| 화상 | INTERVIEW_SESSION_STATUS |
| 종합 | REPORT_IMMUTABLE, REPORT_WRONG_STATUS, REPORT_OTHER_SESSION, REPORT_REF_SCOPE |
| 순위 | RANK_APPEND_ONLY, RANK_NOT_RECOMMEND |
| 감정 | AFFECT_NOT_ALLOWED, AFFECT_AXIS, AFFECT_VOICE_UNUSED |
| 적재 | FORBID_MISSING, PAIRED_DOC_INVALID, CORPUS_VERSION_EXISTS, POST_PASS_BEFORE_PASS |

쓰지 않게 되는 것: `INVITE_*`(1회용 링크), `HOLD_NOT_EXPIRED`(보류 3일).

### 10.2 목표 스키마에서 더하는 것

| 코드 | 막는 것 |
|---|---|
| `POSTING_DATES_ORDER` | 날짜 순서가 어긋난 공고: apply_until < edit_until < screen_start_at ≤ screen_due_at ≤ exam_from < close_at ≤ announce_at |
| `POSTING_OPEN_NEEDS_BODY` | 본문 없이 게시, 차단 사유가 남은 채 게시 |
| `POSTING_VERSION_IMMUTABLE` | 게시 뒤 코퍼스 판·직무·제품·날짜 변경, 지원자가 생긴 뒤 레벨·인원 변경. 예외: 시험 모드의 날짜 넘기기(test:advance) |
| `DRAFT_POSTING_CLOSED` | 접수 중이 아닌 공고의 초안 생성·제출 |
| `DRAFT_ACTIVE_APPLICATION` | 진행 중인 지원이 있는 계정의 다른 공고 초안 |
| `RESUME_EDIT_CLOSED` | edit_until 뒤의 지원서 저장 |
| `REVISION_APPEND_ONLY` | 개정 사본 수정·삭제, 건너뛴 개정 번호 |
| `CONSENT_IRREVOCABLE` | 외부 AI 처리 동의를 거부로 바꾸기 |
| `STAFFING_HEADCOUNT_RANGE` | 총인원 2~10 밖, 레벨별 합계 불일치 |
| `STAFFING_DECISION_IMMUTABLE` | 확정·거부 뒤 변경, 결정자 없음 |
| `PRODUCT_UNKNOWN · ALGO_KEY_UNKNOWN` | 등록되지 않은 제품 코드·알고리즘 키 |
| `CHUNK_TEXT_CHANGED` | 기존 청크의 글을 바꾸는 적재(문서는 추가만) |
| `CHUNK_VISIBILITY_REQUIRED` | section_visibility 없는 tier 1·2 청크의 적재 |
| `WITHDRAW_WRONG_STATUS` | 끝 상태에서의 철회 |
| `DECISION_WINDOW_CLOSED` | 1차 확인 기한·발표일 뒤의 결정 추가, 최종 결정이 열리기 전의 결정 |
| `SYSTEM_DECISION_TOO_EARLY` | 기한 전의 system:screen_expired·system:final_expired |
| `CARD_HIT_SCOPE` | 그 지원 건의 문항이 아닌 카드 기록, tier 0 카드가 아닌 문서 |
| `OAUTH_IDENTITY_DUP (제안)` | 이미 다른 계정에 이어진 (provider, sub) |
| `TEST_MODE_OFF (제안)` | 시험 모드가 꺼진 상태의 날짜 넘기기 기록·시험 계정 생성 |
| `DOC_NOT_CONFIRMED (제안)` | 확인 전 문서를 근거로 가리키는 평가 기록 |

거부 규칙마다 DB 시험을 하나 이상 둔다: 규칙을 어기는 INSERT·UPDATE를 보내 그 코드로 거부되는지 본다.

## 11. 만드는 순서 (migration 묶음)

번호는 0001부터 매긴다. 앞 묶음이 뒤 묶음의 전제다. 묶음마다 올리기와 되돌리기를 두고, 왕복 시험(전체 되돌리기 → 다시 올리기)과 그 묶음의 거부 규칙 시험을 함께 쓴다.

| 순서 | 묶음 | 표 | 함께 만드는 것 |
|---|---|---|---|
| 1 | 기준·설정 | `job_families`, `skills`·`skill_aliases`·`skill_field_map`, `rubrics`, `algo_type`·`grade_allowed_type`, `hiring_policy`, `gate_coding_by_grade`, `products` | 씨앗 자료(제품 7개, 정책 값) |
| 2 | 계정 | `admin_accounts`, `candidates`, `candidate_pii`, `applicant_accounts`, `applicant_oauth_identities`, `applicant_sessions` | 비밀번호 해시만, 토큰 칸 없음 |
| 3 | 코퍼스·검색 | `corpus_versions`, `company_docs`, `doc_chunks`, `chunk_versions`, `prompt_contexts`, `retrieval_pairs` | pgvector, HNSW, `v_search_chunks`, 적재 CHECK, 검색 짝 12개 |
| 4 | D 단계 | `doc_runs`, `doc_run_tool_calls`, `staffing_requests`, `notifications` | 문서 확인 상태, 인원 범위 |
| 5 | 공고 | `job_postings`, `posting_skills`, `job_descriptions`, `posting_headcounts`, `test_clock_advances` | 날짜 7개와 순서 검사, `create_posting()`·`publish_posting()`, 게시 뒤 변경 거부, 요건 뷰 |
| 6 | 지원서 | `application_drafts`, `resume_files`, `resume_extract_runs`, `applications`, `application_revisions`, `resumes`와 하위 9표, `applicant_consents`, `inquiries` | 상태 전이(`status_transitions`), 수정 마감, 개정 쌓기, 동의 철회 불가, 철회 |
| 7 | 1차 서류 | `screening_*` 5표, `resume_evidence`, `resume_similarity`, `screening_decisions`, `handoff` | 결정 창, 근거 범위(tier 1·2 거부), `v_screening_admin`, `v_screen_due` |
| 8 | 코딩 | `coding_problem`, `coding_wrong_code`, `coding_case`, `coding_session`, `coding_attempt`, `coding_submission`, `coding_grading_jobs`, `coding_review`, `coding_result`, `device_check`, `exam_heartbeat` | 코딩 거부 규칙, `v_admin_coding_result`, `v_applicant_coding_result` |
| 9 | 화상 | `interview_session`, `interview_turn`, `interview_evidence`, `interview_eval`, `interview_context_eval`, `interview_result`, `interview_llm_call`, `interview_card_hits`, `proctor_events` | 근거 판·경로 검사, 카드 범위, 기밀 외부 호출 점검 뷰 |
| 10 | 종합·순위·감정 | `final_report`, `final_report_ref`, `final_report_llm_call`, `rank_comparison`, `llm_ranking_run`, `llm_ranking`, `final_decisions`, 감정 표 10개 | 보고서 불변, 순위 쌓기, 최종 결정 창, `v_final_ranking`, `v_final_due` |
| 11 | 안내·보관 | `applicant_notice`, `deletion_log` | 안내 UNIQUE, 보관 기한 채우기, `v_notice_due`, `v_retention_due` |
| 12 | 점검 | — | 점검 뷰(7.2절), 뷰 의존성 시험, DB 역할과 권한(D가 쓰는 역할은 지원자·평가 표 권한 없음) |

묶음 6의 `applications`가 묶음 5의 `job_postings`를, 묶음 7 뒤의 모든 단계 기록이 `applications`를 가리킨다. 표 사이의 FK 때문에 순서를 바꿀 수 없다.

## 12. 설정값

이름은 제안이다. 값을 바꾸면 다음 건부터 반영된다. 코드에 기준값을 적지 않는다(R8).

| 이름 | 값 | 뜻 | 결정 |
|---|---|---|---|
| `schedule.edit_offset_days` | 6 | 수정 마감 = T + 6일 | N66 |
| `schedule.screen_start_offset_days` | 7 | 1차 시작 | N66 |
| `schedule.screen_due_offset_days` | 14 | 1차 확정·응시 시작 | N66 |
| `schedule.close_offset_days` | 35 | 전형 마감 | N66 |
| `schedule.announce_offset_days` | 42 | 발표일 | N66 |
| `schedule.close_editable` · `announce_editable` | false | 시험 판은 고칠 수 없다 | N66 |
| `retain_days` | 3 | 불합격·불참 보관 | N55 |
| `withdraw_retain_days` | 7 | 코딩·화상 단계 철회 보관 | N30 |
| `pass_retain_days` | 365 | 최종 합격 보관 | N18 |
| `pdf_max_pages` | 50 | 이력서 PDF 쪽수 상한 | N13 |
| `coding.q3_wait_seconds` | 600 | 3번 준비 대기 상한(호출 단위로 끊음) | N69 |
| `coding.grading_target_seconds` | 180 | 채점 목표 시간 | N70 |
| `coding.early_stop_per_group` | true | 그룹 안에서 시간 초과가 나면 남은 케이스는 실행하지 않음 | N70 |
| `gate_tech` | 70 | AI 추천 기준(화상 기술 점수). 값은 그대로 두고 65~74는 '기준선 근처' 표시만 | N46 |
| `test_mode` | true | 시험 지원자, 날짜 넘기기, 메일 돌려 받기. 실제 지원자를 받기 전에 false | N82~N84 |
| `mail.transport` | smtp | 주소·계정은 환경변수 | N81 |
| `auth.oauth_providers` | [google] | 키는 환경변수 | N79 |
| `tts.provider` · `tts.plan` | elevenlabs · free | 외부 음성 | N63 |
| `tracing.langsmith_full` | true | 시험 판. 실제 지원자를 받기 전에 false | N49·N54 |

환경변수로만 읽는 것(DB·설정 파일에 넣지 않는다): `DATABASE_URL`, `REDIS_URL`, `ANTHROPIC_API_KEY`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `OAUTH_REDIRECT_BASE_URL`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM`, `MAIL_REDIRECT_TO`, 음성·추적 키.

## 13. 아직 정하지 않은 것 — 만들기 전에 묻는다

1. (정해짐 11-15) 날짜 간격은 설정 파일 `config/settings.yaml`의 `schedule.*_offset_days`에 둔다. `hiring_policy`에 날짜 칸을 만들지 않는다.
2. `invite_sent` 상태를 남길지 합칠지(DB-32).
3. 제출하지 않은 초안의 보관일(`draft_retain_days`).
4. `coding_invite`를 없애고 `device_check`를 지원 건에 바로 걸지(0절).
5. `doc_run_tool_calls`를 표로 둘지 `doc_runs`의 jsonb로 둘지.
6. 같은 이메일의 이메일 가입 계정과 Google 계정을 합칠지(지금은 합치지 않는다. UI-111a).
7. PAD 좌표표 값과 지표 식 판, HNSW 조정·양자화, 기술 사전 밖 표기 9개, 관련 경력 판정(`is_relevant`)의 주체.

## 14. 실행

```
rem .env에 DATABASE_URL(포트 포함)을 먼저 넣는다. 포트는 계정주가 정한다
docker compose up -d
pip install -r requirements-trd.lock-py312-win.txt
alembic upgrade head
python -m load.load_docs "corpus\*.md" --corpus-version 1110c --embed bge-m3
python -m load.load_context company_overview "corpus_extra\00_프롬프트_회사개요.md"
python -m load.load_resumes "fixtures\*.json"
python -m app.admin create-account   (관리자 계정을 미리 넣는다. 명령 이름은 2단계에서 확정)
```

명령과 경로는 저장소의 것이 기준이다. 다르면 저장소를 따르고 단계 보고에 적는다.

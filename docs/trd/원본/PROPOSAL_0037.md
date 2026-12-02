# 마이그레이션 0037 제안서 — 인식 글 확인·수정(E-07), 글로 답하기(E-06), 이력서 '기재 없음' 보존 (아직 아무것도 만들지 않았다)

루트 `CLAUDE.md` §2: DB 스키마 변경은 사람에게 먼저 묻는다. 승인·수정 후에만 `db_lab/sql/0037_*`(+ 내림), alembic 래퍼, 코드, 시험을 만든다. **구현은 6단계(한 명 끝까지) 뒤**(계정주 11-13). 이 파일은 결정(`96_extra_features.md` E-06·E-07, `90_open_items.md` OPEN-G9·G10)에서 필요해지는 DB 변경만 모은 것이다.

## 1. 확정된 결정 (계정주 11-13) — 이 제안서의 전제
**E-07 (마이크 오인식 수정용)**
- 평가는 **수정본**, 인식 원본은 **기록 보관**. 수정률 = 공백·문장부호를 뺀 편집 거리 ÷ 원본 길이(원본 길이도 공백·문장부호 제외). 확인 시간 60초는 답변 180초와 **별도**. 수정률 높은 건은 **담당관 배지만**(점수·judge·순위 미반영).

**E-06 (마이크 불량 대비용, 신청·승인 없음)**
- 화상 직전 점검에서 **카메라·본인 확인은 통과하고 마이크만 3회 실패**하면 '글로 답하기로 진행'을 **바로 허용**한다. 담당관 화면 '글로 답함(마이크 불량)' 배지, 점수·judge·순위 미반영. 글 입력 칸은 **붙여넣기 금지·입력 시간 기록**. 카메라·본인 확인 실패는 지금 규칙 그대로. 사전 신청·담당관 승인 경로는 만들지 않는다.

**S0 기재 없음 (결정문 2번 수정)**: 빈 영역은 막지 않고 표시만 한다. 칸·영역 처리와 `SECTION_EMPTY` 기록은 **이미 구현**(OPEN-G9, 정제 JSON `warnings` + V3 경고 자리의 WARN 이슈). 아래 §2-(4)는 그 기록을 담당자 화면이 읽도록 **남기는 방법**을 묻는 것이다.

## 2. 필요한 DB 변경 (0037) — 초안
```sql
-- (1) 문항 답변의 출처·인식 원본·수정률·글 입력 시간 (E-07·E-06). 평가·CE·NLI·judge는 계속 answer(확정한 글)만 읽는다.
ALTER TABLE interview_turn
  ADD COLUMN answer_source     text NOT NULL DEFAULT 'voice' CHECK (answer_source IN ('voice', 'text')),   -- text = 글로 답하기(마이크 불량)
  ADD COLUMN answer_raw        text,                                  -- 음성 인식 원본(개인정보). 글 답변·무응답은 NULL
  ADD COLUMN answer_edit_ratio numeric(4, 3) CHECK (answer_edit_ratio BETWEEN 0 AND 1),   -- 수정률(공백·문장부호 제외 편집 거리 ÷ 원본 길이). 수정 안 했으면 0, 음성이 아니면 NULL
  ADD COLUMN answer_input_ms   integer CHECK (answer_input_ms >= 0),  -- 글 입력 시간(첫 입력~제출, ms). 글 답변만
  ADD CONSTRAINT interview_turn_voice_cols CHECK ((answer_source = 'voice') OR (answer_raw IS NULL AND answer_edit_ratio IS NULL)),
  ADD CONSTRAINT interview_turn_text_cols  CHECK ((answer_source = 'text')  OR (answer_input_ms IS NULL));
COMMENT ON COLUMN interview_turn.answer_raw IS '음성 인식 원본(0037). 평가·CE·NLI·judge는 읽지 않는다(answer만). 담당관 확인용';

-- (2) 담당관 화면용 읽기 뷰: 문항별 원본·확정 글·수정률·출처. 배지(수정률 높음·글로 답함)는 코드가 설정값으로 정한다(기준값은 DB가 아니라 settings).
CREATE VIEW v_interview_answer_review AS
SELECT s.application_id, t.item, t.kind, t.answer_status, t.answer_source, t.answer_raw, t.answer AS answer_confirmed, t.answer_edit_ratio, t.answer_input_ms
FROM interview_turn t JOIN interview_session s USING (session_id);
```
(3) **`device_check`(0026)는 변경 없이 쓴다.** 칸(`invite_id`, `try_no`, `ok`, `detail jsonb`, `checked_at`)이 이미 있고 지금 코드는 읽지도 쓰지도 않는다(화면이 횟수를 세고 있다). 새 코드로 점검 때마다 `detail = {"camera": bool, "mic": bool, "identity": bool|null}` 을 기록하고, **서버가 이 기록을 읽어 '마이크만 3회 실패'를 판정**한다(화면이 보낸 값은 믿지 않는다).

(4) **S0 기재 없음 보존** — 둘 중 하나(질문 7):
```sql
-- A안: 칸 추가. 적재 때 정제 JSON의 SECTION_EMPTY 영역을 저장한다(저장 시점의 판정이 굳는다, 옛 지원 건은 NULL).
ALTER TABLE resumes ADD COLUMN empty_sections text[];

-- B안(제안): 뷰만. 저장된 행 수로 즉시 계산하므로 저장 칸·이행이 없고 어긋나지 않으며 옛 지원 건도 바로 맞는다.
CREATE VIEW v_resume_empty_sections AS
SELECT r.resume_id, r.application_id,
  array_remove(ARRAY[
    CASE WHEN NOT EXISTS (SELECT 1 FROM resume_educations  x WHERE x.resume_id = r.resume_id) THEN '학력' END,
    CASE WHEN NOT EXISTS (SELECT 1 FROM resume_awards      x WHERE x.resume_id = r.resume_id) THEN '수상경력' END,
    CASE WHEN NOT EXISTS (SELECT 1 FROM resume_careers     x WHERE x.resume_id = r.resume_id) THEN '경력' END,
    CASE WHEN NOT EXISTS (SELECT 1 FROM resume_certs       x WHERE x.resume_id = r.resume_id) THEN '자격증' END,
    CASE WHEN NOT EXISTS (SELECT 1 FROM resume_trainings   x WHERE x.resume_id = r.resume_id) THEN '교육·활동' END,
    CASE WHEN NOT EXISTS (SELECT 1 FROM resume_skills      x WHERE x.resume_id = r.resume_id) THEN '보유기술' END,
    CASE WHEN NOT EXISTS (SELECT 1 FROM resume_projects    x WHERE x.resume_id = r.resume_id) THEN '프로젝트' END,
    CASE WHEN NOT EXISTS (SELECT 1 FROM resume_essays      x WHERE x.resume_id = r.resume_id AND btrim(coalesce(x.body, '')) <> '') THEN '자기소개서' END
  ], NULL) AS empty_sections
FROM resumes r;   -- (표·칸 이름은 구현 때 0031 스키마로 확인해 맞춘다)
```
- 내림(`0037_down.sql`): 데이터가 있으면 `RAISE EXCEPTION`(새 칸에 값이 있거나 …)으로 막는다(0034~0036과 같은 방식). 개발 DB 적용 전 `pg_dump` 백업, 시험 DB 왕복(up → down → up) 확인 뒤 적용.
- **새 표는 없다.** 신청·승인 표(원안의 `text_answer_requests`)는 결정으로 사라졌다.

## 3. 설정값 (DB 아님, `config/settings.yaml`)
| 키 | 값 | 비고 |
|---|---|---|
| `stt.confirm_seconds` | 60 | 인식 글 확인 시간(답변 `interview.timing.record_max_s` 180과 별도) |
| `stt.max_edit_ratio` | 0.30 | 수정 상한(원안 E-07). **질문 1** |
| `stt.edit_badge_ratio` | **미정** | 담당관 '수정률 높음' 배지 기준. **질문 2** |

## 4. 흐름 (구현은 승인 뒤)
- **E-07:** `answer-audio` 는 변환만 하고 S2를 재개하지 않는다 → 응답 `{draft_token, text, expires_in}`(서명 토큰, 저장 없음) → 화면이 60초 동안 인식 글을 수정할 수 있게 보여 줌 → `answer-confirm` {draft_token, text}: 서버가 토큰·수정률을 검사하고 `AnswerEvent`(선택 칸 `raw_text`·`edit_ratio`·`source` 추가, pydantic 추가만)로 S2를 재개한다. `save` 노드가 새 칸을 turn에 저장. State 칸은 추가만, 평가 입력은 확정한 한 글.
- **E-06:** 장치 점검에서 마이크만 3회 실패하면 화면이 '글로 답하기로 진행'을 보이고, 서버가 `device_check` 로 조건을 확인한 뒤 그 지원 건의 글 답변(answer·timeout)을 허용한다(지금은 운영에서 403). 글 입력 칸은 붙여넣기·끌어놓기 이벤트를 막고 입력 시작~제출 시간을 보낸다. 글 답변은 E-07 확인 단계를 거치지 않는다.
- **담당관 화면(ADM-033):** 문항별 원본·확정 글·수정률, 배지 '글로 답함(마이크 불량)'·'수정률 높음', 이력서 '기재 없음: 학력, 프로젝트 …'. 모두 읽기 전용 표시이고 점수·judge·순위에 쓰지 않는다.
- **시험:** 편집 거리(공백·문장부호 제외) 경계, 토큰 위조·만료, 확인 시간이 지나면 원본 확정, 평가 입력에 원본이 없음, 마이크만 3회 실패 판정(카메라 실패·성공 후 재시도·2회 실패 등 경계), 글 모드 건만 글 답변 허용, 붙여넣기·입력 시간 기록, 담당관 뷰.

## 5. 계정주께 묻는 것
1. **수정 상한 30%를 유지하나?** 결정문에는 "수정률 높은 건은 배지"만 있고 원안(`96` E-07)의 "원본의 30%까지"가 빠졌다. 유지(상한 넘으면 수정 거절) / 폐지(제한 없이 배지만) 중 어느 쪽인가요? 제 제안: 오인식 수정이 목적이므로 유지.
2. **배지를 다는 수정률 기준값**(`stt.edit_badge_ratio`)은? 제안(잠정): 0.15.
3. **확인 60초가 지나면 원본 그대로 확정**하는 것으로 해도 되나요(제 가정)? 시간 안에 수정 중이면 마지막 저장본?
4. **'마이크만 3회 실패' 판정**: 3회(`hiring_policy.device_tries`) 모두 `ok=false` 이고 그 모든 시도에서 카메라 통과·마이크 실패일 때로 할까요(마지막 시도에서 카메라 통과)? 본인 확인(얼굴 대조)이 아직 구현 전이라 **지금은 카메라만 보고, 본인 확인이 생기면 같은 조건에 붙인다**로 해도 되나요?
5. **붙여넣기 금지는 화면에서만 막을 수 있다**(서버는 붙여넣기를 직접 알 수 없음). 보조로 입력 시간·글자 수는 기록한다. 붙여넣기 **시도 횟수**도 칸(`answer_paste_blocked smallint`)으로 남겨 담당관이 참고하게 할까요(안 해도 결정은 충족)?
6. 글 모드는 **점검 때 정해지면 면접 내내 글**로 하나요? 면접 도중 마이크가 고장 나 음성 인식이 계속 실패하는 경우(nostt)는 이번 규칙 밖이라 지금처럼 문항을 건너뛰는 것으로 둘까요?
7. **'기재 없음' 보존 방식**: A) 칸 추가 / B) 뷰로 즉시 계산(제안). B는 옛 지원 건도 바로 보이고 어긋날 일이 없습니다.

## 6. 작업 순서·예상
승인 → 0037 SQL·내림·alembic → 시험 DB 왕복 → 편집 거리·토큰·`device_check` 기록 코드 → API → 화면(인식 글 확인·글로 답하기) → 담당관 화면 → 시험·브라우저 점검 → 개발 DB 적용(백업 후) → 보고. 약 3~4시간.

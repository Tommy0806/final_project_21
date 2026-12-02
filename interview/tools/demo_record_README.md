# 시연 영상 녹화 도구 (`tools/demo_record.py`)

관리자 화면과 지원자 화면을 오가며 **문서 한 장 → AI 공고 게시 → 지원 → 1차 서류(S0) → 코딩(S1) → AI 화상 면접(S2) → 종합·최종 선발(S3)** 을
Playwright 로 실제로 눌러 가며 단계별 영상(webm)으로 남긴다. 사람 결정 세 곳(공고 게시·1차 합격·최종 선발)은 도구가 관리자로서 화면에서 누른다(R1).
날짜는 공고 상세의 시험 모드 **"다음 날짜로 넘기기"** 버튼으로만 넘긴다(영상에 보인다).

## 준비

- 서버: 시험 모드(`test_mode: true`)로 떠 있어야 한다(기본 `http://127.0.0.1:8001`, 데모 DB).
- 패키지: `../.venv/Scripts/python -m pip install playwright==1.65.1` (Chromium 1254·ffmpeg 1013 과 맞는 판. 없으면 `../.venv/Scripts/python -m playwright install chromium`).
- 문서: `finalproject/2611.26503v1.pdf`(JARVIS 논문). 지원자: 가상 AI 지원자 `fixtures/json/N24.json`(`--fixture N27` 로 바꿀 수 있음).
- 가짜 카메라: `data/face_a.png` 로 `data/demo_video/_assets/face.y4m` 를 처음 한 번 만든다(얼굴 1명 점검 통과용).

## 실행 (interview 폴더, Git Bash)

```bash
# 1) 점검: LLM 호출 없음. 화면·선택자·가짜 카메라/마이크·쿠키 분리를 보고 /dev 를 10초 녹화
PYTHONUTF8=1 ../.venv/Scripts/python tools/demo_record.py --dry-check

# 2) 전체 녹화(1~7단계, 실제 LLM 호출)
PYTHONUTF8=1 ../.venv/Scripts/python tools/demo_record.py

# 3) 중간에 멈췄을 때: 같은 폴더의 state.json 으로 그 단계부터 이어서(D 를 다시 하지 않는다)
PYTHONUTF8=1 ../.venv/Scripts/python tools/demo_record.py --from-stage 5 --state data/demo_video/<YYYYMMDD-HHMM>/state.json

# 4) LLM 호출 수만 다시 세기(읽기 전용)
PYTHONUTF8=1 ../.venv/Scripts/python tools/demo_record.py --count-calls --state data/demo_video/<폴더>/state.json
```

선택: `--to-stage N`, `--headed`(창 보이기), `--slow 1.5`(쉬는 시간 배율), `--browser chrome`(설치된 Chrome 사용), `--base`, `--pdf`, `--fixture`.

## 결과 (`data/demo_video/<YYYYMMDD-HHMM>/`)

| 파일 | 내용 |
|---|---|
| `01_D_upload_confirm.webm` | 문서 올리기 → 편입 진행 → 문서 확인 |
| `02_D_staffing_publish.webm` | 인력 요청 검토(AI 직무만, 신입·주니어 1명씩 묶기, 필수 언어 Python) → 공고 초안 → 게시 |
| `03_apply.webm` | 채용 홈 → 지원하기 → 로그인 화면의 "시험 지원자로 시작"(N24) → 지원서 확인 → 동의 → 제출 |
| `04_S0_screening_admin_select.webm` | 날짜 넘기기(수정 마감 → 1차 평가 시작 = S0 실행) → 1차 서류 결정에서 합격 → 날짜 넘기기(1차 확정) → 지원자 화면 |
| `05_S1_coding.webm` | 응시 안내 → 코딩 1·2·3번 "모범 답안 채우기" → 제출(채점 게이지) → 다음 문제, 3번 준비 → 결과 → 관리자 코딩 결과 |
| `06_S2_interview.webm` | 사전 점검(동의·가짜 장치) → 질문 준비 → 10문항(+꼬리) "글로 답하기"로 모범 답안 제출 → 종료 |
| `07_S3_report_final.webm` | 화상 결과 → 보고서 대기 → 날짜 넘기기(전형 마감) → 종합 결과 → 최종 선발 합격 → 발표 확정·최종 안내 → 지원자 화면 |
| `<단계>.timeline.json` | 영상 시작부터의 초로 적은 사건(`events`)과 대기(`waits`: start·end·seconds·reason·trim) |
| `state.json` | `run_id`·`posting_code`·`public_id`·`application_id`, 단계 기록, 재시도, LLM 호출 수 |
| `storage.json` | 쿠키(관리자 `s2sess_admin`·지원자 `s2sess_app`). 이어서 할 때 다시 읽는다 |
| `<단계>_error.png` | 실패한 단계의 마지막 화면 |

화면 왼쪽 아래 자막이 **[관리자]**(파랑)·**[지원자]**(초록)로 지금 누구 화면인지 보여 준다.

## 예상 시간 (사내 qwen3:8b, 외부 claude-sonnet-5-5 기준 어림값)

| 단계 | 예상 | 긴 대기 |
|---|---|---|
| 01 D 올리기·확인 | 15~35분 | 문서 편입(읽기·분류·문서 생성), 코퍼스 반영·인력 요청 |
| 02 인력 요청·게시 | 3~8분 | 공고 초안 생성·게시 검사 |
| 03 지원 | 1~2분 | 없음 |
| 04 S0 | 3~10분 | 1차 평가 시작 버튼(그 요청 안에서 S0 가 돈다) |
| 05 S1 | 15~30분 | 모범 답안 타자·설명 생성, 채점, 3번 준비(최대 10분), 결과 정리 |
| 06 S2 | 30~70분 | 질문 준비, 문항마다 모범 답안 생성과 평가·꼬리 질문(1~4분) |
| 07 S3 | 5~20분 | 종합 보고서, 전형 마감(순위 확정) |
| **합계** | **약 1시간 15분 ~ 3시간** | |

## 비용 (실제 호출)

- **외부 LLM(Anthropic)**: 문서 편입 수십 번(긴 논문은 50번 넘게 나온 적 있음), 공고 초안·검사, S0 평가, 코딩 3번 출제·검증·리뷰, 코드 설명(모범 답안 채우기 3번), 화상 모범 답안(문항마다 1번), S3 보고서·순위. 전부 합쳐 대략 100~200번.
- **사내 모델(Ollama)**: 화상 질문·꼬리 질문·평가 등. 돈은 들지 않지만 시간이 든다.
- **외부 음성(ElevenLabs 무료 요금제)**: 화상 질문마다 한 번. 무료 한도를 쓴다.
- 끝나면 `state.json` 의 `llm_calls` 에 지원 건·문서 편입의 호출 수가 표마다 적힌다(`doc_runs.llm_calls`, `screening_llm_call`, `coding_llm_call`, `interview_llm_call`, `final_report_llm_call`).

## LangSmith 추적

도구는 추적을 켜거나 끄지 않는다. 서버가 `finalproject/.env` 대로 추적한다. **켜져 있으면 기밀(tier 1·2)·감정 호출의 본문까지 남는다**(`tracing.langsmith_full: true`). 켜고 끄는 것은 계정주가 한다.

## 긴 대기 잘라 내기

`timeline.json` 의 `waits` 중 `trim: true`(8초 이상) 구간이 잘라 낼 후보다. 예: ffmpeg 로 앞뒤만 남기기

```bash
# waits 의 start=812.4, end=1630.0 을 3초만 남기고 잘라 낸다
ffmpeg -i 01_D_upload_confirm.webm -filter_complex \
 "[0:v]trim=0:815,setpts=PTS-STARTPTS[a];[0:v]trim=1627,setpts=PTS-STARTPTS[b];[a][b]concat=n=2:v=1[v]" -map "[v]" -c:v libvpx-vp9 out.webm
```

영상은 페이지가 열린 때부터 찍히므로 `start`·`end` 는 그대로 영상의 초다(브라우저 시작 지연으로 1초 안쪽 어긋날 수 있다). 소리는 녹화되지 않는다.

## 알려진 한계

- **데모 DB 에 실제로 쌓인다**: 문서 편입(새 코퍼스 판), 새 공고, 시험 계정·지원 건·평가·결정. 되돌리려면 녹화 전 백업으로 되돌린다.
- **날짜 넘기기는 서버 전체의 날짜 작업(signals.daily)을 한 번 돌린다**: 다른 공고에 밀린 작업이 있으면 그것도 처리된다(녹화 전에 v_screen_start_due·보고서 빠진 건이 0 인지 확인).
- 번들 Chromium 은 상표가 "Chromium" 이라 사전 점검의 Chrome 확인을 못 넘는다. 도구가 시험 브라우저 안에서만 `navigator.userAgentData.brands` 에 "Google Chrome" 을 더한다. 싫으면 `--browser chrome`.
- 가짜 마이크는 삐 소리다. 답변은 "글로 답하기"로만 내므로 음성 인식은 시연되지 않는다. 얼굴 생체 대조·표정 수치 동의는 고르지 않는다(본인 확인 단계 건너뜀).
- 모범 답안이 3분 안에 오지 않으면 화면 타이머가 답변을 빈 채로 끝낼 수 있다(그 문항은 무응답 처리). 모범 답안 생성이 실패하면 도구가 짧은 대체 답변을 넣고 `state.json` 의 `retries` 에 적는다.
- 인력 요청에 AI 직무가 없거나, 신입·주니어 필수 요건이 없으면 2단계에서 멈춘다(화면에서 직무·요건을 바꿀 수 없음).
- 이어서 할 때 지원자 쿠키가 사라졌으면 `/api/test/login`(시험 지원 건 로그인)으로 다시 들어가는데, 이 쿠키로는 "내 지원 현황"이 열리지 않을 수 있다. `storage.json` 을 지우지 않는다.
- 로그인 화면의 "시험 지원자로 시작"은 지원하기에서 왔을 때(`/login?next=/jobs/<공고>/apply`) 그 공고에 지원시킨다. 시험 모드 전용 변경이다(`TestStartIn.posting_code`, `tests/test_accounts_apps.py::test_UI116_test_start_posting_override_for_demo_recording`).

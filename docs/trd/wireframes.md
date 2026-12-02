# 와이어프레임 모음

2026-11-15 기준(결정 N1~N91). 바뀌는 화면만 그림으로 그렸다. 화면마다 버튼·상태·오류 문구는 `화면-동작-정의서.md`에 있고, 요구사항은 `spec/09-화면.md`(통합 TRD 9장)에 있다.

- 그림은 설계용이다. 실제 화면 사진이 아니다. 실제 사진(수정 전 화면)은 `images/photo-*.png`다.
- 숫자·이름·날짜·파일 이름은 예시다. 공고 코드는 `JP-<직무>-<NN>`이 맞다.
- **그림과 글이 다르면 글이 우선이다.**
- 회사 이름은 정돌테크다. 사진에 옛 이름이 남아 있으면 정돌테크로 바꿔 만든다.

| 그림 | 화면 | 무엇이 바뀌나 | 만드는 단계 | 요구사항 |
|---|---|---|---|---|
| `wf-00-flow.png` | 전체 흐름 | D → 지원서 → S0 → S1 → S2 → S3, 사람이 결정하는 세 곳 | 0 | 1장 |
| `wf-CAN-002-social-signup.png` | CAN-002 회원가입 | Google로 처음 온 사람이 한 번만 거치는 화면 | 2 | UI-111~111e |
| `wf-CAN-003-login.png` | CAN-003 로그인 | Google 버튼 하나 + 이메일 로그인, 시험 모드의 "시험 지원자로 시작" | 2 | UI-111·UI-116~118 |
| `wf-CAN-005.png` | CAN-005 지원서 | PDF 올리기 → 자동 채움 → 확인·수정 → 제출 | 3 | UI-120~ |
| `wf-CAN-007-status.png` | CAN-007 지원 현황 | 일정 한 줄, 다음 할 일, 알림 | 4 | UI-140~ |
| `wf-CAN-010-coding.png` | CAN-010 코딩 테스트 | 서버 채점 결과, "실행하지 않음", 코드 설명 칸 | 7-1 | UI-150~158 |
| `wf-CAN-010-result.png` | CAN-010 코딩 결과 | 3번 제출 뒤 통과 수만 보이는 마지막 단계 | 7-1 | UI-159~159b |
| `wf-CAN-012.png` | CAN-012 화상 면접 | 면접관 음성, 다시 듣기, 글자 크기 | 9 | UI-171~ |
| `wf-ADM-022.png` | ADM-022 문서 올리기 | 올리기와 확인 대기 목록 | 6 | UI-210~215 |
| `wf-ADM-021.png` | ADM-021 인력 요청 검토 | 공고 나누기와 레벨별 인원 | 6 | UI-220~ |
| `wf-ADM-020.png` | ADM-020 공고 상세 | 날짜 7개 중 접수 마감만 입력, 시험 모드의 "다음 날짜로 넘기기" | 4, 6 | UI-230~237 |
| `wf-ADM-040-screening.png` | ADM-040 1차 서류 결정 | 기한 줄, 누를 때마다 저장되는 결정 | 4, 5 | UI-240~ |
| `wf-ADM-034-coding-result.png` | ADM-034 평가 결과 ① 코딩 | 위 네 칸, 문항별 결과, "이 문제가 나온 이유", 3번 준비 기록 | 8 | UI-258~268 |
| `wf-ADM-033-interview.png` | ADM-033 평가 결과 ② 화상 | 위 네 칸, 질문 흐름 한눈에, 문항표 | 8 | UI-279~279b |
| `wf-ADM-035-summary.png` | ADM-035 평가 결과 ③ 종합 | AI 추천(참고), 점수, 확인 필요, 강점·약점, 인재상 | 8 | UI-290~293 |
| `wf-ADM-042-final.png` | ADM-042 최종 합격 결정 | 기한 줄, 모집 인원 경고, 발표일까지 바꿀 수 있는 결정 | 4, 8 | UI-281~285 |

## 전체 흐름

![전체 흐름](images/wf-00-flow.png)

## 지원자 화면

![CAN-002 간편 가입](images/wf-CAN-002-social-signup.png)

![CAN-003 로그인](images/wf-CAN-003-login.png)

![CAN-005 지원서](images/wf-CAN-005.png)

![CAN-007 지원 현황](images/wf-CAN-007-status.png)

![CAN-010 코딩 테스트](images/wf-CAN-010-coding.png)

![CAN-010 코딩 결과](images/wf-CAN-010-result.png)

통과한 테스트 케이스 수만 보인다. 등급·3번 환산 점수·정답·케이스 내용은 보이지 않는다(N88).

![CAN-012 화상 면접](images/wf-CAN-012.png)

## 관리자 화면

![ADM-022 문서 올리기](images/wf-ADM-022.png)

![ADM-021 인력 요청 검토](images/wf-ADM-021.png)

![ADM-020 공고 상세](images/wf-ADM-020.png)

![ADM-040 1차 서류 결정](images/wf-ADM-040-screening.png)

![ADM-034 평가 결과 ① 코딩](images/wf-ADM-034-coding-result.png)

![ADM-033 평가 결과 ② 화상](images/wf-ADM-033-interview.png)

![ADM-035 평가 결과 ③ 종합](images/wf-ADM-035-summary.png)

담당자 결정은 이 화면에서 하지 않는다. 결정 상태와 ADM-042로 가는 링크만 보인다.

![ADM-042 최종 합격 결정](images/wf-ADM-042-final.png)

종합 점수와 순위 칸은 없다(R3). 합격 수가 모집 인원을 넘으면 경고만 보인다(N76).

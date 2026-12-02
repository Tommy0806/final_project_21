# 마이그레이션 0036 제안서 — 응시 접속 신호(heartbeat) (아직 아무것도 만들지 않았다)

루트 `CLAUDE.md` §2: DB 스키마 변경은 사람에게 먼저 묻는다. 승인·수정 후에만 `db_lab/sql/0036_*`(+ 내림)와 alembic 래퍼, 시험을 만든다. 계정주 결정 11-13(`impl_pkg/spec/90_open_items.md` OPEN-G5)을 구현하는 데 필요하다.

## 1. 지금 값 `exam.active_grace_minutes`(30)가 하는 일, 그리고 왜 바꾸는가
공고가 마감될 때(전형 마감·재량 마감) 응시 중(`coding`·`interview`)인 건이 남아 있으면, 스케줄러가 **마지막 활동이 30분 안이면 이번엔 불참으로 바꾸지 않는다.** 활동 = 세션 시작·코딩 제출·문제 배정·화상 문항 시각뿐이다.
- 문제 1: 코딩에서 입력(생각·작성)은 서버에 신호가 없어 **제출이 없으면 "조용한" 것으로 본다**(30분 넘게 푸는 사람이 끊긴 것으로 처리됨).
- 문제 2: 30분은 "끊김 판정"과 "기간 뒤 얼마나 더 기다릴지"를 한 값으로 섞었다. 활동이 30분 간격으로 계속되면 **기간이 끝난 뒤에도 무한정** 제외된다.

## 2. 결정 반영: 값 둘로 나누기 (모두 `config/settings.yaml`)
| 키 | 값 | 뜻 |
|---|---|---|
| `exam.inactive_minutes` | **5** | 접속 신호(heartbeat)가 이만큼 없으면 **끊김**. 코딩은 입력이 아니라 heartbeat 기준 |
| `exam.after_deadline_grace_minutes` | **30** | 기간 끝(전형 마감·재량 마감) 뒤 응시 중인 세션이 마칠 수 있는 **최대 추가 시간**. 넘으면 끊김으로 보고 D3(불참) |
| `exam.heartbeat_seconds` | **30** (제가 정한 값, 확인 요청) | 화면이 접속 신호를 보내는 간격. `inactive_minutes`보다 충분히 짧게 |

불참 대상 판정(스케줄러, `no_show_ids`) — 마감된 공고에서 상태가 `coding`·`interview`인 건이 아래 중 하나면 대상:
1. 마지막 접속 신호가 없거나 `inactive_minutes`보다 오래됨(= **끊김**, D3)
2. 현재 시각이 `closed_at + after_deadline_grace_minutes`를 넘음(= 추가 시간 소진, 접속 중이어도 끊김으로 봄)

둘 다 아니면(접속 신호가 살아 있고 추가 시간 안) 이번엔 제외. 안 열린 링크(`invite_sent`)는 그대로 대상.

## 3. 필요한 DB 변경 (0036)
```sql
-- 응시 접속 신호: 지원 건마다 한 줄, 마지막 신호 시각만 둔다(이력 없음, 영상·입력 내용 없음)
CREATE TABLE exam_heartbeat (
  application_id bigint PRIMARY KEY REFERENCES applications (application_id) ON DELETE CASCADE,
  phase          text NOT NULL CHECK (phase IN ('coding', 'interview')),
  last_seen_at   timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE exam_heartbeat IS '응시 중 접속 신호의 마지막 시각 (0036). 화면이 exam.heartbeat_seconds 마다 보낸다. 끊김·기간 뒤 추가 시간 판정에만 쓴다 — 점수·순위·상태 전이와 무관';

-- v_posting_close_due: last_activity_at(0035) 대신 last_seen_at 로 바꾼다 (칸을 줄이므로 DROP 후 다시 만든다. 이 뷰를 읽는 다른 뷰는 없다)
DROP VIEW v_posting_close_due;
CREATE VIEW v_posting_close_due AS
SELECT a.posting_code, posting_closed_at(a.posting_code) AS closed_at, a.application_id, a.status,
       (SELECT h.last_seen_at FROM exam_heartbeat h WHERE h.application_id = a.application_id) AS last_seen_at
FROM applications a
WHERE a.status IN ('invite_sent', 'coding', 'interview') AND posting_closed(a.posting_code);
```
- 내림(0036 → 0035): 신호 행이 있으면 지우지 않고 멈춤(`DOWN_0036_HAS_DATA`), 뷰를 0035 정의로 복원.
- 신호를 쓰는 곳(코드): `POST /api/exam/{app_id}/heartbeat`(응시 링크 토큰 확인, 같은 키 upsert `INSERT … ON CONFLICT (application_id) DO UPDATE`). 응시 안내·코딩·장치 점검·화상 화면이 `exam.heartbeat_seconds`마다 호출하고 `GET /exam/{id}/info`가 간격을 내려준다. 화면이 닫히거나 네트워크가 끊기면 신호가 멈춘다.
- `exam.active_grace_minutes`와 `v_posting_close_due.last_activity_at`은 없앤다(이번 제안서 승인 뒤 같은 변경에서).

## 4. 시험 (승인 뒤 구현)
- 접속 신호가 `inactive_minutes` 안: 기간 끝 뒤에도 제외 / 신호가 5분 넘게 없음: 대상(D3)
- 신호가 살아 있어도 `closed_at + after_deadline_grace_minutes`를 넘으면 대상(추가 시간 소진)
- 신호 없는 `coding`·`interview` 건: 대상(끊김), `invite_sent`: 대상
- heartbeat API: 토큰 없음 401·남의 건 403·상태가 응시 중이 아니면 409, upsert 후 같은 줄 갱신
- 두 값이 설정 파일에서 읽힌다(값을 바꾸면 판정이 바뀜)
- 0036 위·아래·위 왕복, 데이터가 있을 때 내림 거부

## 5. 대안(참고)
Redis 키(TTL = `inactive_minutes`)에 신호를 두는 방법도 있으나, 이 프로젝트에 Redis가 아직 연결되어 있지 않고 스케줄러 판정·시험을 한 곳(DB)에서 하려고 표를 제안한다.

## 6. 승인 요청
1. 0036 `exam_heartbeat` 표와 뷰 교체를 이대로 만들어도 되는지.
2. `exam.heartbeat_seconds` = 30 으로 둘지.
3. 승인되면 `exam.active_grace_minutes`·`last_activity_at`을 같은 작업에서 없애도 되는지(0035 뷰는 0036으로 대체되므로 0035 파일은 고치지 않음).

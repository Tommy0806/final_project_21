"""데모 공고 시드: 채용 홈에 접수 중인 다른 직무 공고 2개를 더한다(프론트엔드 신입 · AI 신입·주니어 묶음).
사용: DATABASE_URL=...interview python tools/seed_demo_postings.py     여러 번 돌려도 같다(이미 있으면 건너뛴다).
데모 DB 에만 쓴다. 시험 DB(interview_test)에는 쓰지 않는다. 날짜 7개는 접수 마감 하나에서 설정의 간격으로 계산한다(D 의 확정과 같은 함수)."""
import datetime as dt
import os
import pathlib
import sys

import psycopg

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from app.d.staffing import dates_from  # noqa: E402

DEMO = [
    # (공고 코드, 직무, 제목, 레벨, 레벨별 인원, 접수 마감까지 남은 일수, 묶음 방식)
    ("JP-FE-01", "FE", "프론트엔드 개발 신입 모집", ["신입"], {"신입": 2}, 7, "split"),
    ("JP-AI-01", "AI", "AI 개발 신입·주니어 모집", ["신입", "주니어"], {"신입": 1, "주니어": 2}, 12, "bundle"),
]
TEAM = {"FE": "프론트엔드팀", "AI": "AI연구팀"}
BODY = {
    "FE": "정돌테크 프론트엔드팀은 판독 화면, 드론 관제 화면, 결제 화면처럼 실수가 사람과 돈에 바로 닿는 화면을 만듭니다. 화면 상태가 서버와 어긋나지 않도록 경계의 약속을 먼저 맞추고, 문제가 생기면 원인까지 따라가 기록으로 남기는 분을 찾습니다.",
    "AI": "정돌테크 AI연구팀은 판독 보조와 드론 이상 탐지 모델을 만들고 운영합니다. 모델의 결과가 현장에서 어떻게 쓰이는지 직접 확인하고, 평가 결과가 좋지 않을 때도 숨기지 않고 기록하는 분을 찾습니다.",
}


def main() -> None:
    url = os.environ["DATABASE_URL"]
    if url.rstrip("/").endswith("interview_test"):
        raise SystemExit("시험 DB 에는 쓰지 않습니다. 데모 DB(interview)로 실행하세요.")
    now = dt.datetime.now(dt.timezone.utc)
    with psycopg.connect(url, autocommit=True) as c:
        for code, fam, title, levels, head, days, mode in DEMO:
            if c.execute("SELECT 1 FROM job_postings WHERE posting_code=%s", (code,)).fetchone():
                print(f"{code}: 이미 있음")
                continue
            ds = dates_from(now + dt.timedelta(days=days))
            c.execute("""INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,status,career_levels,corpus_version,headcount,level_mode,body,
                           coding_langs,coding_minutes,created_by,apply_until,edit_until,screen_start_at,screen_due_at,exam_from,close_at,announce_at,published_at)
                         VALUES(%s,%s,%s,%s,'TKT','open',%s,'1110c',%s,%s,%s,%s,%s,'system:seed_demo',%s,%s,%s,%s,%s,%s,%s,now())""",
                      (code, f"{TEAM[fam]} 정돌테크", title, fam, levels, sum(head.values()), mode, BODY[fam], ["python", "java"], 90,
                       ds["apply_until"], ds["edit_until"], ds["screen_start_at"], ds["screen_due_at"], ds["exam_from"], ds["close_at"], ds["announce_at"]))
            c.execute("ALTER TABLE posting_levels DISABLE TRIGGER posting_levels_lock")          # 레벨별 인원 행은 게시 뒤 잠긴다: 시드는 한 번만 넣는다
            try:
                for lv in levels:
                    c.execute("INSERT INTO posting_levels(posting_code,level,headcount) VALUES(%s,%s,%s)", (code, lv, head[lv]))
            finally:
                c.execute("ALTER TABLE posting_levels ENABLE TRIGGER posting_levels_lock")
            print(f"{code}: 만들었습니다 ({title}, 접수 마감까지 {days}일)")
        n = c.execute("UPDATE job_postings SET headcount=2 WHERE posting_code IN ('JP-BE-01','JP-BE-03') AND headcount IS NULL").rowcount    # 기존 데모 백엔드 공고: 카드에 모집 인원이 보이게
        print(f"백엔드 데모 공고 모집 인원 채움: {n}건")


if __name__ == "__main__":
    main()

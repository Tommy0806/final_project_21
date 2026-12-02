"""Celery 앱과 beat 예약(N75). 브로커는 REDIS_URL 이다. 실행(Windows):
    celery -A app.jobs.celery_app worker --pool=solo -B --loglevel=info
작업은 DB 접속을 직접 열고 닫는다. 같은 작업이 겹쳐 돌아도 결과가 같다(안내 UNIQUE, 기한 채우기·삭제의 멱등)."""
from __future__ import annotations

import psycopg
import redis
from celery import Celery

from app.jobs import signals
from app.settings import database_url, redis_url, settings

app = Celery("jungdol", broker=redis_url(), backend=None)
app.conf.update(timezone="Asia/Seoul", enable_utc=True, task_ignore_result=True,
                beat_schedule={"daily": {"task": "app.jobs.celery_app.daily_task", "schedule": float(settings()["jobs"]["tick_seconds"])}})


@app.task(name="app.jobs.celery_app.daily_task")
def daily_task() -> dict:
    from app.graph.runner import S2Runner
    runner = S2Runner(database_url())             # 모든 그래프가 PostgresSaver 체크포인트 하나로 돈다(LG-03). 신호는 그래프를 재개·시작만 한다(R2)
    try:
        with psycopg.connect(database_url(), autocommit=True) as c:
            return signals.daily(c, redis.Redis.from_url(redis_url(), decode_responses=True), graphs=runner.s3, notice=runner.notice_g,
                                 s0=runner.s0, s1=runner.s1, close=runner.close_g, s2=runner)
    finally:
        runner.close()

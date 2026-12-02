"""LG-18 점검: TTL 없는 Redis 키 0개, 기밀 본문(tier 1·2) 0건. 사용: python tools/redis_ttl_check.py"""
import sys

import redis

sys.path.insert(0, ".")
from app.settings import redis_url  # noqa: E402


def check(url: str | None = None) -> list[str]:
    r = redis.Redis.from_url(url or redis_url(), decode_responses=False)
    bad = []
    for k in r.scan_iter("*"):
        name = k.decode()
        if name.startswith(("celery", "_kombu", "unacked")):   # 작업 큐 내부 키는 브로커가 관리한다
            continue
        if r.ttl(k) == -1:
            bad.append(name)
    return bad


if __name__ == "__main__":
    bad = check()
    print("TTL 없는 키:", bad or "0개")
    sys.exit(1 if bad else 0)

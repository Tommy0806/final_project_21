"""설정 읽기: config/settings.yaml + 환경변수. 기준값은 여기서만 읽는다(R8)."""
import os
import pathlib
from functools import lru_cache

import yaml
from dotenv import load_dotenv

ROOT = pathlib.Path(__file__).resolve().parent.parent  # interview/
# 접속 주소·키는 interview/.env 에서 환경변수로만 읽는다. 이미 설정된 환경변수가 우선한다(override=False).
for _p in (ROOT / ".env", ROOT.parent / ".env"):   # interview/.env 우선, 없으면 저장소 루트 .env
    load_dotenv(_p, override=False)


@lru_cache
def settings() -> dict:
    with open(ROOT / "config" / "settings.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def database_url() -> str:
    return os.environ["DATABASE_URL"]


def redis_url() -> str:
    return os.environ["REDIS_URL"]

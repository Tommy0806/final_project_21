"""재개 값 스키마(LG-33). 형식이 틀리면 API 가 거절한다(4xx). phase 가 다르면 무시하고 flags 에 기록한다(LG-32)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class DeviceResume(BaseModel):
    phase: Literal["S2"]
    ok: bool
    error_code: str | None = None          # 오류 코드별 고정 안내문(IV-01)
    detail: dict = Field(default_factory=dict)


class AnswerResume(BaseModel):
    phase: Literal["S2"]
    item: int
    status: Literal["ok", "timeout", "silent", "no_stt"]   # FR-76
    text: str = ""
    source: Literal["voice", "text"] = "voice"             # 답변 출처는 기록만(R6)
    input_ms: int | None = None
    raw: str | None = None                                 # 인식 원본(고치기 전). 기록만(R6)
    edit_ratio: float | None = None                        # 수정률 0~1. 기록만(R6)


class StaffResume(BaseModel):
    phase: Literal["S2"]
    signal: Literal["T35"]                  # 전형 마감 날짜 신호 — 상태는 그래프 노드가 바꾼다(R2)


SCHEMAS = {"device_check": DeviceResume, "ask": AnswerResume, "wait_staff": StaffResume}

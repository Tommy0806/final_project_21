"""S3 judge 출력 스키마(S3-21). 점수·등급 숫자는 이 스키마에 칸이 없다(R3, S3-20)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

MATCH = Literal["일치", "이력서보다 낮음", "이력서에 없음", "해당 없음"]
LABEL = Literal["드러남", "일부", "근거 없음"]
CONCLUSION = Literal["recommend", "extra_interview", "not_recommend"]


class Ref(BaseModel):
    src: Literal["turn", "resume", "coding", "handoff"]
    id: str
    quote: str | None = None


class Point(BaseModel):
    text: str
    refs: list[Ref] = Field(default_factory=list)
    repeated: bool = False
    algo_types: list[str] = Field(default_factory=list)
    resume_match: MATCH | None = None


class TalentItem(BaseModel):
    talent_id: str
    label: LABEL
    text: str
    refs: list[Ref] = Field(default_factory=list)


class FinalJudge(BaseModel):
    tech_strengths: list[Point] = Field(default_factory=list)
    tech_weaknesses: list[Point] = Field(default_factory=list)
    nontech: list[TalentItem] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    overall: str = ""
    conclusion: CONCLUSION | None = None
    conclusion_reason: str = ""
    conclusion_refs: list[Ref] = Field(default_factory=list)
    followup_questions: list[str] = Field(default_factory=list)

"""LangSmith 추적(10단계, LG-60·LG-61·NF-52·NF-53·RC-24).
- 추적을 보낼지는 환경변수(LANGSMITH_TRACING, 옛 이름 LANGCHAIN_TRACING_V2)가 정한다. 값은 finalproject/.env 에 두고 계정주가 켜고 끈다.
- 무엇을 남길지는 설정 `tracing.langsmith_full` 하나가 정한다(R8, 코드 수정 없이 켜고 끈다).
  켜짐: 모든 LLM 호출의 입력·출력(기밀 tier 1·2 포함, N49·N54). 꺼짐: tier 1·2 가 든 호출의 입력·출력은 남기지 않는다.
- LLM 호출은 전부 라우터를 지나므로(NF-01) 라우터에서만 이 모듈을 부른다. 그래프 실행에는 graph_config 로 단계·지원 건 태그를 붙인다(LG-60).
- 태그·메타데이터에는 번호(지원 건·세션·문항·문서 작업)만 넣는다. 이름·연락처 같은 개인정보는 넣지 않는다(NF-53)."""
from __future__ import annotations

import logging
import os
from contextlib import contextmanager

from app.settings import settings

log = logging.getLogger("trace")
HIDDEN = "[추적 제외: tier 1·2 호출 (tracing.langsmith_full=false)]"
_ON = ("1", "true", "yes")


def enabled() -> bool:
    """추적을 보내는가(환경변수). 꺼져 있으면 LangSmith 로 아무것도 가지 않는다."""
    return any((os.environ.get(k) or "").strip().lower() in _ON for k in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"))


def full() -> bool:
    """기밀·감정까지 남기는 시험 판 설정인가(tracing.langsmith_full)."""
    return bool((settings().get("tracing") or {}).get("langsmith_full"))


def hidden(min_tier: int) -> bool:
    """이 호출의 입력·출력을 추적에서 뺄까. 꺼진 판에서는 tier 1·2 호출을 뺀다(LG-61, RC-24)."""
    return not full() and min_tier in (1, 2)


def startup_notice() -> str | None:
    """서버가 뜰 때 남길 경고 한 줄(10단계 4번). 추적이 꺼져 있으면 None."""
    if not enabled():
        return None
    if full():
        return "LangSmith 추적이 켜져 있습니다: 모든 LLM 호출의 입력·출력(기밀 tier 1·2 포함)이 기록됩니다. 실제 회사 문서·실제 지원자를 받기 전에 끄세요(tracing.langsmith_full=false)."
    return "LangSmith 추적이 켜져 있습니다: tier 1·2 호출의 입력·출력은 남기지 않습니다(tracing.langsmith_full=false)."


def graph_config(cfg: dict, phase: str, **ids) -> dict:
    """그래프 실행 설정에 추적 태그를 붙인다(LG-60). 노드마다 같은 태그·메타데이터가 이어진다. 추적이 꺼져 있어도 붙여 두면 해가 없다."""
    ids = {k: v for k, v in ids.items() if v is not None}
    cfg = dict(cfg)
    cfg["run_name"] = cfg.get("run_name") or f"{phase}"
    cfg["tags"] = list(cfg.get("tags") or []) + [f"phase:{phase}"] + [f"{k}:{v}" for k, v in ids.items()]
    cfg["metadata"] = {**(cfg.get("metadata") or {}), "phase": phase, **ids}
    return cfg


class _Noop:
    def end(self, output=None, **meta) -> None:
        pass


class _Run:
    def __init__(self, rt, hide: bool):
        self.rt, self.hide = rt, hide

    def end(self, output=None, **meta) -> None:
        if meta:
            self.rt.add_metadata({k: v for k, v in meta.items() if v is not None})
        self.rt.end(outputs={"output": HIDDEN if self.hide else output})


@contextmanager
def llm_run(name: str, inputs: dict, *, min_tier: int, tags: list[str] | None = None, metadata: dict | None = None):
    """LLM 호출 하나를 추적 한 줄로 남긴다. 그래프 노드 안에서 부르면 그 노드 밑에 붙는다.
    예외가 나면 LangSmith 가 오류로 기록하고 예외는 그대로 올라간다."""
    if not enabled():
        yield _Noop()
        return
    from langsmith.run_helpers import trace

    hide = hidden(min_tier)
    md = {k: v for k, v in (metadata or {}).items() if v is not None}
    md.update({"min_tier": min_tier, "inputs_hidden": hide})
    with trace(name=name, run_type="llm", inputs={"input": HIDDEN} if hide else inputs, tags=tags or [], metadata=md) as rt:
        yield _Run(rt, hide)

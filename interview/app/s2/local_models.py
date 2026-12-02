"""서버 안 모델(CE, NLI). 외부 호출 없음(NF-06). 처음 쓸 때 내려받아 올린다.
- CE: bge-reranker-v2-m3 (질문, 답변) 관련성 0~1. 분기에만 쓰고 점수에는 더하지 않는다(FR-81).
- NLI: TRD 에 모델 이름이 없다 → 설정 models.nli 가 비어 있으면 없는 것으로 보고 None. 장애 때와 같은 경로로 진행한다(IV-43)."""
from __future__ import annotations

from functools import lru_cache

from app.settings import settings


@lru_cache
def _ce():
    from sentence_transformers import CrossEncoder

    return CrossEncoder(settings()["models"]["ce"])


def ce_score(question: str, answer: str) -> float | None:
    """입력 순서는 (질문, 답변)이다(FR-81). 모델이 없으면 None(호출한 쪽이 기록한다)."""
    try:
        # CrossEncoder.predict 는 단일 라벨 모델에서 이미 시그모이드를 적용한 0~1 값을 돌려준다. 다시 씌우지 않는다.
        return float(_ce().predict([(question, answer)])[0])
    except Exception:  # noqa: BLE001
        return None


@lru_cache
def _nli():
    name = settings()["models"].get("nli")
    if not name:
        return None
    from sentence_transformers import CrossEncoder

    return CrossEncoder(name)


def nli(premise: str, hypothesis: str) -> dict | None:
    """{'contradiction','entailment','neutral'} 확률. 없거나 장애면 None."""
    try:
        m = _nli()
        if m is None:
            return None
        import numpy as np

        logits = np.asarray(m.predict([(premise, hypothesis)])[0], dtype=float)
        e = np.exp(logits - logits.max())
        p = e / e.sum()
        # 라벨 순서는 모델 설정을 따른다(이 모델은 0=entailment, 1=neutral, 2=contradiction).
        id2label = {int(k): str(v).lower() for k, v in m.config.id2label.items()}
        out = {id2label[i]: float(p[i]) for i in range(len(p))}
        return {"contradiction": out["contradiction"], "entailment": out["entailment"], "neutral": out["neutral"]}
    except Exception:  # noqa: BLE001
        return None

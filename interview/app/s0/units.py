"""S0 split_store(S0-02~04): 평가 시작 때 확정본으로 한 번만 만든다. 100자 이상 항목만 검색 단위가 되고, 가린 뒤 요약(원문의 70% 이하) → bge-m3 벡터.
요약이 두 번 검사에 걸리면 원문(가린 글)을 벡터로 쓰고 original_fallback 으로 표시한다(검색에서 빠지지 않는다).
100자 미만 항목은 검색하지 않고 프롬프트에만 들어간다(S0-03)."""
from __future__ import annotations

import ollama
import psycopg

from app.llm import router
from app.prompts import s0 as P
from app.s0 import common
from app.settings import settings

MIN_CHARS = 100
SUMMARY_RATIO = 0.7


def embed(texts: list[str]) -> list[list[float]]:
    return ollama.embed(model=settings()["corpus"]["embed_model"], input=texts)["embeddings"]


def _summarize(conn: psycopg.Connection, aid: int, blind: common.Blind, text: str) -> tuple[str | None, int]:
    limit = int(len(text) * SUMMARY_RATIO)
    calls = 0
    for attempt in (1, 2):
        prompt = P.SUMMARY.format(limit=limit, text=text)
        if blind.leaked(prompt):                                           # PII_IN_TEXT: 보내지 않는다(원문 낱말은 기록하지 않는다)
            return None, calls
        calls += 1
        try:
            out = router.call(conn, 0, None, "s0_summary", prompt, 3, pii=blind.terms, max_tokens=900, screen_app=aid, node="summary", attempt=attempt, meta={"attempt": attempt})
        except (router.AuthError, router.LeakError, router.RateLimited):          # 호출 한도는 원문 대체로 넘기지 않고 일괄 평가의 재시도 큐로(NF-35)
            raise
        except Exception:  # noqa: BLE001  호출 실패·잘림은 같은 재시도 규칙을 쓴다
            continue
        s = str(out.get("summary", "")).strip()
        if s and len(s) <= limit and not blind.leaked(s):
            return s, calls
    return None, calls


def build(conn: psycopg.Connection, application_id: int, phase: str = "S0", extra_items: list[dict] | None = None) -> dict:
    """검색 단위를 만든다. 이미 있으면(확정본으로 한 번만) 다시 만들지 않는다."""
    if phase == "S0" and conn.execute("SELECT 1 FROM resume_text_units WHERE application_id=%s AND phase='S0' LIMIT 1", (application_id,)).fetchone():
        return {"built": 0, "skipped": True}
    ex, blind = common.load_resume(conn, application_id)
    rev = conn.execute("SELECT revision FROM resumes WHERE application_id=%s ORDER BY revision DESC LIMIT 1", (application_id,)).fetchone()[0]
    its = extra_items if extra_items is not None else common.items(ex, blind)
    rows, texts_to_embed, calls, fallbacks = [], [], 0, 0
    for it in its:
        text = it["text"]
        n = len(text)
        if n < MIN_CHARS:
            rows.append((it, "short", None, None))
            continue
        s, c = _summarize(conn, application_id, blind, text)
        calls += c
        if s is None:
            fallbacks += 1
            rows.append((it, "original_fallback", None, text))
            texts_to_embed.append(text)
        else:
            rows.append((it, "ok", s, s))
            texts_to_embed.append(s)
    vecs = embed(texts_to_embed) if texts_to_embed else []
    vi = 0
    model = settings()["corpus"]["embed_model"]
    for it, status, summary, emb_text in rows:
        vec = None
        if emb_text is not None:
            vec = str(vecs[vi])
            vi += 1
        conn.execute(
            """INSERT INTO resume_text_units(application_id,source_field,source_ord,phase,original,char_len,summary,summary_status,summary_model,summary_prompt_ver,
                 embedding,embed_model,revision) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,%s,%s)
               ON CONFLICT(application_id,source_field,source_ord,phase) DO NOTHING""",
            (application_id, it["field"], it["ord"], phase, it["text"], len(it["text"]), summary, status, settings()["llm"]["external"]["model"] if summary else None,
             P.SUMMARY_VERSION if summary else None, vec, model if vec else None, rev))
    return {"built": len(rows), "search_units": len(texts_to_embed), "summary_calls": calls, "original_fallback": fallbacks, "skipped": False}


def units(conn: psycopg.Connection, application_id: int, phase: str = "S0") -> list[dict]:
    return [{"unit_id": r[0], "field": r[1], "ord": r[2], "text": r[3], "status": r[4], "original": r[5]} for r in conn.execute(
        """SELECT unit_id,source_field,source_ord,coalesce(summary,original),summary_status,original FROM resume_text_units
           WHERE application_id=%s AND phase=%s AND summary_status<>'short' ORDER BY unit_id""", (application_id, phase)).fetchall()]

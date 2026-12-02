"""RC-47: 문서와 질의의 임베딩 모델이 다르면 섞어 비교하지 않는다(embed_model_mismatch).
- 문서 쪽 모델 이름은 청크마다 기록되어 있다(doc_chunks.embed_model, 이력서 검색 단위는 resume_text_units.embed_model).
- 질의 쪽 모델은 질의를 임베딩하는 설정값(corpus.embed_model)이다. 모델 이름이 기록되지 않은 벡터(NULL)는 모델을 모르므로 다른 모델로 본다.
- 공용 검색 함수(app/rag/search.py)는 query_model() 과 다른 모델의 청크 벡터를 벡터 비교에서 빼고 뺀 수를 남긴다(11-23). 1차(S0)는 check_corpus 로 멈춘다."""
from __future__ import annotations

import psycopg

from app.settings import settings

CODE = "embed_model_mismatch"


class EmbedModelMismatch(RuntimeError):
    code = CODE


def query_model() -> str:
    return settings()["corpus"]["embed_model"]


def same_model(stored: str | None) -> bool:
    return stored is not None and stored == query_model()


def corpus_models(conn: psycopg.Connection, application_id: int) -> set[str | None]:
    """지원 건의 공고 판(R11) 안에서 벡터가 있는 청크의 임베딩 모델 이름들."""
    return {r[0] for r in conn.execute(
        """SELECT DISTINCT c.embed_model FROM doc_chunks c JOIN corpus_versions cv ON cv.corpus_version=c.first_version
           WHERE c.embedding IS NOT NULL AND cv.seq <= (SELECT v.seq FROM applications a JOIN job_postings p USING(posting_code)
                                                        JOIN corpus_versions v ON v.corpus_version=p.corpus_version WHERE a.application_id=%s)""",
        (application_id,)).fetchall()}


def check_corpus(conn: psycopg.Connection, application_id: int) -> None:
    """판 안의 청크 벡터가 질의 모델과 다른 모델로 만들어졌으면 멈춘다(섞어 비교하지 않는다)."""
    other = {m for m in corpus_models(conn, application_id) if not same_model(m)}
    if other:
        raise EmbedModelMismatch(f"{CODE}: 질의 {query_model()} ≠ 청크 {sorted(str(m) for m in other)}")

"""코퍼스 적재: python -m app.rag.loader [--check] [--corpus-version 1110c]
- 씨앗(corpus/)은 읽기만 한다. 운영 폴더(data/corpus)로 복사한 뒤 거기서 적재한다.
- 판 이름은 필수이고 중복 불가(CORPUS_VERSION_EXISTS, DB-20). 적재 뒤 chunk_versions 에 쌓는다(DB-21).
- 임베딩은 bge-m3(1024차원)를 Ollama 로 만든다. embed_model 을 청크마다 저장한다(DB-13)."""
from __future__ import annotations

import argparse
import pathlib
import shutil

import ollama
import psycopg

from app.rag.corpus_parse import Doc, parse_dir, validate
from app.settings import ROOT, database_url, settings

PRODUCTS = ["MED", "DRN", "TKT", "PAY", "FAC", "CSB", "COMMON"]


def _stage_runtime(seed: pathlib.Path, runtime: pathlib.Path) -> pathlib.Path:
    runtime.mkdir(parents=True, exist_ok=True)
    for p in seed.glob("*.md"):
        shutil.copy2(p, runtime / p.name)
    return runtime


def _embed(model: str, texts: list[str]) -> list[list[float]]:
    return ollama.embed(model=model, input=texts)["embeddings"]


def load(corpus_version: str, check_only: bool = False) -> dict:
    cfg = settings()["corpus"]
    seed = (ROOT / cfg["seed_dir"]).resolve()
    src = seed if check_only else _stage_runtime(seed, ROOT / cfg["runtime_dir"])
    docs: list[Doc] = parse_dir(src)
    errs = validate(docs)
    n_chunks = sum(len(d.chunks) for d in docs)
    if errs or check_only:
        return {"docs": len(docs), "chunks": n_chunks, "errors": errs}

    model, batch = cfg["embed_model"], cfg["embed_batch"]
    with psycopg.connect(database_url()) as c, c.cursor() as cur:
        cur.execute("SELECT 1 FROM corpus_versions WHERE corpus_version=%s", (corpus_version,))
        if cur.fetchone():
            raise RuntimeError("CORPUS_VERSION_EXISTS")
        cur.execute("SELECT coalesce(max(seq),0)+1 FROM corpus_versions")
        seq = cur.fetchone()[0]
        for code in PRODUCTS:
            cur.execute("INSERT INTO products(code,name,is_public) VALUES(%s,%s,true) ON CONFLICT DO NOTHING", (code, code))
        cur.execute("INSERT INTO corpus_versions(corpus_version,chunk_count,note,seq) VALUES(%s,%s,%s,%s)",
                    (corpus_version, n_chunks, "seed load", seq))
        # paired_doc FK 때문에 문서 행을 먼저 모두 넣고 paired_doc 은 나중에 채운다
        for d in docs:
            cur.execute(
                """INSERT INTO company_docs(doc_id,doc_type,title,tier,topic,disclosure,status,stages,source_file,raw_text,forbid_status)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (d.doc_id, d.doc_type, d.title, d.tier, d.topic, d.disclosure, d.status, d.stages, d.source_file,
                 "\n\n".join(ch.text for ch in d.chunks), "confirmed" if d.tier in (1, 2) else "none"))
        for d in docs:
            if d.paired_doc:
                cur.execute("UPDATE company_docs SET paired_doc=%s WHERE doc_id=%s", (d.paired_doc, d.doc_id))
        flat = [(d, ch) for d in docs for ch in d.chunks]
        for i in range(0, len(flat), batch):
            part = flat[i:i + batch]
            vecs = _embed(model, [f"{ch.heading}\n{ch.text}" for _, ch in part])
            for (d, ch), v in zip(part, vecs):
                cur.execute(
                    """INSERT INTO doc_chunks(chunk_id,doc_id,ord,sec,heading,topic,dept,level,ct_band,related,forbid,
                         chunk_text,embed_text,embedding,embed_model,algo,first_version,section_visibility,visibility_source)
                       VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,%s,%s,%s,%s,%s)""",
                    (ch.chunk_id, d.doc_id, ch.ord, ch.sec, ch.heading, ch.topic, ch.dept, ch.level, ch.ct_band,
                     ch.related, ch.forbid, ch.text, f"{ch.heading}\n{ch.text}", str(v), model, ch.algo, corpus_version,
                     ch.visibility, "title_rule" if ch.visibility else None))
                cur.execute(
                    """INSERT INTO chunk_versions(corpus_version,chunk_id,doc_id,doc_type,tier,stages,disclosure,sec,heading,chunk_text)
                       VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (corpus_version, ch.chunk_id, d.doc_id, d.doc_type, d.tier, d.stages, d.disclosure, ch.sec, ch.heading, ch.text))
            print(f"  embedded {min(i + batch, len(flat))}/{len(flat)}", flush=True)
        c.commit()
    return {"docs": len(docs), "chunks": n_chunks, "errors": []}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus-version", default=settings()["corpus"]["version"])
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    print(load(a.corpus_version, a.check))

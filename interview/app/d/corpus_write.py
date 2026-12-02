"""코퍼스에 쓰기(2.6절): 쓰는 경로는 하나다. ① 잠금 ② 기준 검증 ③ 스냅샷 ④ 쓰기(운영 폴더에만) ⑤ 검증 ⑥ 판 올림 ⑦ DB 적재 ⑧ 잠금 해제.
- 실패하면 스냅샷으로 되돌리고 DB 도 원상복구한다(DOC-52·53): 코퍼스에만 있고 DB 에 없는 문서가 생기지 않는다.
- 이미 있는 문서 ID 는 거부한다(DOC_ID_EXISTS, DOC-59). 코퍼스 씨앗(`corpus/`)은 건드리지 않는다(DOC-58).
- 잠금은 DB 의 corpus_lock 한 줄이다. 잠금 중이면 '다른 작업이 코퍼스를 쓰는 중'으로 거절한다(DOC-51).
- 쓴 문서는 '확인 대기'다: company_docs.run_id 가 doc_runs 를 가리키고, 담당자가 확인하기 전에는 검색에 나오지 않는다(DOC-56)."""
from __future__ import annotations

import os
import pathlib
import shutil
import tempfile

import psycopg

from app.d import verify as DV
from app.rag import corpus_parse as cp
from app.rag.loader import _embed
from app.settings import ROOT, database_url, settings


class CorpusBusy(RuntimeError):
    pass


class CorpusWriteFailed(RuntimeError):
    def __init__(self, stage: str, errors: list[str]):
        super().__init__(f"{stage}: {errors[:3]}")
        self.stage, self.errors = stage, errors


def runtime_dir() -> pathlib.Path:
    return (ROOT / settings()["corpus"]["runtime_dir"]).resolve()


def ensure_runtime() -> pathlib.Path:
    """처음 적재할 때 씨앗을 운영 폴더로 복사한다. 운영 폴더를 지우면 씨앗에서 다시 시작한다(DOC-58)."""
    rd = runtime_dir()
    if not rd.exists() or not any(rd.glob("*.md")):
        rd.mkdir(parents=True, exist_ok=True)
        seed = (ROOT / settings()["corpus"]["seed_dir"]).resolve()
        for p in seed.glob("*.md"):
            shutil.copy2(p, rd / p.name)
    return rd


def acquire(conn: psycopg.Connection, holder: str) -> None:
    n = conn.execute("UPDATE corpus_lock SET holder=%s, locked_at=now() WHERE id=1 AND holder IS NULL", (holder,)).rowcount
    if not n:
        raise CorpusBusy("다른 작업이 코퍼스를 쓰는 중입니다")


def release(conn: psycopg.Connection, holder: str) -> None:
    conn.execute("UPDATE corpus_lock SET holder=NULL, locked_at=NULL WHERE id=1 AND holder=%s", (holder,))


def next_version(conn: psycopg.Connection) -> str:
    base = settings()["corpus"]["version"]
    n = conn.execute("SELECT count(*) FROM corpus_write_log WHERE status='applied'").fetchone()[0] + 1
    v = f"{base}+d{n}"
    while conn.execute("SELECT 1 FROM corpus_versions WHERE corpus_version=%s", (v,)).fetchone():
        n += 1
        v = f"{base}+d{n}"
    return v


def snapshot(rd: pathlib.Path) -> pathlib.Path:
    snap = pathlib.Path(tempfile.mkdtemp(prefix="corpus-snap-"))
    for p in rd.glob("*.md"):
        shutil.copy2(p, snap / p.name)
    return snap


def restore(snap: pathlib.Path, rd: pathlib.Path) -> None:
    """스냅샷으로 되돌린다: 운영 폴더를 스냅샷과 바이트 단위로 같게 만든다."""
    for p in rd.glob("*.md"):
        if not (snap / p.name).exists():
            p.unlink()
    for p in snap.glob("*.md"):
        shutil.copy2(p, rd / p.name)


def _insert(conn: psycopg.Connection, docs: list[cp.Doc], version: str, run_id: int | None, source: str) -> int:
    cfg = settings()["corpus"]
    model, batch = cfg["embed_model"], cfg["embed_batch"]
    seq = conn.execute("SELECT coalesce(max(seq),0)+1 FROM corpus_versions").fetchone()[0]
    n_chunks = sum(len(d.chunks) for d in docs)
    for d in docs:                                                           # 제품 코드는 기존 코드와 겹치지 않거나 같은 제품이어야 하고, 새 제품은 products 에 is_public=false 로 등록한다(DOC-34)
        if d.topic and not conn.execute("SELECT 1 FROM products WHERE code=%s", (d.topic,)).fetchone():
            conn.execute("INSERT INTO products(code,name,is_public,source_doc,created_by) VALUES(%s,%s,false,%s,'system:doc_agent')", (d.topic, d.topic, d.doc_id))
    conn.execute("INSERT INTO corpus_versions(corpus_version,chunk_count,note,seq) VALUES(%s,%s,%s,%s)", (version, n_chunks, source, seq))
    for d in docs:
        conn.execute(
            """INSERT INTO company_docs(doc_id,doc_type,title,tier,topic,disclosure,status,stages,source_file,raw_text,forbid_status,run_id)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (d.doc_id, d.doc_type, d.title, d.tier, d.topic, d.disclosure, d.status, d.stages, d.source_file, "\n\n".join(c.text for c in d.chunks),
             "proposed" if d.tier in (1, 2) else "none", run_id))
    for d in docs:
        if d.paired_doc:
            conn.execute("UPDATE company_docs SET paired_doc=%s WHERE doc_id=%s", (d.paired_doc, d.doc_id))
    flat = [(d, ch) for d in docs for ch in d.chunks]
    for i in range(0, len(flat), batch):
        part = flat[i:i + batch]
        vecs = _embed(model, [f"{ch.heading}\n{ch.text}" for _, ch in part])
        for (d, ch), v in zip(part, vecs):
            conn.execute(
                """INSERT INTO doc_chunks(chunk_id,doc_id,ord,sec,heading,topic,dept,level,ct_band,related,forbid,chunk_text,embed_text,embedding,embed_model,algo,first_version,
                     section_visibility,visibility_source) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::vector,%s,%s,%s,%s,%s)""",
                (ch.chunk_id, d.doc_id, ch.ord, ch.sec, ch.heading, ch.topic, ch.dept, ch.level, ch.ct_band, ch.related, ch.forbid, ch.text, f"{ch.heading}\n{ch.text}",
                 str(v), model, ch.algo, version, ch.visibility, "title_rule" if ch.visibility else None))
            conn.execute(
                """INSERT INTO chunk_versions(corpus_version,chunk_id,doc_id,doc_type,tier,stages,disclosure,sec,heading,chunk_text) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (version, ch.chunk_id, d.doc_id, d.doc_type, d.tier, d.stages, d.disclosure, ch.sec, ch.heading, ch.text))
    # 판은 그 시점에 보이는 청크 전체의 스냅샷이다(DB-21). 이전 판에서 들어온 청크도 새 판에 쌓아야 이 판에 고정된 공고의 근거 기록(판, 청크)이 가리킬 수 있다(DB-22).
    conn.execute(
        """INSERT INTO chunk_versions(corpus_version,chunk_id,doc_id,doc_type,tier,stages,disclosure,sec,heading,chunk_text)
           SELECT %s, c.chunk_id, c.doc_id, d.doc_type, d.tier, d.stages, d.disclosure, c.sec, c.heading, c.chunk_text
           FROM doc_chunks c JOIN company_docs d USING(doc_id) JOIN corpus_versions cv ON cv.corpus_version=c.first_version
           WHERE cv.seq < %s AND (d.superseded_from_version IS NULL OR %s < (SELECT v.seq FROM corpus_versions v WHERE v.corpus_version=d.superseded_from_version))
           ON CONFLICT DO NOTHING""", (version, seq, seq))
    return n_chunks


def apply_docs(url: str, run_id: int | None, docs: list[dict], *, source: str, fail_at: str | None = None) -> dict:
    """docs: [{doc_id, markdown, file}]. 성공하면 {applied, version, chunks, steps}. 실패하면 CorpusWriteFailed(되돌린 뒤).
    fail_at 은 시험이 단계별 실패를 주입하는 값이다(verify|write|db)."""
    holder = f"run:{run_id}" if run_id is not None else "manual"
    steps: list[str] = []
    rd = ensure_runtime()
    snap = None
    version = None
    ctl = psycopg.connect(url, autocommit=True)                            # 잠금·판 기록용(작업 트랜잭션과 따로)
    try:
        acquire(ctl, holder)
        steps.append("lock")
        try:
            parsed: list[cp.Doc] = []
            for d in docs:
                got = DV.parse_text(d["markdown"], d["file"])
                parsed += got
            errs = DV.check_docs(ctl, parsed)                              # ② 기준 검증: 실패하면 아무것도 쓰지 않는다
            if fail_at == "verify":
                errs = errs + ["injected"]
            if errs:
                raise CorpusWriteFailed("verify", errs)
            steps.append("verify")
            snap = snapshot(rd)                                            # ③ 스냅샷
            steps.append("snapshot")
            for d in docs:                                                  # ④ 운영 폴더에만 쓴다(이미 있는 파일이면 거부)
                target = rd / d["file"]
                if target.exists():
                    raise CorpusWriteFailed("write", [f"DOC_ID_EXISTS: {d['file']}"])
                target.write_text(d["markdown"], encoding="utf-8")
            steps.append("write")
            full = DV.check_runtime_dir(rd)                                # ⑤ 검증: 실패하면 스냅샷으로 되돌린다
            if fail_at == "write":
                full = full + ["injected"]
            if full:
                raise CorpusWriteFailed("verify_after_write", full)
            steps.append("verify_after")
            version = next_version(ctl)                                    # ⑥ 판 올림
            steps.append("bump")
            with psycopg.connect(url) as c:                                # ⑦ DB 적재: 한 트랜잭션. 실패하면 DB 도 원상복구
                n = _insert(c, parsed, version, run_id, source)
                if fail_at == "db":
                    raise RuntimeError("injected db failure")
                c.commit()
            steps.append("db")
            ctl.execute("INSERT INTO corpus_write_log(corpus_version,run_id,file_name,source,status,steps) VALUES(%s,%s,%s,%s,'applied',%s)",
                        (version, run_id, ",".join(d["file"] for d in docs), source, steps))
            return {"applied": True, "version": version, "chunks": n, "steps": steps, "docs": [p.doc_id for p in parsed]}
        except Exception as e:  # noqa: BLE001
            if snap is not None:
                restore(snap, rd)                                           # 코퍼스는 이전과 바이트 단위로 같다(DOC-52·53)
                steps.append("rollback")
            stage = e.stage if isinstance(e, CorpusWriteFailed) else "db"
            ctl.execute("INSERT INTO corpus_write_log(corpus_version,run_id,file_name,source,status,steps,detail) VALUES(%s,%s,%s,%s,'rolled_back',%s,%s)",
                        (version or "-", run_id, ",".join(d["file"] for d in docs), source, steps, psycopg.types.json.Jsonb({"stage": stage, "error": str(e)[:300]})))
            if isinstance(e, CorpusWriteFailed):
                raise
            raise CorpusWriteFailed("db", [str(e)]) from e
    finally:
        if snap is not None:
            shutil.rmtree(snap, ignore_errors=True)
        release(ctl, holder)
        ctl.close()

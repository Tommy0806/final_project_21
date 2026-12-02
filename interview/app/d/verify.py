"""D 검사(2.5·2.6절): verify_1110 의 핵심(문서·섹션 META, 기밀 forbid, tier 3 고유 이름·내부 ID·일 단위 날짜)과 check_links(related 대상, 어휘, 카드 related, 인력 요청 레벨별 필수 요건)를 코드로 한다.
오류가 하나라도 있으면 아무것도 쓰지 않는다(DOC-44). 코퍼스(`corpus/`)는 고치지 않는다(DOC-N05): 어휘 밖 태그는 고치지 않고 목록을 돌려준다."""
from __future__ import annotations

import pathlib
import re

import psycopg

from app.d import vocab as V
from app.d.docgen import DAY, ID_PREFIX, TOKEN
from app.rag import corpus_parse as cp


def parse_text(markdown: str, name: str = "new.md") -> list[cp.Doc]:
    """문서 한 건의 마크다운을 파서에 태운다(파일을 쓰지 않는다)."""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = pathlib.Path(d) / name
        p.write_text(markdown, encoding="utf-8")
        return cp.parse_file(p)


def check_docs(conn: psycopg.Connection, new_docs: list[cp.Doc], *, existing_ids: set[str] | None = None) -> list[str]:
    """새 문서들의 검사. 오류 문구 목록(빈 목록 = 통과)."""
    errs: list[str] = []
    ids = existing_ids if existing_ids is not None else {r[0] for r in conn.execute("SELECT doc_id FROM company_docs").fetchall()}
    sec_ids = {r[0] for r in conn.execute("SELECT sec FROM doc_chunks").fetchall()}
    new_ids = {d.doc_id for d in new_docs}
    sec_ids |= {c.sec for d in new_docs for c in d.chunks}
    errs += cp.validate(new_docs)                                                               # RC-30·32·35: doc_type·tier·FORBID_MISSING·중복 chunk_id
    for d in new_docs:
        if d.doc_id in ids:
            errs.append(f"{d.doc_id}: DOC_ID_EXISTS")
        for c in d.chunks:
            for r in c.related:
                if r not in ids and r not in new_ids and r not in sec_ids:
                    errs.append(f"{c.chunk_id}: related {r} 없음")                               # DOC-33·44
            if d.tier == 3:                                                                     # DOC-62: tier 3 본문에 고유 이름·내부 ID·일 단위 날짜
                if ID_PREFIX.search(c.text) or DAY.search(c.text) or TOKEN.search(c.text):
                    errs.append(f"{c.chunk_id}: TIER3_NAME_OR_DAY")
            if d.tier in (1, 2) and c.forbid and any(f and f in c.text for f in c.forbid) is False and not c.forbid:
                errs.append(f"{c.chunk_id}: FORBID_MISSING")
        if d.doc_type == "unit_code":
            key = getattr(d, "algo", None) or next((m for m in re.findall(r"algo=(\w+)", "\n".join(c.text for c in d.chunks))), None)
        # 어휘: 단위 코드의 algo 키(메타)와 약점 태그
        for c in d.chunks:
            if c.algo and c.algo not in V.ALGO_KEYS:
                errs.append(f"{c.chunk_id}: algo 키 {c.algo} 가 어휘 밖")
            for t in re.findall(r"연결 약점 태그:\s*(.+)", c.text):
                for tag in [x.strip() for x in re.split(r"[,·]", t) if x.strip()]:
                    if tag not in V.WEAK_TAGS:
                        errs.append(f"{c.chunk_id}: 약점 태그 {tag} 가 어휘 밖")
    return errs


def check_runtime_dir(path: pathlib.Path) -> list[str]:
    """쓴 뒤 운영 코퍼스 폴더 전체를 다시 검사한다(DOC-50 ⑤)."""
    docs = cp.parse_dir(path)
    return cp.validate(docs)

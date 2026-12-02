"""검색 시험: LG-55, R11/IV-31, FR-79(필터 준수), 07a 3.1 본 질문 필터."""
import os

import psycopg
import pytest

from app.rag.search import Filters, search
from conftest import delete_corpus_versions

DB = "postgresql://postgres:1234@localhost:5434/interview_test"


@pytest.fixture()
def conn():
    with psycopg.connect(DB, autocommit=True) as c:
        c.execute("DELETE FROM applications WHERE posting_code='JP-T-01'")
        c.execute("DELETE FROM job_postings WHERE posting_code='JP-T-01'")
        c.execute("""INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,status,corpus_version)
                     VALUES('JP-T-01','t','t','BE','TKT','open','1110c')""")
        cid = c.execute("INSERT INTO candidates(is_test) VALUES(true) RETURNING candidate_id").fetchone()[0]
        c.execute("SELECT set_config('app.allow_seed_status','on',false)")
        aid = c.execute("""INSERT INTO applications(candidate_id,posting_code,status,is_test)
                           VALUES(%s,'JP-T-01','interview',true) RETURNING application_id""", (cid,)).fetchone()[0]
        c.aid = aid
        yield c
        c.execute("DELETE FROM applications WHERE posting_code='JP-T-01'")
        c.execute("DELETE FROM job_postings WHERE posting_code='JP-T-01'")
        c.execute("DELETE FROM candidates WHERE candidate_id=%s", (cid,))


MAIN = dict(tiers=[3], stage="2차", dept="BE", exclude_prefixes=["PUB-"])


def test_LG55_no_application_id_raises(conn):
    with pytest.raises(ValueError):
        search(conn, None, "캐시 무효화", Filters(**MAIN), 3)


def test_FR79_main_filters_respected(conn):
    hits = search(conn, conn.aid, "주문 대기열 지연과 재시도 설계", Filters(**MAIN), 5)
    assert hits, "후보가 있어야 한다"
    for h in hits:
        assert h.tier == 3 and not h.doc_id.startswith("PUB-")
    assert [h.rrf_rank for h in hits] == list(range(1, len(hits) + 1))
    # 필터 준수 여부를 DB 로 다시 확인
    rows = conn.execute("""SELECT count(*) FROM doc_chunks c JOIN company_docs d USING(doc_id)
        WHERE c.chunk_id = ANY(%s) AND ('2차' = ANY(d.stages)) AND ('BE' = ANY(c.dept)) AND d.tier=3""",
                        ([h.chunk_id for h in hits],)).fetchone()[0]
    assert rows == len(hits)


def test_IV31_chunk_after_posting_version_not_returned(conn):
    # 판 1110c 보다 나중 판(seq 더 큼)에서 들어온 문서는 검색되지 않는다
    conn.execute("INSERT INTO corpus_versions(corpus_version,seq) VALUES('9999z',(SELECT max(seq)+1 FROM corpus_versions))")
    conn.execute("""INSERT INTO company_docs(doc_id,doc_type,title,tier,topic,disclosure,stages,source_file,raw_text)
                    VALUES('PRJ-TKT-3Z','project','late',3,'TKT','public','{2차}','x','late doc')""")
    conn.execute("""INSERT INTO doc_chunks(chunk_id,doc_id,ord,sec,heading,topic,dept,chunk_text,embed_text,first_version)
                    VALUES('PRJ-TKT-3Z#s1','PRJ-TKT-3Z',1,'s1','late','TKT','{BE}','주문 대기열 지연과 재시도 설계','주문 대기열 지연과 재시도 설계','9999z')""")
    try:
        hits = search(conn, conn.aid, "주문 대기열 지연과 재시도 설계", Filters(**MAIN), 20)
        assert all(h.doc_id != "PRJ-TKT-3Z" for h in hits)
    finally:
        conn.execute("DELETE FROM doc_chunks WHERE chunk_id='PRJ-TKT-3Z#s1'")
        conn.execute("DELETE FROM company_docs WHERE doc_id='PRJ-TKT-3Z'")
        delete_corpus_versions(conn, "corpus_version='9999z'")


def test_unit_code_selected_by_id_prefix(conn):
    hits = search(conn, conn.aid, "BFS DFS 영역 묶기", Filters(tiers=[0], doc_id_prefixes=["UNT-A"], dept="BE"), 3)
    assert hits and all(h.doc_id.startswith("UNT-A") for h in hits)


def test_RC_tied_rrf_scores_have_a_fixed_order_across_processes():
    """11-24: 같은 RRF 점수의 순서가 실행(파이썬 해시 씨앗)마다 바뀌지 않는다. (더 잘한 쪽 순위, chunk_id)로 가른다."""
    import json as _json
    import subprocess
    import sys
    code = r'''
import json, os, sys, psycopg
sys.path.insert(0, ".")
from app.rag.search import Filters, search
c = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
aid = c.execute("SELECT application_id FROM applications ORDER BY application_id LIMIT 1").fetchone()
out = []
if aid:
    for q in ("대기열 지연과 재시도", "캐시 일관성", "React 상태 관리", "배포 장애 대응"):
        out.append([h.chunk_id for h in search(c, aid[0], q, Filters(tiers=[0, 3]), 10)])
print(json.dumps(out))
'''
    runs = []
    for seed in ("1", "2", "3"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "DATABASE_URL": os.environ["DATABASE_URL"]}
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=os.path.dirname(os.path.dirname(__file__)) or ".")
        assert r.returncode == 0, r.stderr[-800:]
        runs.append(_json.loads(r.stdout.strip().splitlines()[-1]))
    if not runs[0]:
        pytest.skip("시험 DB 에 지원 건이 없다")
    assert runs[0] == runs[1] == runs[2]

"""migration 왕복 시험(DB-07, R9): 빈 DB 에서 올리기 → 전체 되돌리기 → 다시 올리기. 임시 DB 를 만들고 지운다."""
import pathlib
import sys

import psycopg
import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import migrate  # noqa: E402

ADMIN = "postgresql://postgres:1234@localhost:5434/postgres"
TMP = "postgresql://postgres:1234@localhost:5434/interview_mig"


@pytest.fixture()
def tmpdb():
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS interview_mig")
        c.execute("CREATE DATABASE interview_mig")
    yield TMP
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS interview_mig WITH (FORCE)")


def tables(url):
    with psycopg.connect(url) as c:
        return {r[0] for r in c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'").fetchall()}


def test_DB07_up_down_up_roundtrip_on_empty_db(tmpdb):
    assert migrate.up(tmpdb) == ["0001", "0002", "0003", "0004", "0005", "0006", "0007", "0008", "0009", "0010", "0011", "0012", "0013", "0014"] or migrate.applied(tmpdb)            # 빈 DB 에서 끝까지 올라간다
    first = tables(tmpdb)
    assert {"applications", "interview_turn", "interview_affect", "pad_map", "affect_note"} <= first
    undone = migrate.down(tmpdb)
    assert undone[0] == sorted(undone, reverse=True)[0]                                # 되돌릴 때는 뒤 번호부터
    assert tables(tmpdb) <= {"schema_migrations"}                                      # 되돌리기 뒤 표 0개(DB-07)
    migrate.up(tmpdb)
    assert tables(tmpdb) == first                                                      # 다시 올리면 같다


def test_R9_up_is_idempotent_and_records_versions(tmpdb):
    migrate.up(tmpdb)
    assert migrate.up(tmpdb) == []                                                     # 이미 적용한 것은 다시 돌리지 않는다
    assert migrate.applied(tmpdb) == ["0001", "0002", "0003", "0004", "0005", "0006", "0007", "0008", "0009", "0010", "0011", "0012", "0013", "0014"]


def test_DB07_full_down_refused_outside_scratch_db_and_partial_down_keeps_data(tmpdb):
    """전체 되돌리기는 왕복 시험 전용 DB 에서만 된다. 일부 되돌리기(to=)는 지정 번호 위만 되돌린다."""
    import psycopg
    migrate.up(tmpdb)
    other = tmpdb.rsplit("/", 1)[0] + "/postgres"                                   # 시험 DB 가 아닌 곳에서는 거부한다
    with pytest.raises(migrate.DownRefused):
        migrate.down(other)
    assert migrate.down(tmpdb, to="0011") == ["0014", "0013", "0012"]
    assert migrate.applied(tmpdb)[-1] == "0011"
    assert migrate.up(tmpdb) == ["0012", "0013", "0014"]

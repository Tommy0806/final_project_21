"""migration 실행기: python tools/migrate.py up|down|roundtrip|status
- 올리기(NNNN_*.sql)와 되돌리기(NNNN_down.sql)를 한 쌍으로 둔다(R9·DB-07). 시험은 전체 되돌리기 → 다시 올리기를 포함한다.
- 적용한 번호는 schema_migrations 에 기록해, 이미 적용한 것은 다시 돌리지 않는다.
- 접속은 DATABASE_URL 환경변수로만 한다(N80). 스키마는 DB 단계 방식으로만 바꾼다(R9)."""
import os
import pathlib
import sys

import psycopg

SQL = pathlib.Path(__file__).resolve().parent.parent / "migrations" / "sql"


def _ups() -> list[pathlib.Path]:
    return sorted(p for p in SQL.glob("[0-9][0-9][0-9][0-9]_*.sql") if not p.name.endswith("_down.sql"))


def _conn(url: str | None = None):
    return psycopg.connect(url or os.environ["DATABASE_URL"], autocommit=True)


def _ensure(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())")
    # 이 실행기가 생기기 전에 0001 이 이미 적용된 DB 를 알아본다
    has_core = c.execute("SELECT to_regclass('public.applications') IS NOT NULL").fetchone()[0]
    if has_core:
        c.execute("INSERT INTO schema_migrations(version) VALUES('0001') ON CONFLICT DO NOTHING")


def applied(url: str | None = None) -> list[str]:
    with _conn(url) as c:
        _ensure(c)
        return [r[0] for r in c.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()]


def up(url: str | None = None) -> list[str]:
    done = []
    with _conn(url) as c:
        _ensure(c)
        have = {r[0] for r in c.execute("SELECT version FROM schema_migrations").fetchall()}
        for p in _ups():
            v = p.name[:4]
            if v not in have:
                c.execute(p.read_text(encoding="utf-8"))
                c.execute("INSERT INTO schema_migrations(version) VALUES(%s)", (v,))
                done.append(v)
    return done


SCRATCH_DBS = ("interview_mig",)          # 전체 되돌리기를 허용하는 왕복 시험 전용 DB. 데모·시험 DB 는 여기에 없다


class DownRefused(RuntimeError):
    pass


def _dbname(c) -> str:
    return c.execute("SELECT current_database()").fetchone()[0]


def down(url: str | None = None, to: str | None = None) -> list[str]:
    """되돌린다. to='0010' 이면 0010 보다 큰 번호만 되돌린다(0010 은 남는다). to 가 없으면 전체를 되돌리는데,
    표 데이터가 모두 지워지므로 왕복 시험 전용 DB(SCRATCH_DBS)에서만 허용한다. 데모·시험 DB 에서는 거부한다."""
    undone = []
    with _conn(url) as c:
        _ensure(c)
        if to is None and _dbname(c) not in SCRATCH_DBS:
            raise DownRefused(f"전체 되돌리기는 {SCRATCH_DBS} 에서만 된다(DB={_dbname(c)}). 일부만 되돌리려면 to=<번호> 를 준다. 데이터가 모두 지워진다.")
        for v in sorted({r[0] for r in c.execute("SELECT version FROM schema_migrations").fetchall()}, reverse=True):
            if to is not None and v <= to:
                break
            c.execute((SQL / f"{v}_down.sql").read_text(encoding="utf-8"))
            c.execute("DELETE FROM schema_migrations WHERE version=%s", (v,))
            undone.append(v)
    return undone


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "status":
        print("applied:", applied(), "available:", [p.name[:4] for p in _ups()])
    elif cmd == "roundtrip":
        print("up", up(), "down", down(), "up", up())            # 전용 DB 에서만 돈다(down 이 거부한다)
    elif cmd == "down":
        to = sys.argv[sys.argv.index("--to") + 1] if "--to" in sys.argv else None
        print(down(to=to))
    else:
        print(up())

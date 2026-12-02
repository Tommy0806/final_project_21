import sys; sys.path.insert(0,"tests")
import psycopg
from conftest import DB
from test_e2e import wipe
c=psycopg.connect(DB,autocommit=True)
codes=[r[0] for r in c.execute("select posting_code from job_postings where run_id is not null").fetchall()]
print(codes)
c.execute("ALTER TABLE posting_levels DISABLE TRIGGER posting_levels_lock")
c.execute("DELETE FROM posting_levels WHERE posting_code = ANY(%s)", (codes,))
c.execute("ALTER TABLE posting_levels ENABLE TRIGGER posting_levels_lock")
wipe(c, codes)
c.execute("DELETE FROM admin_accounts WHERE login_id='e2e.hr'")
print("clean")

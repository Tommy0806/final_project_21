p="app/grading/author.py"
s=open(p,encoding="utf-8").read()
old=s[s.index("def next_id"):s.index("def author_one")]
new='''def next_id(conn: psycopg.Connection, slot: int, type_key: str, grade: str) -> str:
    """ID 는 폐기(retired)한 문제까지 센다. 접두사는 ID 를 만드는 규칙과 같아야 한다(3번은 ai-q3-등급-유형)."""
    prefix = f"ai-s{slot}-{type_key}-" if slot != 3 else f"ai-q3-{grade}-{type_key}-"
    n = conn.execute("SELECT count(DISTINCT problem_id) FROM coding_problem WHERE problem_id LIKE %s", (prefix + "%",)).fetchone()[0] + 1
    return f"{prefix}{n:02d}"


'''
s=s.replace(old,new)
open(p,"w",encoding="utf-8").write(s)

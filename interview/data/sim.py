import psycopg,os,re,itertools
c=psycopg.connect(os.environ["DATABASE_URL"])
rows=c.execute("select problem_id,statement,origin from coding_problem where status='approved' and not (meta ? 'generated_for')").fetchall()
def toks(s):
    s=re.sub(r"[^가-힣a-zA-Z0-9]","",s)
    return {s[i:i+3] for i in range(len(s)-2)}
T={r[0]:toks(r[1]) for r in rows}
def j(a,b): return len(T[a]&T[b])/len(T[a]|T[b])
dup=[("ai-s1-heap-01","ai-s1-heap-02"),("ai-s1-heap-01","ai-s1-shortest-01"),("ai-s1-heap-01","ai-s2-shortest-02"),("ai-s1-greedy-01","ai-s1-greedy-02"),("ai-s1-greedy-01","ai-q3-L2-greedy-01"),("ai-s2-sort-01","ai-s2-sort-02"),("ai-s2-sort-01","ai-q3-L3-greedy-01"),("ai-s2-tree-01","ai-q3-L4-tree-01"),("ai-q3-L4-tree-01","ai-q3-L5-tree-01"),("ai-s1-hash-01","ai-s1-hash-02"),("ai-s2-topo-01","ai-s2-topo-02"),("ai-s1-bfsdfs-01","ai-q3-L2-bfsdfs-01"),("ai-s1-bsearch-01","ai-s1-bsearch-02"),("ai-q3-L4-shortest-01","ai-q3-L5-shortest-01"),("ai-q3-L4-shortest-01","ai-s1-heap-01")]
ds=[round(j(a,b),3) for a,b in dup];print("dup",sorted(ds))
dset={frozenset(p) for p in dup}
ai=[r[0] for r in rows if r[0].startswith("ai-")]
non=sorted(((round(j(a,b),3),a,b) for a,b in itertools.combinations([r[0] for r in rows],2) if frozenset((a,b)) not in dset),reverse=True)[:8]
print("non-dup top",non)

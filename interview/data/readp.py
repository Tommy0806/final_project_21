import psycopg,os,sys
c=psycopg.connect(os.environ["DATABASE_URL"])
done={"ai-q3-L3-greedy-01","ai-s2-prefix-01","ai-q3-L5-bitmask-01","ai-q3-L5-shortest-01","ai-q3-L1-sort-01","ai-s1-impl-01","ai-s2-topo-02","ai-q3-L4-tree-01"}
rows=[r for r in c.execute("select problem_id,statement,meta from coding_problem where origin='ai_written' order by 1").fetchall() if r[0] not in done]
a,b=int(sys.argv[1]),int(sys.argv[2])
for pid,s,m in rows[a:b]:
    print("=====",pid,m["title"]);print(s);print("입력:",m["input"].replace("\n"," / "));print("출력:",m["output"]);print("예제:",[ (x["input"],x["output"]) for x in m["samples"]][:3])
print(len(rows))

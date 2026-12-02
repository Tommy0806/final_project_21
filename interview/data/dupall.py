import psycopg,os,json
from app.llm import router
c=psycopg.connect(os.environ["DATABASE_URL"],autocommit=True)
rows=c.execute("select problem_id,title,statement from coding_problem where status='approved' and not (meta ? 'generated_for') order by problem_id").fetchall()
lines="\n".join(f"{p} | {t} | {s.strip().splitlines()[-1][:170] if not s.strip().splitlines()[-1].startswith('예제') else s.strip().splitlines()[-3][:170]}" for p,t,s in rows)
prompt="""아래는 코딩 테스트 문제 풀 전체입니다(ID | 제목 | 지문 요지). 같은 문제끼리 묶어 주세요. 같은 문제란 이름·업무 상황·숫자만 바꾸고 핵심 아이디어와 풀이 구조가 같은 것입니다(구하는 값만 최댓값↔개수로 바뀐 변형 포함). 같은 알고리즘 유형이라는 이유만으로 묶지 않습니다.
<data name="pool">
"""+lines+"""
</data>
JSON만 출력하세요. {"groups": [["ID","ID"], ...], "note": "한 문장"} (같은 문제가 없으면 groups 는 빈 목록)"""
r=router.call(c,0,None,"s1_dupcheck",prompt,3,max_tokens=3000,meta={},no_log=True,node="author_dup")
print(len(rows),json.dumps(r,ensure_ascii=False))

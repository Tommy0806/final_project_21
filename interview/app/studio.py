"""LangGraph Studio 입구(langgraph.json 이 가리킨다). `langgraph dev` 가 이 모듈의 그래프를 읽어 화면에 그린다.
- 운영 실행기(app/graph/runner.py)는 PostgresSaver 로 그래프를 만든다. Studio 서버(langgraph dev)는 체크포인트를 스스로 대니,
  여기서는 checkpointer=None 으로 같은 빌더를 불러 그래프 모양을 그대로 보인다(빌더를 두 벌 만들지 않는다).
- DB 는 환경변수 DATABASE_URL(finalproject/.env)을 쓴다. Studio 에서 직접 실행하면 그 DB 의 지원 건·공고로 돈다.
- 시험·운영 코드는 이 모듈을 import 하지 않는다."""
from app.graph.d_graph import build_d_graph
from app.graph.s0_graph import build_s0_graph
from app.graph.s1_graph import build_s1_graph
from app.graph.s2_graph import Deps, build_graph
from langgraph.checkpoint.memory import MemorySaver

from app.graph.s3_graph import S3Graphs, build_rank_graph, build_s3_graph
from app.settings import database_url

_URL = database_url()

d_document = build_d_graph(_URL, None)          # D 문서 편입: 올리기 → 확인 ⏸ → 인력 요청 ⏸ → 공고 초안 → 게시 ⏸
s0_screening = build_s0_graph(_URL, None)       # S0 1차 서류
s1_coding = build_s1_graph(_URL, None)          # S1 코딩
# S2 화상(에이전트판·규칙판). finish 가 S3 그래프(메모리 체크포인트)를 시작해 보고서(judge 외부 호출 포함)와 공고 순위 요청 처리까지 한다.
# S3 그래프는 여기서 명시해 넘긴다: 그래프 없이 보고서를 만드는 대체 경로는 없다(R2)
s2_interview = build_graph(Deps(_URL, s3=S3Graphs(_URL, MemorySaver())), None)
s3_report = build_s3_graph(_URL, None)          # S3 종합 보고서
s3_ranking = build_rank_graph(_URL, None)       # S3 공고 순위

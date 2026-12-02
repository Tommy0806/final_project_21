"""실제 Anthropic 으로 문서 편입을 한 번 돌려 본다(REAL_LLM=1 일 때만). 감독·분류·번역·문서 생성·인력 요청·JD·카드·공고 본문 전부 실제 호출이다.
결과가 기준보다 나빠도 프롬프트를 계속 고쳐 맞추지 않는다. 그대로 보고한다(CLAUDE.md)."""
import os

import pymupdf
import pytest

from app.d import agent, runs
from test_d_agent import denv, new_run  # noqa: F401

pytestmark = pytest.mark.skipif(os.environ.get("REAL_LLM") != "1", reason="REAL_LLM=1 일 때만 실제 LLM 을 부른다")

TEXT = """아이콘택트는 병원 접수 창구의 대기 시간을 줄이기 위한 가상의 예약 조율 서비스입니다. 환자가 접수하면 진료과별 대기열에 들어가고, 의사의 진료가 끝나는 속도에 맞춰 호출 순서를 다시 계산합니다.
접수 서버는 요청을 큐에 넣고 응답을 바로 돌려줍니다. 호출 서버는 큐를 읽어 진료실 화면과 환자 알림에 호출을 보냅니다. 같은 환자가 두 번 접수되는 일을 막기 위해 접수 번호에 고유 제약을 걸었습니다.
요청이 몰리는 오전 아홉 시에는 큐 처리 지연이 길어졌고, 일부 환자에게 호출 알림이 두 번 나갔습니다. 원인은 재시도 정책이 호출 서버의 처리 완료를 기다리지 않고 같은 메시지를 다시 보낸 것이었습니다. 이후 메시지에 처리 번호를 붙여 중복을 걸러 내고, 재시도 간격을 늘렸습니다.
데이터 쪽에서는 진료 종료 시각의 분포로 호출 예상 시간을 계산합니다. 모델은 진료과와 요일, 시간대를 입력으로 받는 가벼운 회귀 모델이며, 오차가 커지는 날은 이전 주 평균으로 되돌립니다. 모델 평가는 평균 절대 오차와 대기 시간 상위 구간의 오차를 함께 봅니다.
프런트엔드는 진료실 화면과 환자 알림 화면으로 나뉩니다. 호출이 바뀌면 화면이 깜빡이지 않도록 변경된 줄만 갱신합니다. 접근성을 위해 호출 번호는 큰 글씨와 음성으로 함께 안내합니다.
앞으로의 과제는 두 가지입니다. 첫째, 진료가 길어지는 환자를 미리 알아보는 신호가 부족합니다. 둘째, 여러 병원이 같은 큐 서버를 나눠 쓸 때 한 병원의 폭주가 다른 병원에 번지지 않게 하는 격리 방식이 아직 정해지지 않았습니다. """ * 3


def make_pdf() -> bytes:
    doc = pymupdf.open()
    for part in range(3):
        pg = doc.new_page()
        pg.insert_textbox(pymupdf.Rect(40, 40, 560, 800), TEXT[part * 700:(part + 1) * 700 + 700], fontname="korea", fontsize=10)
    return doc.tobytes()


def test_real_D_run_reaches_confirm_pending_and_reports_what_the_models_produced(denv, monkeypatch):
    monkeypatch.delenv("LLM_FAKE", raising=False)                                                                  # 가짜 LLM 을 끄고 실제로 부른다
    e = denv
    rid = new_run(e, make_pdf(), "iconcontact.pdf")
    out = agent.run_agent(os.environ["DATABASE_URL"], rid)
    runs.after_agent(e.c, rid)
    st = e.c.execute("SELECT status, label, topic, product, tool_errors, steps, llm_calls, hold_reason FROM doc_runs WHERE run_id=%s", (rid,)).fetchone()
    print("\nRUN", st)
    for r in e.c.execute("SELECT step, tool, ok, left(coalesce(error,''),160), left(result::text,260) FROM doc_tool_calls WHERE run_id=%s AND tool NOT LIKE 'llm:%%' ORDER BY call_id", (rid,)).fetchall():
        print("TOOL", r)
    for d in runs.docs_of(e.c, rid):
        print("DOC", d["doc_id"], d["tier"], len(d["sections"]), "섹션")
    llm = e.c.execute("SELECT count(*), sum(llm_calls), count(*) FILTER (WHERE NOT ok) FROM doc_tool_calls WHERE tool LIKE 'llm:%%' AND run_id=%s", (rid,)).fetchone()
    print("LLM calls", llm)
    assert st[4] <= 6 and st[6] <= 80

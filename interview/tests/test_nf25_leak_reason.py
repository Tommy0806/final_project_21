"""NF-25·LG-62: 외부 호출 점검(LeakError)의 오류 문구에 걸린 낱말 원문이 남지 않는다. 그 문구는 doc_runs.hold_reason·로그로 간다."""
import pytest

from app.llm import router


def test_NF25_LG62_leak_error_message_has_count_not_forbidden_word(conn):
    word = "한빛대학병원"
    with pytest.raises(router.LeakError) as e:
        router.call(conn, 0, None, "nf25_probe", f"이 글에는 {word} 이 들어 있다", 3, forbid=[word, "하늘병원"], no_log=True)
    msg = str(e.value)
    assert word not in msg and "1건" in msg and "nf25_probe" in msg                                   # 낱말 대신 개수와 목적만
    stored = f"{type(e.value).__name__}: {msg[:150]}"                                                  # d_api 가 hold_reason 에 남기는 꼴
    assert word not in stored


def test_NF25_pii_leak_error_message_has_no_pii(conn):
    with pytest.raises(router.LeakError) as e:
        router.call(conn, 0, None, "nf25_probe", "홍길동 지원자의 답변", 3, pii=["홍길동"], no_log=True)
    assert "홍길동" not in str(e.value) and "1건" in str(e.value)


def test_NF25_LG62_doc_run_hold_reason_on_leak_has_no_forbidden_word(conn, monkeypatch):
    """문서 편입 도구가 외부 호출 점검(LeakError)에 걸려 멈추면 doc_runs.hold_reason 에 낱말 원문이 남지 않는다(에이전트·API 두 자리 모두)."""
    from app.d import agent, tools as T
    from conftest import DB
    word = "누리별병원"
    rid = conn.execute("INSERT INTO doc_runs(file_name,file_sha256) VALUES('nf25.pdf','nf25-probe') RETURNING run_id").fetchone()[0]
    try:
        def leaky(x, **kw):
            return router.call(x.c, 0, None, "doc_probe", f"{word} 사례 요약", 3, forbid=[word], doc_run=x.run_id)
        monkeypatch.setitem(T.TOOLS, "read_document", leaky)
        with pytest.raises(router.LeakError) as e:
            agent.exec_tool(DB, rid, "read_document", {})
        hold = conn.execute("SELECT status, hold_reason FROM doc_runs WHERE run_id=%s", (rid,)).fetchone()
        assert hold[0] == "failed" and word not in hold[1] and "점검" in hold[1]                       # 키 오류로 적지 않고, 낱말 원문도 없다
        api_reason = f"{type(e.value).__name__}: {str(e.value)[:150]}"                                 # d_api 가 덮어쓰는 문구
        assert word not in api_reason
    finally:
        conn.execute("DELETE FROM doc_tool_calls WHERE run_id=%s", (rid,))
        conn.execute("DELETE FROM doc_runs WHERE run_id=%s", (rid,))

"""R2·LG-40·OP-02: 예약 작업은 "날짜가 됐다"는 신호만 보내고, 지원 건 상태는 그래프 코드 노드가 바꾼다(11-21 수정)."""
import pathlib
import re

import pytest

from app.graph.runner import S2Runner
from app.jobs import signals
from conftest import DB
from test_notice_retention import dates

ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture()
def runner():
    r = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    yield r
    r.close()


def status(conn, aid):
    return conn.execute("SELECT status, end_status FROM applications WHERE application_id=%s", (aid,)).fetchone()


def test_LG40_OP02_scheduled_job_code_has_no_status_update():
    """수용 기준: 예약 작업 코드에 상태 UPDATE 0건(코드 검색)."""
    found = [p.name for p in (ROOT / "app" / "jobs").glob("*.py") if re.search(r"UPDATE\s+applications\b", p.read_text(encoding="utf-8"), re.I)]
    assert found == []


# 그래프 노드만 부르는 도우미(그래프 밖에 있지만 그래프 코드 노드에서만 불린다). 이 밖에서 지원 건 상태를 바꾸면 R2 위반이다.
GRAPH_ONLY = {"app/s3/decide.py": "finalize_one", "app/s3/judge.py": "save_report"}
STATUS_UPDATE = re.compile(r"UPDATE\s+applications\b(.*?)\bWHERE\b", re.I | re.S)


def _app_files():
    for p in sorted((ROOT / "app").rglob("*.py")):
        yield p.relative_to(ROOT).as_posix(), p.read_text(encoding="utf-8")


def _enclosing_def(src: str, pos: int) -> str | None:
    defs = [m for m in re.finditer(r"(?m)^(?:    )?def (\w+)\(", src) if m.start() < pos]
    return defs[-1].group(1) if defs else None


def test_R2_status_update_only_in_graph_code_nodes():
    """R2: applications.status 를 바꾸는 UPDATE 는 app/graph/ 의 노드 또는 그 노드만 부르는 도우미(finalize_one·save_report)에만 있다.
    철회 API(applications/service.py)·안내·예약 작업에는 0건."""
    bad = []
    for rel, src in _app_files():
        for m in STATUS_UPDATE.finditer(src):
            if not re.search(r"(?<![\w.])status\s*=", m.group(1)):
                continue
            if rel.startswith("app/graph/") or GRAPH_ONLY.get(rel) == _enclosing_def(src, m.start()):
                continue
            bad.append(f"{rel}:{src[:m.start()].count(chr(10)) + 1}")
    assert bad == []
    svc = (ROOT / "app" / "applications" / "service.py").read_text(encoding="utf-8")
    assert not STATUS_UPDATE.search(svc.split("def withdraw(")[1])                                 # 철회 API 는 상태를 직접 바꾸지 않는다


def test_R2_graph_only_helpers_and_notice_sending_are_called_only_from_graph_code():
    """R2: 상태 도우미(finalize_one·save_report)와 안내 보내기(notices.send_for·deliver·create_due)는 app/graph/ 에서만 부른다.
    메일 보내기(smtplib)와 안내 행 쓰기(INSERT INTO applicant_notice)는 안내 모듈 한 곳에만 있다."""
    calls = re.compile(r"(?<![\w])(?:dec|decide|judge|jd)\.(finalize_one|save_report)\(|notices\.(send_for|deliver|create_due)\(")
    bad = [f"{rel}:{m.group(0)}" for rel, src in _app_files() if not rel.startswith("app/graph/") for m in calls.finditer(src)]
    assert bad == []
    mail = [rel for rel, src in _app_files() if ("smtplib" in src or re.search(r"INSERT\s+INTO\s+applicant_notice\b", src, re.I)) and rel != "app/service/notices.py"]
    assert mail == []
    sig = (ROOT / "app" / "jobs" / "signals.py").read_text(encoding="utf-8")
    assert "notices.run(" not in sig and "notice.send(" in sig                                     # 예약 작업은 안내 그래프를 시작만 한다


def test_R2_no_graphs_none_fallbacks_for_s3_and_daily(seeded):
    """그래프 없이 보고서·발표일 확정·순위 확정·일일 묶음을 돌리는 대체 경로는 없다(호출하는 쪽이 그래프를 넘겨야 한다)."""
    from app.s3 import decide, judge
    with pytest.raises(TypeError):
        decide.finalize_announced(seeded)
    with pytest.raises(TypeError):
        decide.rank_finalize_due(seeded)
    with pytest.raises(TypeError):
        decide.retry_missing_reports(seeded)
    with pytest.raises(TypeError):
        signals.daily(seeded)
    with pytest.raises(ValueError):
        judge.make_report(seeded, seeded.aid, None)


def test_R2_APP45_withdraw_goes_through_withdraw_graph_node(seeded, runner):
    aid = seeded.aid                                                                               # 시험 지원 건은 interview(화상 단계)
    assert runner.withdraw_g.withdraw(aid) == {"withdrawn": True, "stage": "exam"}
    row = seeded.execute("SELECT status, end_status, withdrawn_stage, withdrawn_at IS NOT NULL FROM applications WHERE application_id=%s", (aid,)).fetchone()
    assert row == ("withdrawn", "withdrawn", "exam", True)
    assert runner.withdraw_g.graph.get_state(runner.withdraw_g._cfg(aid)).values["result"]["withdrawn"] is True   # 철회 그래프 노드가 바꿨다
    assert runner.withdraw_g.withdraw(aid) == {"withdrawn": False, "stage": None}                 # 끝난 건은 다시 바뀌지 않는다


def test_R2_S048_notices_are_created_and_sent_by_notice_graph_node(seeded, runner, monkeypatch):
    from app.service import notices
    from test_notice_retention import set_status
    monkeypatch.setenv("NOTICE_TEST_TO", "inbox@test.local")
    mails = []
    notices.set_sender(lambda to, subject, body: mails.append(to))
    try:
        set_status(seeded, seeded.aid, "screen_rejected")
        dates(seeded, screen_due_at=+1)
        assert signals.notices_due(seeded, runner.notice_g)["created"] == 0                       # 시각 전에는 신호 대상이 없다
        dates(seeded, screen_due_at=-1)
        out = signals.notices_due(seeded, runner.notice_g)
        assert out["created"] == 2 and out["sent"] == 2 and mails == ["inbox@test.local"]
        st = runner.notice_g.graph.get_state(runner.notice_g._cfg(seeded.aid)).values
        assert st["result"]["created"] == 2 and set(st) == {"application_id", "result"}           # 안내 그래프 노드가 만들고 보냈다. 상태에는 개수만
        assert signals.notices_due(seeded, runner.notice_g)["created"] == 0 and len(mails) == 1    # 여러 번 돌아도 한 번만
    finally:
        notices.set_sender(None)


def test_LG44_purge_removes_notice_and_withdraw_threads(seeded, runner):
    from app.service import retention
    from test_notice_retention import set_status
    aid = seeded.aid
    runner.withdraw_g.withdraw(aid)
    runner.notice_g.send(aid)
    q = "SELECT count(*) FROM checkpoints WHERE thread_id = ANY(%s)"
    assert seeded.execute(q, ([f"notice:{aid}", f"withdraw:{aid}"],)).fetchone()[0] > 0
    set_status(seeded, aid, "withdrawn", retain_until="2000-01-01", end_status="withdrawn")
    assert aid in [p["application_id"] for p in retention.run(seeded)["purged"]]
    assert seeded.execute(q, ([f"notice:{aid}", f"withdraw:{aid}"],)).fetchone()[0] == 0          # 안내·철회 thread 체크포인트도 지운다


def test_LG40_no_show_without_waiting_graph_goes_through_close_graph_node(seeded, runner):
    dates(seeded, close_at=+2)
    assert signals.no_show(seeded, close=runner.close_g, s2=runner) == 0                       # 마감 전에는 신호 대상이 없다
    dates(seeded, close_at=-1)
    assert signals.no_show(seeded, close=runner.close_g, s2=runner) == 1
    assert status(seeded, seeded.aid) == ("no_show", "no_show")
    cfg = runner.close_g._cfg(seeded.aid)
    assert runner.close_g.graph.get_state(cfg).values["result"] == {"no_show": True}           # 상태는 전형 마감 그래프의 노드가 바꿨다
    assert signals.no_show(seeded, close=runner.close_g, s2=runner) == 0                       # 여러 번 돌아도 같다(OP-03)


def test_LG40_IV02_no_show_resumes_s2_graph_waiting_for_staff(seeded, runner):
    aid = seeded.aid
    out = runner.start(aid)
    while out["status"] == "interrupted" and out["interrupt"]["type"] == "device_check":
        out = runner.resume(aid, {"phase": "S2", "ok": False})                                 # 장치 점검 3회 실패 → 담당자 대기
    assert out["interrupt"]["type"] == "wait_staff"
    dates(seeded, close_at=-1)
    assert signals.no_show(seeded, close=runner.close_g, s2=runner) == 1
    assert status(seeded, aid) == ("no_show", "no_show")
    assert runner.pending_interrupt(aid) is None                                               # S2 그래프가 wait_staff 노드에서 끝났다
    assert runner.close_g.graph.get_state(runner.close_g._cfg(aid)).values == {}               # 전형 마감 그래프는 쓰지 않았다

"""날짜 신호 작업(통합 TRD 3절, N75): 예약 작업은 "날짜가 됐다"는 신호만 보내고, 상태를 바꾸는 것은 코드 노드다(R2).
이 모듈의 함수는 모두 여러 번 돌아도 결과가 같다(이미 처리한 건은 대상에서 빠진다). LLM 호출은 없다.
S0(1차 평가 시작 T+7·1차 확정 T+14)과 S3(최종 확정 T+42)의 신호도 이 곳에서 보낸다."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import psycopg

from app.s3 import decide
from app.settings import database_url, settings
from app.service import notices, retention


def no_show(conn: psycopg.Connection, close=None, s2=None) -> int:
    """T+35(close_at) 신호: 전형 마감 뒤에도 응시를 마치지 않은 지원 건에 불참 신호를 보낸다(LG-40·42). 상태는 그래프 노드가 바꾼다(R2).
    - 화상 담당자 대기(S2.wait_staff)에 멈춘 건 → S2 그래프를 T35 신호로 재개(그 노드가 바꾼다).
    - 그 밖(기다리는 그래프가 없거나 다른 자리에 멈춘 건) → 전형 마감 그래프(close_graph)의 코드 노드."""
    from app.graph.close_graph import NO_SHOW_FROM
    n = 0
    for (aid,) in conn.execute("""SELECT a.application_id FROM applications a JOIN job_postings p USING(posting_code)
                                  WHERE a.status = ANY(%s) AND a.purged_at IS NULL AND now() >= p.close_at ORDER BY a.application_id""",
                               (list(NO_SHOW_FROM),)).fetchall():
        if s2 is not None and (s2.pending_interrupt(aid) or {}).get("type") == "wait_staff":
            s2.resume(aid, {"phase": "S2", "signal": "T35"})
            n += 1 if conn.execute("SELECT status FROM applications WHERE application_id=%s", (aid,)).fetchone()[0] == "no_show" else 0
            continue
        n += 1 if (close or _memory_close()).no_show(aid) else 0
    return n


def coding_expire(conn: psycopg.Connection, s1=None) -> int:
    """응시 시간이 끝난 코딩 세션을 잠그고(마지막 저장 코드 자동 제출) timeout 신호로 S1 그래프를 마저 돌린다(CT-31·S07). 여러 번 돌아도 같다."""
    from app.s1 import session as S
    n = 0
    for (aid,) in conn.execute("SELECT application_id FROM coding_session WHERE status='active' AND deadline_at IS NOT NULL AND deadline_at < now() ORDER BY session_id").fetchall():
        if S.expire_if_needed(conn, aid):
            n += 1
            if s1 is not None:
                try:
                    s1.signal(aid, "timeout")
                except Exception:  # noqa: BLE001  다음 주기에 다시 한다
                    pass
    return n


_sleep = time.sleep                          # 시험에서 바꾼다(백오프 대기를 실제로 기다리지 않게)


def _start_with_backoff(s0, aid: int) -> str:
    """지원 건 하나의 S0 시작. 호출 한도(429)에 걸리면 재시도 큐로: 지수 백오프로 최대 rate_limit_retries 번 다시 한다(NF-35).
    돌려주는 값: started | rate_limited(재시도를 다 씀, 다음 주기에 다시) | failed(그 밖의 실패, 다음 주기에 다시). 키 오류는 멈춘다."""
    from app.llm import router
    cfg = settings()["s0"]
    for attempt in range(int(cfg["rate_limit_retries"]) + 1):
        try:
            s0.start(aid)
            return "started"
        except router.AuthError:
            raise
        except router.RateLimited:
            if attempt >= int(cfg["rate_limit_retries"]):
                return "rate_limited"
            _sleep(float(cfg["backoff_base_seconds"]) * (2 ** attempt))
        except Exception:  # noqa: BLE001  그 밖의 실패는 그 건만 건너뛰고 다음 주기에 다시 한다(탈락시키지 않는다)
            return "failed"
    return "rate_limited"


def screen_start(conn: psycopg.Connection, s0=None) -> int:
    """T+7(screen_start_at) 신호: 그 공고의 제출된 지원 건마다 S0 그래프를 시작한다. 철회 건·이미 평가한 건은 대상이 아니다(여러 번 돌아도 같다).
    동시에 도는 건 수는 s0.batch_concurrency 로 제한한다(NF-35). 상태는 각 S0 그래프의 코드 노드가 바꾼다(R2)."""
    aids = [r[0] for r in conn.execute("SELECT application_id FROM v_screen_start_due ORDER BY application_id").fetchall()]
    if not aids:
        return 0
    g = s0 or _memory_s0()
    workers = max(1, min(int(settings()["s0"]["batch_concurrency"]), len(aids)))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(_start_with_backoff, g, aid) for aid in aids]
        results = [f.result() for f in futures]                 # 키 오류(AuthError)는 여기서 다시 던져진다
    return sum(1 for r in results if r == "started")


def screen_due(conn: psycopg.Connection, s0=None) -> int:
    """T+14(screen_due_at) 신호: S0 그래프가 마지막 결정으로 1차를 확정한다(합격 → 코딩 대기, 그 밖 → 불합격).
    평가가 없던 건도 S0 그래프의 expire_no_eval 노드가 미결정 → 불합격으로 확정한다(이 작업은 상태를 바꾸지 않는다, R2)."""
    n = 0
    for (aid,) in conn.execute("SELECT application_id FROM v_screen_due ORDER BY application_id").fetchall():
        r = (s0 or _memory_s0()).expire(aid)
        n += 1 if r.get("finalized") else 0
    return n


def notices_due(conn: psycopg.Connection, notice) -> dict:
    """안내 시각 신호: 보낼 안내가 있는 지원 건마다 안내 그래프(notice_graph, thread notice:{지원 건})를 시작한다.
    안내 행 만들기와 보내기는 그 그래프의 코드 노드가 한다(R2). 이 함수는 대상만 찾는다."""
    out = {"created": 0, "sent": 0, "failed": 0, "skipped": 0}
    for aid in notices.due_applications(conn):
        for k, v in notice.send(aid).items():
            out[k] = out.get(k, 0) + v
    return out


def _memory_s0():
    from langgraph.checkpoint.memory import MemorySaver

    from app.graph.s0_graph import S0Graphs
    return S0Graphs(database_url(), MemorySaver())


def _memory_close():
    from langgraph.checkpoint.memory import MemorySaver

    from app.graph.close_graph import CloseGraphs
    return CloseGraphs(database_url(), MemorySaver())


def daily(conn: psycopg.Connection, rd=None, *, graphs, notice, s0=None, s1=None, close=None, s2=None) -> dict:
    """한 번에 돌리는 묶음(시험 모드의 '다음 날짜로 넘기기' 뒤에도 같은 함수를 부른다).
    graphs(S3Graphs)·notice(NoticeGraphs)는 반드시 넘긴다: 보고서·발표일 확정·안내 발송은 그래프 노드만 한다(R2)."""
    out = {"screen_start": screen_start(conn, s0), "screen_due": screen_due(conn, s0)}          # S0 신호(T+7·T+14)
    out["coding_expired"] = coding_expire(conn, s1)                              # 응시 시간 종료 처리
    out["no_show"] = no_show(conn, close, s2)
    out["s3_reports"] = decide.retry_missing_reports(conn, graphs)           # 보고서가 빠진 건 다시 만들기
    out["rank_final"] = decide.rank_finalize_due(conn, None, graphs)              # 전형 마감 뒤 순위 확정 패스
    out["final_announced"] = decide.finalize_announced(conn, graphs)        # 발표일(T+42) 확정(system:final_expired)
    out["notices"] = notices_due(conn, notice)                               # 안내 시각 신호 → 안내 그래프 노드가 만들고 보낸다
    out["retention"] = retention.run(conn, rd)
    return out

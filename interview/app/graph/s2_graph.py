"""S2 LangGraph(StateGraph). 코드가 흐름을 쥐고 LLM 은 글만 만든다(LG-01).
- State 에는 진행 위치와 키만 둔다(LG-10). 글은 DB 에 있고 노드는 시작할 때 DB 에서 다시 읽는다(LG-11).
- 멈춤은 모두 interrupt: 장치 점검, 담당자 대기, 문항 답변(1·2번, 규칙판, 에이전트 도구 ask_candidate). interrupt 앞 노드에는 부작용이 없다(LG-31).
- 에이전트판: agent ⇄ tools 고리. 문항당 호출 8·전체 80·문항 시간(agent.item_seconds, 지금 300초)·재촉 2회를 넘으면 그 문항만 규칙판으로 대체한다(IV-A06).
- 상태 변경(coding → interview, no_show)은 이 그래프의 코드 노드만 한다(R2)."""
from __future__ import annotations

import json
import time
from typing import Any, Callable, TypedDict

import psycopg
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.llm import router
from app.llm.mask import find_forbidden
from app.s2 import affect, agent_tools, context, rule_runner, runstore, summary
from app.s2.toolbox import Toolbox
from app.settings import database_url, settings

AGENT_V, RULE_V = context.GRAPH_VERSION_AGENT, context.GRAPH_VERSION_RULE
from app.s2.checks import DOC_ID  # noqa: E402  문서 ID 식은 한 곳(checks)에만 둔다


class S2State(TypedDict, total=False):
    graph_version: str
    application_id: int
    phase: str
    session_id: int
    s2: dict                 # runstore.dump_run — 문서 ID·주제·카운터뿐(본문 없음)
    prog: dict               # {counted, pending, total}
    flags: list[str]
    agent: dict              # 카운터: calls_total, calls_item, item_ms, nudges
    messages: list           # 에이전트 메시지(도구 결과는 데이터 태그로 감싼 것)
    pending_qid: str | None  # 규칙판이 만든 질문
    item_fallback: bool
    rejected: str | None
    device_ok: bool
    device_failed: bool
    consent: dict
    identity: dict
    result: dict
    done: bool


def version_for(agent: bool) -> str:
    return AGENT_V if agent else RULE_V


class Deps:
    """DB 연결 공급. 노드마다 짧게 열고 닫는다(체크포인트와 별도)."""

    def __init__(self, url: str | None = None, ce_fn=None, s3=None):
        self.url = url or database_url()
        self.s3 = s3                  # S3Graphs. S2 가 끝나면 S3 그래프를 시작한다
        self.ce_fn = ce_fn            # 시험에서만 주입한다. None 이면 서버 안 CE 모델(bge-reranker-v2-m3)

    def connect(self) -> psycopg.Connection:
        return psycopg.connect(self.url, autocommit=True)


def _prog(run) -> dict:
    s = settings()["s2"]
    pend = any(not t.scored for t in run.turns)
    return {"counted": len(run.counted()), "pending": pend, "total": s["total_items"]}


def _ask_fn(view: dict) -> dict:
    """답변 대기(⏸). interrupt 는 재개 값을 돌려준다. 앞 코드에 부작용이 없어야 한다(LG-31)."""
    v = interrupt({"type": "ask", **view})
    return {"status": v["status"], "text": v.get("text", ""), "source": v.get("source", "voice"), "input_ms": v.get("input_ms"),
            "raw": v.get("raw"), "edit_ratio": v.get("edit_ratio")}


def _no_answer(view: dict) -> dict:
    raise RuntimeError("이 노드는 답변을 기다리지 않는다")


def build_graph(deps: Deps, checkpointer) -> Any:
    cfg = settings()
    s2cfg, agcfg = cfg["s2"], cfg["agent"]

    def make_tb(conn, state, answer_fn=_no_answer) -> Toolbox:
        ctx = context.build_ctx(conn, state["application_id"])
        run = runstore.load_run(conn, state["s2"])
        return Toolbox(conn, run, ctx, answer_fn, ce_fn=deps.ce_fn)

    # ------------------------------------------------------------------ 시작 조건
    def gate(state: S2State) -> dict:
        """IV-04: 지원 건이 화상 대기(코딩 끝남)이고 응시 기간 안이다. 조건 밖 시작은 거절한다."""
        with deps.connect() as c:
            row = c.execute(
                """SELECT a.status, p.exam_from, p.close_at, now() FROM applications a
                   JOIN job_postings p ON p.posting_code=a.posting_code WHERE a.application_id=%s""", (state["application_id"],)).fetchone()
            if not row:
                return {"rejected": "NO_SUCH_APPLICATION"}
            status, exam_from, close_at, now = row
            if status not in ("coding", "interview"):
                return {"rejected": "STATUS_NOT_READY"}
            if (exam_from and now < exam_from) or (close_at and now > close_at):
                return {"rejected": "OUTSIDE_EXAM_WINDOW"}
            done = c.execute("SELECT 1 FROM interview_session WHERE application_id=%s AND status='finished'",
                             (state["application_id"],)).fetchone()
            if done:
                return {"rejected": "ALREADY_FINISHED"}
        return {"phase": "S2", "rejected": None, "flags": state.get("flags", [])}

    # ------------------------------------------------------------------ 장치 점검(IV-01·02): 화상 직전 한 번, 최대 3회
    def device_check(state: S2State) -> dict:
        with deps.connect() as c:
            tries = c.execute("SELECT count(*) FROM device_check WHERE application_id=%s AND phase='S2'",
                              (state["application_id"],)).fetchone()[0]
        v = interrupt({"type": "device_check", "try": tries + 1, "max": s2cfg["device_tries"]})
        ok = bool(v["ok"])
        with deps.connect() as c:
            c.execute("""INSERT INTO device_check(application_id,try_no,ok,detail,phase) VALUES(%s,%s,%s,%s,'S2')
                         ON CONFLICT DO NOTHING""",
                      (state["application_id"], tries + 1, ok, json.dumps({"error_code": v.get("error_code"), **(v.get("detail") or {})})))
            failed = (not ok) and tries + 1 >= s2cfg["device_tries"]
            if failed:   # 문의하기 → 관리자 화면에 알림 1건(IV-02). 시스템은 알림까지만 한다
                c.execute("""INSERT INTO admin_notifications(kind,application_id,body) VALUES('device_check_failed',%s,%s)""",
                          (state["application_id"], "장치 점검 3회 실패 — 문의하기"))
        return {"device_ok": ok, "device_failed": failed}

    def wait_staff(state: S2State) -> dict:
        """⏳ 담당자 대기: 조치 종류 없음. 전형 마감 신호(T+35)에 불참으로 처리한다(상태는 코드 노드가 바꾼다, R2)."""
        interrupt({"type": "wait_staff"})
        with deps.connect() as c:
            c.execute("UPDATE applications SET status='no_show', end_status='no_show' WHERE application_id=%s AND status IN ('coding','interview') AND purged_at IS NULL",
                      (state["application_id"],))
        return {"rejected": "NO_SHOW", "phase": "done"}

    # ------------------------------------------------------------------ 동의와 본인 확인(FR-01~03)
    def consent_gate(state: S2State) -> dict:
        with deps.connect() as c:
            rows = dict(c.execute("SELECT kind, agreed FROM applicant_consents WHERE application_id=%s",
                                  (state["application_id"],)).fetchall())
        if not rows.get("external_ai"):          # N21: 외부 AI 처리 동의는 응시 조건
            return {"rejected": "CONSENT_REQUIRED"}
        return {"consent": {"external_ai": True, "biometric": bool(rows.get("biometric")), "affect": bool(rows.get("affect"))}}

    def identity_verify(state: S2State) -> dict:
        """FR-01~03. 시험 지원자·기준 사진 없음 → 건너뛰고 '기준 사진 없음'으로 기록(결정 11-15). 실패·거부가 면접을 막지 않는다."""
        with deps.connect() as c:
            row = c.execute("""SELECT a.is_test, pii.photo_path FROM applications a
                               LEFT JOIN candidate_pii pii ON pii.candidate_id=a.candidate_id WHERE a.application_id=%s""",
                            (state["application_id"],)).fetchone()
        is_test, photo = row
        if is_test or not photo:
            return {"identity": {"status": "skipped_no_reference"}}
        if not state["consent"]["biometric"]:    # 동의 없이 인증 호출 0건(FR-02) → 사람 확인 경로(FR-03)
            return {"identity": {"status": "human_review", "reason": "no_biometric_consent"}}
        with deps.connect() as c:                       # 사전 점검에서 서버가 직접 잰 결과(device_check.detail.identity)
            d = c.execute("""SELECT detail->'identity' FROM device_check WHERE application_id=%s AND ok ORDER BY try_no DESC LIMIT 1""",
                          (state["application_id"],)).fetchone()
        if d and d[0]:
            return {"identity": d[0]}
        return {"identity": {"status": "pending_media"}}   # 점검 때 확인하지 못했으면 영상 연결(WebRTC) 뒤에 한다

    # ------------------------------------------------------------------ 준비(CAN-011): 세션, 주제 순서, 1·2번 질문
    def prepare(state: S2State) -> dict:
        with deps.connect() as c:
            ctx = context.build_ctx(c, state["application_id"])
            agent = state["graph_version"] == AGENT_V
            live = c.execute("SELECT session_id FROM interview_session WHERE application_id=%s AND status IN ('ready','running','paused')",
                             (state["application_id"],)).fetchone()
            if live:
                sid = live[0]
                run = runstore.load_run(c, {"session_id": sid, "application_id": state["application_id"]})
            else:
                run = context.start_session(c, state["application_id"], ctx, agent=agent, consent_api=True)
                sid = run.session_id
            affect.ensure_run(c, sid, state["application_id"])        # 감정 동의를 세션에 복사한다(IV-70)
            tb = Toolbox(c, run, ctx, _no_answer, ce_fn=deps.ce_fn)
            if not run.topic_order:
                tb.prepare_topics()
            c.execute("UPDATE interview_session SET topic_order=%s, settings = settings || %s::jsonb WHERE session_id=%s",
                      (run.topic_order, json.dumps({"identity": state.get("identity", {}), "consent": state.get("consent", {})}), sid))
            c.execute("UPDATE applications SET status='interview' WHERE application_id=%s AND status='coding'", (state["application_id"],))
            for n in (1, 2):
                if not any(t.kind == f"q{n}" for t in run.turns):
                    tb.make_nontech(n)                       # 준비 때 만들어 저장한다(재개해도 행이 두 번 생기지 않는다)
            return {"session_id": sid, "s2": runstore.dump_run(run), "prog": _prog(run),
                    "agent": {"calls_total": 0, "calls_item": 0, "item_ms": 0, "nudges": 0}, "messages": [], "item_fallback": False,
                    "pending_qid": None, "done": False}

    # ------------------------------------------------------------------ 1·2번(두 판 모두 코드가 진행)
    def nontech_ask(n: int) -> Callable:
        def node(state: S2State) -> dict:
            with deps.connect() as c:
                tb = make_tb(c, state, _ask_fn)
                t = next(x for x in tb.run.turns if x.kind == f"q{n}")
                if not t.scored and not t.asked:
                    tb.ask_candidate(t.qid)                   # ⏸ 답변 대기. 답을 받으면 DB 에 저장된다
                return {"s2": runstore.dump_run(tb.run)}
        return node

    def nontech_score(n: int) -> Callable:
        def node(state: S2State) -> dict:
            with deps.connect() as c:
                tb = make_tb(c, state)
                t = next(x for x in tb.run.turns if x.kind == f"q{n}")
                if not t.scored:
                    tb.score_answer(t.qid)
                return {"s2": runstore.dump_run(tb.run), "prog": _prog(tb.run)}
        return node

    # ------------------------------------------------------------------ 에이전트판
    def _initial_message(tb: Toolbox) -> list[dict]:
        r = tb.run
        asked = [t.question for t in r.turns if t.track == "tech" and t.kind != "supp"]
        info = {"items_done": len(r.counted()), **tb.allowed_next(), "already_asked": asked[-6:]}
        return [{"role": "user", "content": agent_tools.result_for_agent(info) + "\n지금까지의 진행입니다. 도구를 부르세요."}]

    def _agent_text(messages: list[dict]) -> str:
        return json.dumps(messages, ensure_ascii=False, default=str)

    def agent_node(state: S2State) -> dict:
        ag = dict(state["agent"])
        flags = list(state.get("flags", []))
        with deps.connect() as c:
            tb = make_tb(c, state)
            msgs = list(state.get("messages") or [])
            if not msgs:
                msgs = _initial_message(tb)
            # 상한(코드 카운터, R7·IV-A06): 넘으면 그 문항만 규칙판으로
            reason = None
            if ag["calls_total"] >= agcfg["calls_total"]:
                reason = "agent_total_limit"
            elif ag["calls_item"] >= agcfg["calls_per_item"]:
                reason = "agent_item_calls_limit"
            elif ag["item_ms"] >= agcfg["item_seconds"] * 1000:
                reason = "agent_item_time_limit"
            elif ag["nudges"] > agcfg["nudges"]:
                reason = "agent_nudge_limit"
            if reason:
                return {"item_fallback": True, "flags": flags + [reason], "messages": []}
            # 보내기 직전 금지 낱말 재검사(IV-A05). 문서 ID 글자는 뺀다. 남아 있으면 보내지 않고 규칙판으로
            words = _forbid_words(c, tb.run)
            if words and find_forbidden(DOC_ID.sub("", _agent_text(msgs)), words):
                return {"item_fallback": True, "flags": flags + ["agent_forbidden_in_message"], "messages": []}
            t0 = time.time()
            # R5·NF-21: 외부 에이전트에 보내는 글도 가린다(질문 글에 인용된 답변 등). 상태의 메시지는 그대로 두고 보내는 사본만 가린다
            out_msgs = json.loads(tb.ctx["blind"].mask(json.dumps(msgs, ensure_ascii=False)))
            try:
                resp = router.call_agent(c, state["session_id"], len(tb.run.counted()) + 1, agent_tools.SYSTEM, out_msgs, agent_tools.TOOLS)
            except router.AuthError:
                raise                                        # 401·403: 대체 없이 멈춘다(IV-A08)
            except Exception as e:  # noqa: BLE001           그 밖의 실패·시간 초과: 규칙판 대체
                return {"item_fallback": True, "flags": flags + [f"agent_error:{type(e).__name__}"], "messages": []}
            ms = int((time.time() - t0) * 1000)
        ag["calls_total"] += 1
        ag["calls_item"] += 1
        ag["item_ms"] += ms
        content = resp["content"]
        uses = [b for b in content if b["type"] == "tool_use"]
        if not uses:                                          # 도구를 안 불렀다 → 재촉(최대 2회)
            ag["nudges"] += 1
            texts = [b for b in content if b["type"] == "text"] or [{"type": "text", "text": "(빈 응답)"}]
            msgs = msgs + [{"role": "assistant", "content": texts},
                           {"role": "user", "content": "도구를 부르세요. 글만 쓰지 마세요."}]
            return {"agent": ag, "messages": msgs}
        first = uses[0]                                       # 병렬 호출이면 첫 번째만 쓴다(IV-A07)
        keep = [b for b in content if b["type"] == "text"][:1] + [first]
        return {"agent": ag, "messages": msgs + [{"role": "assistant", "content": keep}]}

    def _forbid_words(c, run) -> list[str]:
        docs = sorted({d for t in run.turns if t.min_tier in (1, 2) for d in t.doc_ids})
        if not docs:
            return []
        rows = c.execute("SELECT forbid FROM doc_chunks WHERE doc_id = ANY(%s)", (docs,)).fetchall()
        return sorted({w for (f,) in rows for w in f})

    def tools_node(state: S2State) -> dict:
        last = state["messages"][-1]
        use = next(b for b in last["content"] if b["type"] == "tool_use")
        ag = dict(state["agent"])
        t0 = time.time()
        with deps.connect() as c:
            tb = make_tb(c, state, _ask_fn)
            res = agent_tools.dispatch(tb, use["name"], use["input"])   # ask_candidate 는 여기서 ⏸ (앞에 쓰기 없음, IV-A09)
            ms = int((time.time() - t0) * 1000)
            if use["name"] != "ask_candidate":
                ag["item_ms"] += ms                           # 응답 대기 시간은 문항 시간(item_seconds)에 세지 않는다
            update: dict = {"s2": runstore.dump_run(tb.run), "prog": _prog(tb.run)}
            msgs = list(state["messages"])
            if use["name"] == "score_answer" and res.get("ok") and not res.get("next", {}).get("allowed") == ["supp"]:
                ag.update({"calls_item": 0, "item_ms": 0, "nudges": 0})   # 문항이 끝났다 → 문항 카운터 초기화
                msgs = None                                                # 다음 문항은 새 요약으로 시작한다(메시지가 쌓이지 않게)
            if use["name"] == "end_interview" and res.get("ok"):
                update["done"] = True
        if msgs is None:
            msgs = []
        else:
            msgs.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": use["id"],
                                                       "content": agent_tools.result_for_agent(res)}]})
        update.update({"agent": ag, "messages": msgs})
        return update

    # ------------------------------------------------------------------ 규칙판(대체 경로, 문항 단위)
    def rule_make(state: S2State) -> dict:
        with deps.connect() as c:
            tb = make_tb(c, state)
            q = rule_runner.next_rule_question(tb)
            return {"s2": runstore.dump_run(tb.run), "pending_qid": q["question_id"], "prog": _prog(tb.run)}

    def rule_ask(state: S2State) -> dict:
        with deps.connect() as c:
            tb = make_tb(c, state, _ask_fn)
            t = tb.run.by_qid(state["pending_qid"])
            if t is not None and not t.asked and not t.scored:
                tb.ask_candidate(t.qid)
            return {"s2": runstore.dump_run(tb.run)}

    def rule_score(state: S2State) -> dict:
        with deps.connect() as c:
            tb = make_tb(c, state)
            t = tb.run.by_qid(state["pending_qid"])
            if t is not None and not t.scored:
                tb.score_answer(t.qid)
            supp_needed = tb.allowed_next().get("allowed") == ["supp"]
            ag = dict(state["agent"])
            if not supp_needed:
                ag.update({"calls_item": 0, "item_ms": 0, "nudges": 0})
            return {"s2": runstore.dump_run(tb.run), "prog": _prog(tb.run), "agent": ag, "pending_qid": None,
                    "item_fallback": False if not supp_needed else state.get("item_fallback", False), "messages": []}

    # ------------------------------------------------------------------ 마무리
    def finish(state: S2State) -> dict:
        with deps.connect() as c:
            ctx = context.build_ctx(c, state["application_id"])
            run = runstore.load_run(c, state["s2"])
            res = rule_runner.finish(c, run, ctx, state["graph_version"])
            flags = list(state.get("flags", []))
            try:                                                 # 총평: 외부 API 가 코드 점수를 받아 문장만 쓴다(IV-59)
                rep = summary.build(c, run.session_id, state["application_id"])
                if rep:
                    summary.save(c, run.session_id, rep)
                else:
                    flags.append("summary_skipped")
            except router.AuthError:
                raise
            except Exception as e:  # noqa: BLE001  총평이 실패해도 면접 결과는 그대로(LG-53)
                flags.append(f"summary_failed:{type(e).__name__}")
            try:                                                 # 감정 참고 수치 일괄 작업: 실패해도 보고서는 진행한다(FR-04b)
                st = affect.run_batch(c, run.session_id)
                if st == "failed":
                    flags.append("affect_failed")
            except router.AuthError:
                raise
            except Exception as e:  # noqa: BLE001
                flags.append(f"affect_failed:{type(e).__name__}")
            try:                                                 # S3: 보고서(judge→verify→report) 와 순위 요청 처리. 상태는 S3 코드 노드가 report_ready 로 바꾼다(R2)
                posting = c.execute("SELECT posting_code FROM applications WHERE application_id=%s", (state["application_id"],)).fetchone()[0]
                if deps.s3 is not None:
                    deps.s3.start(state["application_id"])                # S3 그래프: load → checks → judge → verify → report → hr_decide ⏸
                    deps.s3.rank(posting)                                  # 공고 순위 그래프: 대기 요청 처리
                else:                                                      # S3 그래프가 없으면 만들지 않는다(그래프 밖 대체 경로 없음). 일일 작업이 다시 시도한다
                    flags.append("s3_skipped:no_graph")
            except router.AuthError:
                raise
            except Exception as e:  # noqa: BLE001  S3 가 실패해도 면접 기록은 그대로다. 일일 작업이 다시 시도한다
                flags.append(f"s3_failed:{type(e).__name__}")
        return {"phase": "S3", "result": {"tech_score": res["tech_score"], "provisional": res["provisional"]}, "done": True, "flags": flags}

    # ------------------------------------------------------------------ 분기
    def after_gate(state: S2State) -> str:
        return END if state.get("rejected") else "device_check"

    def after_device(state: S2State) -> str:
        if state.get("device_ok"):
            return "consent_gate"
        return "wait_staff" if state.get("device_failed") else "device_check"

    def after_consent(state: S2State) -> str:
        return END if state.get("rejected") else "identity_verify"

    def loop_router(state: S2State) -> str:
        p = state["prog"]
        if state.get("done") or (p["counted"] >= p["total"] and not p["pending"]):
            return "finish"
        if state["graph_version"] == AGENT_V and not state.get("item_fallback"):
            return "agent"
        return "rule_make"

    def after_agent(state: S2State) -> str:
        if state.get("item_fallback"):
            return "rule_make"
        last = state["messages"][-1] if state.get("messages") else None
        if last and last["role"] == "assistant" and any(b["type"] == "tool_use" for b in last["content"]):
            return "tools"
        return "agent"

    def after_tools(state: S2State) -> str:
        return "finish" if state.get("done") else "agent"

    g = StateGraph(S2State)
    for name, fn in [("gate", gate), ("device_check", device_check), ("wait_staff", wait_staff), ("consent_gate", consent_gate),
                     ("identity_verify", identity_verify), ("prepare", prepare), ("q1_ask", nontech_ask(1)), ("q1_score", nontech_score(1)),
                     ("q2_ask", nontech_ask(2)), ("q2_score", nontech_score(2)), ("agent", agent_node), ("tools", tools_node),
                     ("rule_make", rule_make), ("rule_ask", rule_ask), ("rule_score", rule_score), ("finish", finish)]:
        g.add_node(name, fn)
    g.add_edge(START, "gate")
    g.add_conditional_edges("gate", after_gate, ["device_check", END])
    g.add_conditional_edges("device_check", after_device, ["consent_gate", "wait_staff", "device_check"])
    g.add_edge("wait_staff", END)
    g.add_conditional_edges("consent_gate", after_consent, ["identity_verify", END])
    g.add_edge("identity_verify", "prepare")
    g.add_edge("prepare", "q1_ask")
    g.add_edge("q1_ask", "q1_score")
    g.add_edge("q1_score", "q2_ask")
    g.add_edge("q2_ask", "q2_score")
    g.add_conditional_edges("q2_score", loop_router, ["finish", "agent", "rule_make"])
    g.add_conditional_edges("agent", after_agent, ["tools", "agent", "rule_make"])
    g.add_conditional_edges("tools", after_tools, ["finish", "agent"])
    g.add_edge("rule_make", "rule_ask")
    g.add_edge("rule_ask", "rule_score")
    g.add_conditional_edges("rule_score", loop_router, ["finish", "agent", "rule_make"])
    g.add_edge("finish", END)
    return g.compile(checkpointer=checkpointer)

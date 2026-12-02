"""S3 보고서 만들기: checks → judge → verify → report(S3 흐름 2~5, 6.2절). 상태 변경은 이 코드 노드만 한다(R2, S3-02).
- judge 는 외부 Anthropic(입력은 가린 글·tier 0·3). 호출 최대 3회(최초 1 + 형식 재요청 1 + verify 재요청 1, S3-32). 호출 실패는 재시도 2회 뒤 지연 보고서.
- 키 오류(401·403)는 재시도 없이 멈춘다(AuthError 를 위로 던진다). 판 불일치는 멈춘다(EvidenceOtherVersion).
- 점수는 보고서에 복사하지 않는다. 뷰가 원래 표에서 읽는다(S3-23)."""
from __future__ import annotations

import hashlib
import json

import psycopg

from app.llm import router
from app.llm.mask import find_forbidden, mask_pii
from app.prompts import s3 as P
from app.s2 import scoring
from app.s3 import load as loader
from app.s3.schemas import FinalJudge
from app.s3.verify import verify
from app.settings import settings

MAX_JUDGE_CALLS = 3
TRANSIENT_RETRIES = 2


# ------------------------------------------------------------------ 확인 필요(코드)
def checks(conn: psycopg.Connection, ctx: dict) -> list[dict]:
    out: list[dict] = []
    pol = conn.execute("SELECT gate_tech FROM hiring_policy WHERE id=1").fetchone()
    gate_tech = float(pol[0])
    c, tech = ctx["coding"], ctx["result"]["tech_score"]
    band = settings()["s3"]["near_line_band"]                                  # 기준선 ±5 (S3-42, N48)
    if c is None or c["q3_scaled"] is None:
        out.append({"kind": "coding_missing", "text": "코딩 3번 점수가 없습니다"})
    elif not c["q3_grade"]:
        out.append({"kind": "grade_missing", "text": "3번 등급 없음"})
    else:
        g = conn.execute("SELECT min_q3 FROM gate_coding_by_grade WHERE grade=%s", (c["q3_grade"],)).fetchone()
        if g and abs(c["q3_scaled"] - float(g[0])) <= band:
            out.append({"kind": "near_line", "text": f"코딩 3번 점수가 기준선 근처입니다({c['q3_grade']} 기준 {float(g[0]):g}점 ±{band})"})
    if tech is not None and abs(tech - gate_tech) <= band:
        out.append({"kind": "near_line", "text": f"화상 기술 점수가 기준선 근처입니다(기준 {gate_tech:g}점 ±{band})"})
    near = [t["item"] for t in ctx["turns"] if t["score"] is not None and scoring.near_line(float(t["score"]))]
    if near:
        out.append({"kind": "near_line_items", "text": f"문항 점수가 기준선 근처인 문항: {', '.join(map(str, near))}번"})
    no_ans = [t["item"] for t in ctx["turns"] if t["no_answer"]]
    if no_ans:
        out.append({"kind": "no_answer", "text": f"무응답 문항: {', '.join(map(str, no_ans))}번"})
    if ctx["result"]["provisional"]:
        out.append({"kind": "provisional", "text": "화상 점수가 확정이 아닙니다(평가 실패 문항 있음)"})
    if "context_eval_missing" in ctx["flags"]:
        out.append({"kind": "context_eval", "text": "맥락 평가가 없습니다"})
    for f in ctx["flags"]:
        if f.startswith("꼬리 "):
            out.append({"kind": "excluded_tail", "text": f})
    n = conn.execute("SELECT count(*) FROM proctor_events WHERE application_id=%s", (ctx["application_id"],)).fetchone()[0]
    if n:
        out.append({"kind": "proctor", "text": f"응시 중 감독 기록이 {n}건 있습니다(평가에는 반영되지 않음)"})
    return out


# ------------------------------------------------------------------ 프롬프트 조립(S3-12)
def build_prompt(ctx: dict, notes: str = "") -> str:
    prompt = P.render(P.JUDGE, facts=P.facts_json(loader.judge_facts(ctx))) + (f"\n[수정 요청] {notes}" if notes else "")
    # tier 1·2 청크 본문은 처음부터 넣지 않는다. 그래도 금지 낱말이 남아 있으면 멈춘다(assert, R4)
    assert not find_forbidden(prompt, ctx["forbid"]), "금지 낱말이 든 프롬프트는 외부로 보낼 수 없다"
    for term in ctx["terms"]:
        assert term not in prompt, "개인정보가 든 프롬프트는 외부로 보낼 수 없다"
    return prompt


def input_hash(ctx: dict) -> str:
    """judge 입력 해시(S3-14): 감독·감정·출처·수정률·카드·개정 번호를 바꿔도 같아야 한다."""
    return hashlib.sha256(json.dumps(loader.judge_facts(ctx), ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:16]


# ------------------------------------------------------------------ judge 호출
class JudgeFormatError(RuntimeError):
    """응답을 JSON 으로 읽지 못함(잘림 등). 그래프가 형식 재요청 1회로 다룬다(11-25)."""


class JudgeFailed(RuntimeError):
    pass


def _ask(conn, ctx, prompt: str, attempt: int, meta: dict) -> dict:
    last: Exception | None = None
    for _ in range(1 + TRANSIENT_RETRIES):
        try:
            return router.call(conn, ctx["session_id"], None, "final_judge", prompt, 3, forbid=ctx["forbid"], pii=ctx["terms"],
                               max_tokens=settings()["s3"]["judge_max_tokens"], meta={**meta, "attempt": attempt}, final_app=ctx["application_id"], node="judge", attempt=attempt)
        except (router.AuthError, router.LeakError):
            raise
        except Exception as e:  # noqa: BLE001  일시 실패(시간 초과 등)는 재시도한다. 형식 오류는 호출자가 판단한다
            last = e
            if isinstance(e, (json.JSONDecodeError,)):
                raise JudgeFormatError(f"JSONDecodeError: {str(e)[:120]}") from e
    raise JudgeFailed(f"{type(last).__name__}: {str(last)[:120]}")


def _scrub_pii(j: FinalJudge, terms: list[str]) -> bool:
    """S3-16: 개인정보 낱말이 있으면 가림 표시로 바꾼다. 바꿔도 남으면 그 항목을 뺀다."""
    changed = False

    def fix(t: str) -> str:
        nonlocal changed
        m = mask_pii(t or "", terms)
        changed |= m != (t or "")
        return m
    for sec in ("tech_strengths", "tech_weaknesses", "nontech"):
        for it in getattr(j, sec):
            it.text = fix(it.text)
            for r in it.refs:
                r.quote = fix(r.quote) if r.quote else r.quote
    j.contradictions = [fix(x) for x in j.contradictions]
    j.overall, j.conclusion_reason = fix(j.overall), fix(j.conclusion_reason)
    j.followup_questions = [fix(x) for x in j.followup_questions]
    return changed


# ------------------------------------------------------------------ 보고서 저장(R10: 쌓기만)
SECTIONS = ("tech_strengths", "tech_weaknesses", "nontech")


def save_report(conn: psycopg.Connection, ctx: dict, judge: FinalJudge | None, info: dict, check_list: list[dict]) -> int:
    aid, sid = ctx["application_id"], ctx["session_id"]
    delayed = judge is None
    v = info.get("verify", {})
    auto_hold = bool(v.get("auto_hold")) and not delayed
    conclusion = None if delayed else ("hold" if auto_hold else (judge.conclusion if judge else None))
    reason = None if delayed else (f"자동 보류: {v.get('hold_reason')}" if auto_hold else (judge.conclusion_reason or None))
    contradictions = [] if delayed else judge.contradictions
    all_checks = check_list + [{"kind": "contradiction", "text": t} for t in contradictions]
    flags = list(ctx["flags"]) + list(info.get("flags", []))
    if delayed:
        flags.append("delayed")
    with conn.transaction():
        ver = conn.execute("SELECT coalesce(max(version),0)+1 FROM final_report WHERE application_id=%s AND interview_session_id=%s", (aid, sid)).fetchone()[0]
        rid = conn.execute(
            """INSERT INTO final_report(application_id,interview_session_id,version,graph_version,corpus_version,status,checks,judge,conclusion,
                 conclusion_reason,auto_hold,verify,flags,llm_provider,llm_model,prompt_version,judge_calls)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING report_id""",
            (aid, sid, ver, ctx["graph_version"], ctx["corpus_version"], "delayed" if delayed else "ok",
             json.dumps(all_checks, ensure_ascii=False), None if delayed else json.dumps(judge.model_dump(), ensure_ascii=False),
             conclusion, reason, auto_hold, json.dumps(v, ensure_ascii=False, default=str), json.dumps(flags, ensure_ascii=False),
             "anthropic", settings()["llm"]["external"]["model"], P.VERSION, info.get("calls", 0))).fetchone()[0]
        if not delayed:
            for sec in SECTIONS:
                for ordn, it in enumerate(getattr(judge, sec)):
                    for n, r in enumerate(it.refs):
                        conn.execute("INSERT INTO final_report_ref(report_id,section,ord,n,src,ref_id,quote,talent_id) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
                                     (rid, sec, ordn, n, r.src, r.id, r.quote, getattr(it, "talent_id", None)))
            for n, r in enumerate(judge.conclusion_refs):
                if r.id in loader.valid_ref_ids(ctx).get(r.src, set()):
                    conn.execute("INSERT INTO final_report_ref(report_id,section,ord,n,src,ref_id,quote) VALUES(%s,'conclusion',0,%s,%s,%s,%s)",
                                 (rid, n, r.src, r.id, r.quote))
        # 상태 변경은 코드 노드(여기)에서만: 보고서가 저장되면 report_ready(DB 트리거가 보고서 존재를 확인한다)
        conn.execute("UPDATE applications SET status='report_ready' WHERE application_id=%s AND status='interview'", (aid,))
        if conclusion == "recommend":
            conn.execute("INSERT INTO rank_request(posting_code,application_id,report_id) VALUES(%s,%s,%s)", (ctx["posting_code"], aid, rid))
        if delayed:
            conn.execute("INSERT INTO admin_notifications(kind,application_id,body) VALUES('report_delayed',%s,%s)",
                         (aid, "judge 호출 실패로 보고서가 지연되었습니다(수치·문항표·확인 필요만 보입니다)"))
    return rid


def make_report(conn: psycopg.Connection, application_id: int, graphs) -> int:
    """지원 건 하나의 S3 보고서를 만든다(S3 그래프 실행). graphs(S3Graphs)는 반드시 넘긴다: 저장과 상태 변경(report_ready)은
    그 그래프의 report 노드만 한다(R2). 그래프 없이 스스로 만들어 돌리는 대체 경로는 없다.
    멈추는 경우: 판 불일치, 키 오류, 금지 낱말 assert."""
    if graphs is None:
        raise ValueError("make_report 에는 S3 그래프(S3Graphs)를 넘겨야 한다(R2)")
    state = graphs.start(application_id)
    return int(state["report_id"])

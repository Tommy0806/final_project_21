"""D 관리자 API(ADM-020·021·022): 문서 올리기·확인, 인력 요청 검토, 공고 본문·게시. 사람이 하는 세 단계는 그래프 재개 값으로 이어진다(LG-34).
알림은 관리자 화면 안에서만 준다(DOC-105). 지원자 화면 응답에는 공고 코드가 없다(DOC-98)."""
from __future__ import annotations

import threading

import psycopg
from fastapi import Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from app.api import auth
from app.d import posting as PO
from app.d import runs, staffing as ST
from app.service import delays
from app.skills import service as skill_svc
from app.service import test_clock as TC
from app.settings import database_url, settings


def _db() -> psycopg.Connection:
    return psycopg.connect(database_url(), autocommit=True)


class DocEditIn(BaseModel):
    tier: int | None = None
    visibility: dict[str, str] | None = None
    forbid: list[str] | None = None


class FinalIn(BaseModel):
    final: dict


class ReasonIn(BaseModel):
    reason: str = ""


class ApproveIn(BaseModel):
    approve: bool = True


class SkillRegisterIn(BaseModel):
    token: str
    category: str
    name: str | None = None


class SkillAliasIn(BaseModel):
    token: str
    skill_id: int


class BodyIn(BaseModel):
    body: str
    title: str | None = None


def _jsonable(o):
    import datetime as _dt
    import decimal as _dc
    if isinstance(o, dict):
        return {k: _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, (_dt.datetime, _dt.date)):
        return o.isoformat()
    if isinstance(o, _dc.Decimal):
        return float(o)
    return o


def _resume(orch, run_id: int, value: dict) -> dict:
    try:
        return orch.runner.d.resume(run_id, value)
    except LookupError:
        raise HTTPException(409, {"code": "NOT_WAITING", "message": "이어갈 단계가 아닙니다. 새로고침해 주세요"})


def _result(res: dict, status_map: dict | None = None) -> dict:
    if res.get("error"):
        code = res["error"]
        raise HTTPException(422 if code in ("STAFFING_INVALID", "CONFIRM_REJECTED", "REASON_REQUIRED", "TIER_DOWNGRADE_BLOCKED") else 409,
                            {"code": code, "message": res.get("message", code), "errors": res.get("errors")})
    return res


def register(app, orch) -> None:
    # ------------------------------------------------------------------ ADM-022 문서 올리기
    @app.get("/api/admin/doc-runs")
    def doc_runs(_: int = Depends(auth.admin_guard)):
        with _db() as c:
            return {"items": runs.list_runs(c), "tracing_notice": bool(settings().get("tracing", {}).get("langsmith_full")),
                    "tracing_text": "시험 판: 올린 문서 내용이 추적 도구(LangSmith)에 기록됩니다",
                    # UI-214(N61, R4): 문서 편입이 외부 모델로 돌 때 화면 위에 알린다. 사내 모델로 바꾸면(doc_agent.llm: internal) 사라진다
                    "external_ai_notice": settings()["doc_agent"]["llm"] == "external",
                    "external_ai_text": "시험 판: 문서는 외부 AI(Anthropic)로 처리됩니다"}

    @app.post("/api/admin/doc-runs", status_code=202)
    async def doc_upload(file: UploadFile = File(...), account: int = Depends(auth.admin_guard)):
        raw = await file.read()
        if len(raw) > 60 * 1024 * 1024:
            raise HTTPException(413, {"code": "FILE_TOO_LARGE", "message": "파일이 너무 큽니다"})
        with _db() as c:
            try:
                r = runs.upload(c, account, file.filename or "document.pdf", raw)
            except runs.RunError as e:
                raise HTTPException(422, {"code": e.code, "message": str(e)})

        def work():
            try:
                orch.runner.d.start(r["run_id"])
            except Exception as e:  # noqa: BLE001  키 오류 등으로 멈추면 실행을 실패로 표시한다
                with _db() as c2:
                    c2.execute("UPDATE doc_runs SET status='failed', hold_reason=%s WHERE run_id=%s AND status NOT IN ('held','rejected')", (f"{type(e).__name__}: {str(e)[:150]}", r["run_id"]))
        threading.Thread(target=work, daemon=True).start()
        return {"run_id": r["run_id"], "duplicate_of": r["duplicate_of"], "message": "이미 올린 파일입니다. 번역은 다시 쓰고 새 실행으로 처리합니다" if r["duplicate_of"] else "올렸습니다"}

    @app.get("/api/admin/doc-runs/{run_id}")
    def doc_run(run_id: int, _: int = Depends(auth.admin_guard)):
        with _db() as c:
            row = next((x for x in runs.list_runs(c) if x["run_id"] == run_id), None)
            if not row:
                raise HTTPException(404, "문서 편입 실행을 찾을 수 없습니다")
            calls = [{"step": r[0], "tool": r[1], "ok": r[2], "error": r[3]} for r in c.execute(
                "SELECT step, tool, ok, error FROM doc_tool_calls WHERE run_id=%s AND tool NOT LIKE 'llm:%%' ORDER BY call_id", (run_id,)).fetchall()]
            st = c.execute("SELECT status FROM staffing_requests WHERE run_id=%s ORDER BY request_id DESC LIMIT 1", (run_id,)).fetchone()
            return _jsonable({**row, "docs": runs.docs_of(c, run_id), "tool_calls": calls, "staffing_status": st[0] if st else None})

    @app.put("/api/admin/docs/{doc_id}")
    def doc_edit(doc_id: str, body: DocEditIn, account: int = Depends(auth.admin_guard)):
        with _db() as c:
            try:
                return runs.edit_doc(c, account, doc_id, tier=body.tier, visibility=body.visibility, forbid=body.forbid)
            except runs.RunError as e:
                raise HTTPException(422 if e.code == "TIER_DOWNGRADE_BLOCKED" else 409, {"code": e.code, "message": str(e)})

    @app.post("/api/admin/doc-runs/{run_id}/confirm")
    def doc_confirm(run_id: int, account: int = Depends(auth.admin_guard)):
        return _result(_resume(orch, run_id, {"kind": "confirm", "admin": account}))

    @app.post("/api/admin/doc-runs/{run_id}/approve")
    def doc_approve(run_id: int, body: ApproveIn, account: int = Depends(auth.admin_guard)):
        return _result(_resume(orch, run_id, {"admin": account, "approve": body.approve}))

    # ------------------------------------------------------------------ ADM-021 인력 요청 검토
    @app.get("/api/admin/staffing")
    def staffing_list(_: int = Depends(auth.admin_guard)):
        with _db() as c:
            rows = c.execute("""SELECT s.run_id, r.file_name, s.status, s.created_at FROM staffing_requests s JOIN doc_runs r USING(run_id) ORDER BY s.request_id DESC LIMIT 50""").fetchall()
        return _jsonable({"items": [{"run_id": r[0], "file_name": r[1], "status": r[2], "created_at": r[3]} for r in rows]})

    @app.get("/api/admin/staffing/{run_id}")
    def staffing_get(run_id: int, _: int = Depends(auth.admin_guard)):
        with _db() as c:
            try:
                return _jsonable(runs.staffing_view(c, run_id))
            except runs.RunError as e:
                raise HTTPException(404, {"code": e.code, "message": str(e)})

    @app.post("/api/admin/staffing/{run_id}/confirm", status_code=201)
    def staffing_confirm(run_id: int, body: FinalIn, account: int = Depends(auth.admin_guard)):
        res = _result(_resume(orch, run_id, {"kind": "confirm", "admin": account, "final": body.final}))
        return {"postings": [p["posting_code"] for p in res.get("postings", [])], "count": len(res.get("postings", []))}

    @app.post("/api/admin/staffing/{run_id}/reject")
    def staffing_reject(run_id: int, body: ReasonIn, account: int = Depends(auth.admin_guard)):
        return _result(_resume(orch, run_id, {"kind": "reject", "admin": account, "reason": body.reason}))

    # ------------------------------------------------------------------ ADM-020 공고
    @app.get("/api/admin/job-postings")
    def posting_list(_: int = Depends(auth.admin_guard)):
        with _db() as c:
            rows = c.execute("""SELECT p.posting_code, p.public_title, p.status, p.body_edited, p.body_ai IS NOT NULL, p.screen_due_at, p.run_id, r.file_name, p.headcount, p.career_levels,
                                       p.apply_until, p.edit_until, p.screen_start_at, p.close_at, p.announce_at, now(), p.body_check->>'status'
                                FROM job_postings p LEFT JOIN doc_runs r USING(run_id) ORDER BY p.posting_code""").fetchall()
            late = delays.posting_delays(c)                                                   # OP-08: 날짜가 지났는데 처리가 남은 공고
        out = []
        for r in rows:
            now = r[15]
            if r[2] == "pending_publish":
                st = "게시 대기"
            elif r[10] and now <= r[10]:
                st = "접수 중"
            elif r[11] and now <= r[11]:
                st = "수정 기간"
            elif r[13] and now <= r[13]:
                st = "평가 중"
            else:
                st = "닫힘"
            out.append({"code": r[0], "title": r[1], "status": st, "raw_status": r[2], "edited": bool(r[3]), "ai": bool(r[4]), "screen_due_at": r[5], "run_id": r[6], "source": r[7],
                        "headcount": r[8], "levels": list(r[9]), "check": r[16], "delay": delays.view(late.get(r[0]))})
        return _jsonable({"items": out})

    @app.get("/api/admin/job-postings/{code}")
    def posting_get(code: str, _: int = Depends(auth.admin_guard)):
        with _db() as c:
            r = c.execute("""SELECT posting_code, public_title, status, body, body_ai, body_edited, body_check, apply_until, edit_until, screen_start_at, screen_due_at, exam_from, close_at, announce_at,
                                    level_mode, career_levels, headcount, corpus_version, run_id, coding_langs, coding_minutes FROM job_postings WHERE posting_code=%s""", (code,)).fetchone()
            if not r:
                raise HTTPException(404, "공고를 찾을 수 없습니다")
            lv = [{"level": l, "headcount": n} for l, n in c.execute("SELECT level, headcount FROM posting_levels WHERE posting_code=%s ORDER BY level", (code,)).fetchall()]
            nxt = TC.next_step(c, code) if TC.enabled() else None                          # 시험 모드에서만: "다음: 1차 평가 시작(12월 8일)"(UI-236)
            late = delays.view(delays.posting_delays(c).get(code))                          # OP-08
        keys =["code", "title", "status", "body", "body_ai", "edited", "check", "apply_until", "edit_until", "screen_start_at", "screen_due_at", "exam_from", "close_at", "announce_at",
                "level_mode", "levels", "headcount", "corpus_version", "run_id", "coding_langs", "coding_minutes"]
        d = dict(zip(keys, r))
        d["levels_detail"] = lv
        with _db() as c:
            d["skills"] = skill_svc.posting_skills(c, code)                                # 필수 언어·우대 기술(DOC-83). 게시 뒤에는 바꿀 수 없다(DOC-85)
        d["test_mode"] = TC.enabled()
        d["advance"] = nxt
        d["delay"] = late
        d["dates_note"] = "접수 마감만 입력하고, 나머지 여섯 날짜는 자동으로 계산됩니다(시험 판은 전형 마감·발표일을 고칠 수 없습니다)."
        return _jsonable(d)

    @app.put("/api/admin/job-postings/{code}/body")
    def posting_body(code: str, body: BodyIn, _: int = Depends(auth.admin_guard)):
        with _db() as c:
            try:
                return PO.edit(c, code, body.body, body.title)
            except PO.PublishBlocked as e:
                raise HTTPException(409, {"code": e.code, "message": str(e)})
            except LookupError:
                raise HTTPException(404, "공고를 찾을 수 없습니다")

    @app.post("/api/admin/job-postings/{code}/regenerate")
    def posting_regen(code: str, _: int = Depends(auth.admin_guard)):
        with _db() as c:
            try:
                return PO.draft(c, code, regenerate=True)
            except PO.PublishBlocked as e:
                raise HTTPException(409, {"code": e.code, "message": str(e)})

    @app.post("/api/admin/job-postings/{code}/publish")
    def posting_publish(code: str, account: int = Depends(auth.admin_guard)):
        """게시. 검사를 통과한 본문만 게시된다. 이때 코퍼스 판이 공고에 고정된다."""
        with _db() as c:
            row = c.execute("SELECT run_id FROM job_postings WHERE posting_code=%s", (code,)).fetchone()
        if not row:
            raise HTTPException(404, "공고를 찾을 수 없습니다")
        try:
            st = orch.runner.d.state(row[0]) if row[0] is not None else {"next": []}
            if st["next"] == ["wait_publish"]:
                return _result(orch.runner.d.resume(row[0], {"posting_code": code, "admin": account}))
            # 11-24: 그래프가 게시 대기가 아니면 거절한다. 게시(상태 변경)는 D 그래프의 코드 노드만 한다(R2). 그래프 밖 대체 경로 없음
            raise HTTPException(409, {"code": "PUBLISH_NOT_WAITING", "message": "게시 대기 중인 공고가 아닙니다(이미 게시했거나 확정 전입니다)"})
        except PO.PublishBlocked as e:
            raise HTTPException(409, {"code": e.code, "message": str(e)})

    @app.post("/api/admin/job-postings/{code}/advance")
    def posting_advance(code: str, account: int = Depends(auth.admin_guard)):
        """시험 모드 '다음 날짜로 넘기기'(OP-09·09a, UI-236). 시험 모드가 꺼져 있으면 없는 주소다(NF-67).
        날짜만 옮기고 기록한 뒤 평소의 날짜 작업(signals.daily)을 한 번 돌린다. 상태는 그 작업의 그래프 노드가 바꾼다(R2)."""
        if not TC.enabled():
            raise HTTPException(404, "Not Found")
        with _db() as c:
            try:
                return _jsonable(TC.advance(c, code, account, TC.daily_runner(orch)))
            except LookupError:
                raise HTTPException(404, "공고를 찾을 수 없습니다")
            except TC.AdvanceRefused as e:
                raise HTTPException(409, {"code": e.code, "message": str(e)})

    # ------------------------------------------------------------------ 기술 사전(APP-36c·UI-229): 미등록 토큰 등록·별칭 잇기. 씨앗 파일은 바뀌지 않고 DB 에만 들어간다
    @app.get("/api/admin/skills")
    def skills_catalog(_: int = Depends(auth.admin_guard)):
        with _db() as c:
            return skill_svc.catalog(c)

    @app.get("/api/admin/skills/lookup")
    def skills_lookup(q: str = "", _: int = Depends(auth.admin_guard)):
        """화면의 칩 추가: 사전의 표준 이름·별칭으로만 찾는다(UI-226). 없으면 skill 이 null 이고 칩이 생기지 않는다."""
        with _db() as c:
            return {"skill": skill_svc.lookup(c, q)}

    @app.get("/api/admin/skills/unregistered")
    def skills_unregistered(_: int = Depends(auth.admin_guard)):
        with _db() as c:
            return {"items": skill_svc.unregistered(c)}

    @app.post("/api/admin/skills/unregistered/register")
    def skills_register(body: SkillRegisterIn, account: int = Depends(auth.admin_guard)):
        with _db() as c:
            try:
                return skill_svc.register(c, body.token, body.category, body.name, account)
            except skill_svc.SkillError as e:
                raise HTTPException(409, {"code": e.code, "message": str(e)})
            except psycopg.errors.UniqueViolation:
                raise HTTPException(409, {"code": "SKILL_EXISTS", "message": "사전에 이미 있는 이름입니다"})

    @app.post("/api/admin/skills/unregistered/alias")
    def skills_alias(body: SkillAliasIn, account: int = Depends(auth.admin_guard)):
        with _db() as c:
            try:
                return skill_svc.link_alias(c, body.token, body.skill_id, account)
            except skill_svc.SkillError as e:
                raise HTTPException(409, {"code": e.code, "message": str(e)})
            except skill_svc.SkillNotInDictionary as e:
                raise HTTPException(422, {"code": e.code, "message": str(e)})

    # ------------------------------------------------------------------ 쪽 주소는 main 의 page 함수로 연결한다(아래 PAGES)
PAGES = [("/admin/docs", "admin_docs.html"), ("/admin/staffing", "admin_staffing_list.html"), ("/admin/staffing/{run_id}", "admin_staffing.html"),
         ("/admin/job-postings", "admin_postings.html"), ("/admin/job-postings/{code}", "admin_posting.html")]

"""화면용 API와 쪽 주소(CAN-007·008·009, ADM-001·025·030·033·034·035). main.create_app 이 부른다."""
from __future__ import annotations

import json
import pathlib

import cv2
import numpy as np
import psycopg
import psycopg.rows
from fastapi import Cookie, Depends, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.api import auth
from app.s0 import board as s0_board
from app.graph.s0_graph import ERRORS as S0_ERRORS, GRAPH_VERSION as S0_VERSION
from app.s3 import decide as s3_decide
from app.service import admin_view, screens
from app.settings import database_url, settings

WEB = pathlib.Path(__file__).resolve().parent.parent / "web"
MAX_FRAME = 4 * 1024 * 1024


class ScreenIn(BaseModel):
    application_id: int
    decision: str
    reason: str | None = None
    phase: str = "S0"
    graph_version: str = S0_VERSION


class DecideIn(BaseModel):
    application_id: int
    decision: str
    report_id: int
    reason: str | None = None
    phase: str = "S3"
    graph_version: str = s3_decide.GRAPH_VERSION


def _jsonable(o):
    """datetime·Decimal 이 든 값을 JSON 으로 내보낼 수 있게 바꾼다."""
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


def _db() -> psycopg.Connection:
    return psycopg.connect(database_url(), autocommit=True)


def register(app, orch) -> None:
    def page(name: str):
        return FileResponse(WEB / name)

    # ------------------------------------------------------------------ 지원자 공통
    def _me(cookie: str | None) -> int:
        """시험 로그인(application_id)과 지원자 계정 세션을 모두 받는다. 계정이면 가장 최근 지원 건 번호를 돌려준다(없으면 0)."""
        s_ = auth.read(cookie)
        if s_ and s_.get("role") == "account":
            with _db() as c:
                r = c.execute("SELECT application_id FROM applications WHERE account_id=%s ORDER BY application_id DESC LIMIT 1", (s_["id"],)).fetchone()
            return r[0] if r else 0
        if not s_ or s_.get("role") != "applicant":
            raise HTTPException(401, "로그인이 필요합니다")
        return s_["id"]

    @app.get("/api/me/applications")
    def me_apps(s2sess: str | None = Cookie(default=None, alias=auth.APPLICANT_COOKIE)):
        s_ = auth.read(s2sess)
        with _db() as c:
            if s_ and s_.get("role") == "account":
                return {"items": screens.my_applications_for_account(c, s_["id"])}
            return {"items": screens.my_applications(c, _me(s2sess))}

    @app.get("/api/me/results/{pid}/document")
    def me_document_result(pid: str, s2sess: str | None = Cookie(default=None, alias=auth.APPLICANT_COOKIE)):
        """CAN-006: 1차 서류 결과(점수·근거·사유 없음). 확정 전에는 '서류 심사 중' 상태와 안내일을 돌려준다."""
        s_ = auth.read(s2sess)
        if not s_ or s_.get("role") not in ("account", "applicant"):
            raise HTTPException(401, "로그인이 필요합니다")
        with _db() as c:
            r = screens.my_document_result(c, pid, s_["id"] if s_["role"] == "account" else None, s_["id"] if s_["role"] == "applicant" else None)
        if r is None:
            raise HTTPException(404, "지원 건이 없습니다")
        return r

    @app.get("/api/me/notifications")
    def me_notes(s2sess: str | None = Cookie(default=None, alias=auth.APPLICANT_COOKIE)):
        with _db() as c:
            return screens.my_notifications(c, _me(s2sess))

    @app.post("/api/me/notifications/read")
    def me_notes_read(s2sess: str | None = Cookie(default=None, alias=auth.APPLICANT_COOKIE)):
        with _db() as c:
            return {"read": screens.mark_notifications_read(c, _me(s2sess))}

    @app.get("/api/public/config")
    def public_config():
        return {"test_mode": bool(settings()["test_mode"])}

    @app.post("/api/logout")
    def logout(response: Response):
        response.delete_cookie(auth.APPLICANT_COOKIE)          # 지원자만 나간다. 관리자 세션은 그대로(UI-08)
        return {"ok": True}

    # ------------------------------------------------------------------ CAN-008 응시 안내 / CAN-009 사전 점검
    @app.get("/api/interview/{aid}/guide-info")
    def guide_info(aid: int = Depends(auth.applicant_guard)):
        with _db() as c:
            return screens.guide_info(c, aid)

    def _decode(raw: bytes):
        if len(raw) > MAX_FRAME:
            raise HTTPException(413, "사진이 너무 큽니다")
        img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise HTTPException(422, "이미지를 읽을 수 없습니다")
        return img

    @app.post("/api/interview/{aid}/frame-check")
    async def frame_check(file: UploadFile = File(...), aid: int = Depends(auth.applicant_guard)):
        """사전 점검의 '화면 안 한 명': 서버 안에서 얼굴 수만 센다. 사진은 저장하지 않는다(메모리에서 버린다)."""
        import asyncio
        from app.media import face
        img = _decode(await file.read())
        faces = await asyncio.get_running_loop().run_in_executor(None, face.detect_faces, img)
        return {"faces": len(faces)}

    @app.post("/api/interview/{aid}/identity")
    async def identity(file: UploadFile = File(...), aid: int = Depends(auth.applicant_guard)):
        """본인 확인(FR-01): 지원서의 증명사진과 웹캠 얼굴을 1:1 로 비교한다. 사진은 저장하지 않는다.
        시험 지원자·기준 사진 없음 → 건너뛰고 '기준 사진 없음'으로 기록한다(결정 11-15). 동의가 없으면 호출하지 않는다(FR-02).
        실패·불일치도 면접을 막지 않고 사람 확인 경로로 간다(FR-03). 결과는 평가에 쓰지 않는다(FR-08)."""
        import asyncio
        from app.media import face
        img = _decode(await file.read())
        with _db() as c:
            row = c.execute("""SELECT a.is_test, pii.photo_path FROM applications a LEFT JOIN candidate_pii pii USING(candidate_id)
                               WHERE a.application_id=%s""", (aid,)).fetchone()
            cons = dict(c.execute("SELECT kind, agreed FROM applicant_consents WHERE application_id=%s", (aid,)).fetchall())
        is_test, photo = row
        if is_test or not photo:
            res = {"status": "skipped_no_reference"}
        elif not cons.get("biometric"):
            res = {"status": "human_review", "reason": "no_biometric_consent"}
        else:
            ref = cv2.imread(photo)
            if ref is None:
                res = {"status": "human_review", "reason": "reference_unreadable"}
            else:
                v = await asyncio.get_running_loop().run_in_executor(None, face.verify_identity, ref, [img])
                res = {k: v.get(k) for k in ("status", "distance", "threshold", "model")}
        orch.rd.set(f"identity:{aid}", json.dumps(res), ex=6 * 3600)
        return res

    # ------------------------------------------------------------------ 관리자 공통
    @app.get("/api/admin/me")
    def admin_me(account: int = Depends(auth.admin_guard)):
        with _db() as c:
            row = c.execute("SELECT display_name FROM admin_accounts WHERE account_id=%s", (account,)).fetchone()
            unread = c.execute("SELECT count(*) FROM admin_notifications WHERE read_at IS NULL").fetchone()[0]
        return {"name": row[0] if row else "관리자", "test_mode": bool(settings()["test_mode"]), "unread": unread}

    @app.post("/api/admin/logout")
    def admin_logout(response: Response):
        response.delete_cookie(auth.ADMIN_COOKIE)
        return {"ok": True}

    @app.post("/api/admin/test-login")
    def admin_test_login(response: Response):
        """시험 모드에서만: 미리 넣어 둔 시험 계정으로 바로 로그인(화면 사진의 '개발용·시험 계정')."""
        if not settings()["test_mode"]:
            raise HTTPException(404)
        with _db() as c:
            row = c.execute("SELECT account_id, login_id, display_name FROM admin_accounts ORDER BY account_id LIMIT 1").fetchone()
        if not row:
            raise HTTPException(404, "관리자 계정이 없습니다. python tools/seed_demo.py 를 먼저 실행하세요")
        auth.set_session(response, "admin", row[0])
        return {"ok": True, "login_id": row[1], "name": row[2]}

    @app.get("/api/admin/applications")
    def admin_apps(posting: str | None = None, status: str | None = None, _: int = Depends(auth.admin_guard)):
        with _db() as c:
            return screens.admin_applicants(c, posting or None, status or None)

    @app.get("/api/admin/applications/{aid}")
    def admin_app(aid: int, _: int = Depends(auth.admin_guard)):
        with _db() as c:
            r = screens.admin_applicant(c, aid)
        if r is None:
            raise HTTPException(404)
        return r

    @app.get("/api/admin/applications/{aid}/pdf")
    def admin_app_pdf(aid: int, _: int = Depends(auth.admin_guard)):
        """ADM-030: 지원자가 올린 원본 PDF(관리자만). 보관 기한이 지나면 지워져 없다(APP-46)."""
        from fastapi.responses import FileResponse
        path = screens._pdf_path(aid)
        if not path.is_file():
            raise HTTPException(404, "원본 PDF가 없습니다")
        return FileResponse(path, media_type="application/pdf", filename=f"application-{aid}.pdf")

    @app.get("/api/admin/postings/{code}/interview-setting")
    def admin_setting(code: str, _: int = Depends(auth.admin_guard)):
        return screens.interview_setting(code)

    @app.get("/api/admin/results")
    def admin_results(_: int = Depends(auth.admin_guard)):
        with _db() as c:
            return {"items": screens.results_list(c)}

    @app.get("/api/admin/results/{aid}/header")
    def admin_header(aid: int, _: int = Depends(auth.admin_guard)):
        with _db() as c:
            h = screens.result_header(c, aid)
        if not h:
            raise HTTPException(404)
        return h

    @app.get("/api/admin/results/{aid}/coding")
    def admin_coding(aid: int, _: int = Depends(auth.admin_guard)):
        with _db() as c:
            r = c.execute("""SELECT cr.q3_scaled, cr.interview_band, cr.band_source, cr.weakness_summary, cr.fallback_flags FROM coding_result cr
                             JOIN coding_session cs USING(session_id) WHERE cs.application_id=%s ORDER BY cr.created_at DESC LIMIT 1""", (aid,)).fetchone()
            ho = c.execute("SELECT check_in_list, weak_value, is_synthetic FROM handoff WHERE application_id=%s", (aid,)).fetchone()
        return {"recorded": False, "note": "화상 면접이 읽는 값입니다(시작 난이도, 약점 요약, 1·2번 확인 목록). 코딩 결과 자체는 위의 문항별 결과에 있습니다.",
                "handoff_to_interview": {"band": r[1] if r else None, "band_source": r[2] if r else None, "weakness_summary": r[3] if r else None,
                                         "check_in_list": ho[0] if ho else None, "weak_value": ho[1] if ho else None, "synthetic": bool(ho[2]) if ho else None}}

    @app.get("/api/admin/results/{aid}/summary")
    def admin_summary(aid: int, _: int = Depends(auth.admin_guard)):
        with _db() as c:
            iv = admin_view.interview_result(c, aid)
            return screens.summary(c, aid, iv)

    # ------------------------------------------------------------------ ADM-040 1차 서류 결정(화면은 결정 표를 읽는다)
    @app.get("/api/admin/postings/{code}/document")
    def admin_document(code: str, _: int = Depends(auth.admin_guard)):
        with _db() as c:
            if not c.execute("SELECT 1 FROM job_postings WHERE posting_code=%s", (code,)).fetchone():
                raise HTTPException(404, "공고가 없습니다")
            return _jsonable(s0_board.board(c, code))

    @app.get("/api/admin/documents")
    def admin_document_postings(_: int = Depends(auth.admin_guard)):
        with _db() as c:
            return {"postings": [{"code": r[0], "title": r[1], "n": r[2]} for r in c.execute(
                """SELECT p.posting_code, p.title, count(a.*) FROM job_postings p LEFT JOIN applications a ON a.posting_code=p.posting_code AND a.purged_at IS NULL
                   GROUP BY 1,2 HAVING count(a.*)>0 ORDER BY 1""").fetchall()]}

    @app.post("/api/admin/postings/{code}/screen", status_code=201)
    def admin_screen(code: str, body: ScreenIn, account: int = Depends(auth.admin_guard)):
        """1차 결정을 쌓는다. 누르는 즉시 저장되고 몇 번이든 바꿀 수 있다(기한까지). 누가 했는지만 기록한다."""
        if body.decision not in ("pass", "fail", "hold"):
            raise HTTPException(422, "decision")
        try:
            res = orch.runner.s0.decide(body.application_id, {"phase": body.phase, "graph_version": body.graph_version, "decision": body.decision,
                                                              "decided_by": account, "reason": body.reason})
        except LookupError:
            raise HTTPException(409, {"code": "SCREEN_NOT_OPEN", "message": S0_ERRORS["SCREEN_NOT_OPEN"]})
        if "error" in res:
            raise HTTPException(422 if res["error"] in ("PHASE_OR_VERSION_MISMATCH", "decision") else 409, {"code": res["error"], "message": S0_ERRORS.get(res["error"], res["error"])})
        with _db() as c:
            return {"decision_id": res["decision_id"], "board": _jsonable(s0_board.board(c, code))}

    # ------------------------------------------------------------------ ADM-042 최종 합격 결정(화면은 뷰만 읽는다, S3-03)
    @app.get("/api/admin/final")
    def admin_final(posting: str | None = None, _: int = Depends(auth.admin_guard)):
        with _db() as c:
            plist = [{"code": r[0], "title": r[1], "evaluated": r[2], "target": r[3]} for r in c.execute(
                """SELECT p.posting_code, p.title, e.evaluated_count, e.target_count FROM job_postings p JOIN v_posting_eval_status e USING(posting_code)
                   WHERE e.target_count>0 OR e.evaluated_count>0 ORDER BY p.posting_code""").fetchall()]
            code = posting or (plist[0]["code"] if plist else None)
            if code is None:
                return {"postings": [], "board": None}
            return {"postings": plist, "board": _jsonable(s3_decide.board(c, code))}

    @app.post("/api/admin/final/decide", status_code=201)
    def admin_decide(body: DecideIn, account: int = Depends(auth.admin_guard)):
        """결정을 쌓는다. 누가 했는지(decided_by)만 기록한다(S3-79). 열리기 전·발표일 뒤·오래된 보고서는 거절한다."""
        with _db() as c:
            if body.decision not in s3_decide.DECISIONS:
                raise HTTPException(422, "decision")
            try:                                                      # 재개 값 하나로 S3 그래프를 이어 간다(LG-34): hr_decide → save_final_decision
                res = orch.runner.s3.decide(body.application_id, {"phase": body.phase, "graph_version": body.graph_version, "decision": body.decision,
                                                                   "decided_by": account, "reason": body.reason, "report_id": body.report_id})
            except LookupError:
                raise HTTPException(409, {"code": "POSTING_EVAL_INCOMPLETE", "message": s3_decide.ERRORS["POSTING_EVAL_INCOMPLETE"]})
            if "error" in res:
                code = res["error"]
                raise HTTPException(422 if code in ("PHASE_OR_VERSION_MISMATCH", "decision") else 409, {"code": code, "message": s3_decide.ERRORS.get(code, code)})
            did = res["decision_id"]
            posting = c.execute("SELECT posting_code FROM applications WHERE application_id=%s", (body.application_id,)).fetchone()[0]
            return {"decision_id": did, "board": _jsonable(s3_decide.board(c, posting))}

    @app.get("/api/admin/final/{aid}/rank-reason")
    def admin_rank_reason(aid: int, _: int = Depends(auth.admin_guard)):
        """순위 옆 "이유": 이 지원자가 이긴 비교의 두 문장(A가 B보다 위인 이유, UI-283)."""
        with _db() as c:
            rows = c.execute(
                """SELECT rc.comparison_id, rc.reason, CASE WHEN rc.winner='A' THEN rc.app_b ELSE rc.app_a END AS opponent
                   FROM rank_comparison rc WHERE rc.fail_reason IS NULL AND rc.winner IS NOT NULL
                     AND ((rc.winner='A' AND rc.app_a=%s) OR (rc.winner='B' AND rc.app_b=%s)) ORDER BY rc.comparison_id DESC LIMIT 3""", (aid, aid)).fetchall()
            pos = {r[0]: r[1] for r in c.execute("SELECT application_id, position FROM v_final_ranking WHERE posting_code=(SELECT posting_code FROM applications WHERE application_id=%s)", (aid,)).fetchall()}
        return {"reasons": [{"opponent_position": pos.get(r[2]), "reason": r[1]} for r in rows]}

    def _page_handler(name: str):
        def handler(request: Request):
            return page(name)
        return handler

    # ------------------------------------------------------------------ 쪽 주소
    for path, name in [("/me/applications", "me_applications.html"), ("/interview/{aid}/guide", "guide.html"), ("/interview/{aid}/precheck", "precheck.html"),
                       ("/admin/login", "admin_login.html"), ("/admin/applicants", "admin_applicants.html"), ("/admin/applicants/{aid}", "admin_applicant.html"),
                       ("/admin/results", "admin_results.html"), ("/admin/results/{aid}/coding", "admin_coding.html"),
                       ("/admin/results/{aid}/summary", "admin_summary.html"), ("/admin/postings/{code}/interview-setting", "admin_setting.html"),
                       ("/admin/final", "admin_final.html"), ("/admin/documents", "admin_documents.html"), ("/admin/pending/{name}", "admin_pending.html")]:
        app.add_api_route(path, _page_handler(name), methods=["GET"], include_in_schema=False)

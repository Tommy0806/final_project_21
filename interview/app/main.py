"""FastAPI 앱. 화면 API는 RDB·체크포인트에서 계산한 값만 읽는다(LG-17). 재개는 오케스트레이터 한 곳을 지난다(LG-34).
실행: uvicorn app.main:app --port 8000  (환경변수: DATABASE_URL, REDIS_URL, ANTHROPIC_API_KEY, ELEVENLABS_API_KEY ...)"""
from __future__ import annotations

import asyncio
import json
import pathlib
from contextlib import asynccontextmanager

import psycopg
import psycopg.rows
import redis.asyncio as aredis
from fastapi import Depends, FastAPI, File, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.api import coding_api
from app.api import auth
from app.graph.runner import NothingToResume, ResumeInvalid, S2Runner, VersionConflict
from app.api import accounts_api, d_api, screens_api
from app.ingest import pdf_parse, resume_to_db
from app.media.peer import MediaHub
from app.service import admin_view, warmup
from app.service.orchestrator import NotPending, Orchestrator, ReplayDenied
from app.settings import database_url, redis_url, settings

WEB = pathlib.Path(__file__).resolve().parent / "web"


class LoginIn(BaseModel):
    application_id: int


class AdminLoginIn(BaseModel):
    login_id: str
    password: str


class ConsentIn(BaseModel):
    external_ai: bool = False
    biometric: bool = False
    affect: bool = False


class DeviceIn(BaseModel):
    ok: bool
    error_code: str | None = None
    detail: dict = {}


class ConfirmIn(BaseModel):
    item: int
    text: str


class AnswerIn(BaseModel):
    item: int
    status: str = "ok"
    text: str = ""
    source: str = "voice"
    input_ms: int | None = None


class FontIn(BaseModel):
    scale: str


class OfferIn(BaseModel):
    sdp: str
    type: str


class ProctorIn(BaseModel):
    kind: str          # 화면에서 오는 것은 tab_hidden 뿐이다. 나머지는 서버 얼굴 워커가 기록한다
    item: int | None = None


def log_tracing_notice() -> None:
    """10단계 4번: 서버가 뜰 때 LangSmith 추적이 켜져 있으면 경고를 한 줄 남긴다."""
    import logging

    from app.llm import trace
    msg = trace.startup_notice()
    if msg:
        logging.getLogger("trace").warning(msg)
        logging.getLogger("uvicorn.error").warning(msg)


def create_app(orchestrator: Orchestrator | None = None, *, start_watcher: bool = True) -> FastAPI:
    holder: dict = {"orch": orchestrator}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        import logging
        logging.getLogger("uvicorn.error").warning(coding_api.WARNING)          # CT-S02: 시험 판 경고를 서버 시작 로그에 남긴다
        log_tracing_notice()
        owns = holder["orch"] is None
        if owns:
            holder["orch"] = Orchestrator(S2Runner())
        app.state.orch = holder["orch"]
        app.state.media = holder["orch"].media or MediaHub(holder["orch"])
        if start_watcher:
            warmup.start()
            holder["orch"].recover()          # 재시작 전에 끊긴 면접을 이어서 진행한다
        task = None
        if start_watcher:
            async def watch():
                while True:                                   # 화면 시계가 죽었을 때 서버가 대신 마감한다
                    await asyncio.sleep(1.0)
                    try:
                        await asyncio.get_running_loop().run_in_executor(None, app.state.orch.sweep_deadlines)
                    except Exception:  # noqa: BLE001
                        pass
            task = asyncio.create_task(watch())
        yield
        if task:
            task.cancel()
        await app.state.media.close()
        if owns:
            holder["orch"].close()
            holder["orch"].runner.close()

    app = FastAPI(title="정돌테크 AI 화상 면접(S2)", lifespan=lifespan)
    if orchestrator is not None:
        app.state.orch = orchestrator

    def orch() -> Orchestrator:
        return holder["orch"]

    # ---------------------------------------------------------------- 인증(시험 판)
    @app.post("/api/test/login")
    def test_login(body: LoginIn, response: Response):
        """"시험 지원자로 시작"(N83). 시험 모드에서만 열린다."""
        if not settings()["test_mode"]:
            raise HTTPException(404)
        with psycopg.connect(database_url(), autocommit=True) as c:
            ok = c.execute("SELECT 1 FROM applications WHERE application_id=%s AND is_test", (body.application_id,)).fetchone()
        if not ok:
            raise HTTPException(404, "시험 지원 건이 아닙니다")
        auth.set_session(response, "applicant", body.application_id)
        return {"ok": True}

    @app.post("/api/admin/login")
    def admin_login(body: AdminLoginIn, response: Response):
        aid = auth.check_admin(body.login_id, body.password)
        if aid is None:
            raise HTTPException(401, "아이디 또는 비밀번호가 맞지 않습니다")
        auth.set_session(response, "admin", aid)
        return {"ok": True}

    # ---------------------------------------------------------------- 지원자: CAN-011 / CAN-012 / CAN-013
    def _guard(fn):
        try:
            return fn()
        except NotPending as e:
            raise HTTPException(409, str(e))
        except VersionConflict as e:
            raise HTTPException(409, f"GRAPH_VERSION: {e}")
        except ResumeInvalid as e:
            raise HTTPException(422, str(e))
        except NothingToResume as e:
            raise HTTPException(409, str(e))

    @app.get("/api/interview/{aid}/state")
    def get_state(aid: int = Depends(auth.applicant_guard)):
        return orch().state(aid)

    @app.post("/api/interview/{aid}/consent")
    def post_consent(body: ConsentIn, aid: int = Depends(auth.applicant_guard)):
        if not body.external_ai:
            raise HTTPException(422, "외부 AI 처리 동의는 응시 조건입니다")     # N21
        orch().consent(aid, body.model_dump())
        return {"ok": True}

    @app.post("/api/interview/{aid}/prepare", status_code=202)
    def post_prepare(aid: int = Depends(auth.applicant_guard)):
        _guard(lambda: orch().prepare(aid))
        return {"accepted": True}

    @app.post("/api/interview/{aid}/device", status_code=202)
    def post_device(body: DeviceIn, aid: int = Depends(auth.applicant_guard)):
        _guard(lambda: orch().device(aid, body.ok, body.error_code, body.detail))
        return {"accepted": True}

    @app.post("/api/interview/{aid}/start", status_code=200)
    def post_start(aid: int = Depends(auth.applicant_guard)):
        _guard(lambda: orch().begin_live(aid))
        return orch().state(aid)

    @app.post("/api/interview/{aid}/answer", status_code=202)
    def post_answer(body: AnswerIn, aid: int = Depends(auth.applicant_guard)):
        if body.status not in ("ok", "timeout", "silent", "no_stt"):
            raise HTTPException(422, "status")
        if len(body.text) > settings()["answer"]["max_chars"]:
            raise HTTPException(422, "글이 너무 깁니다")
        _guard(lambda: orch().answer(aid, body.item, body.status, body.text, body.source, body.input_ms))
        return {"accepted": True}

    @app.post("/api/interview/{aid}/answer-confirm", status_code=202)
    def post_confirm(body: ConfirmIn, aid: int = Depends(auth.applicant_guard)):
        """인식 글 확인(E-07): 확인·수정한 글을 제출한다. 글자 수 상한을 넘으면 거절한다."""
        if len(body.text) > settings()["answer"]["max_chars"]:
            raise HTTPException(422, "글이 너무 깁니다")
        _guard(lambda: orch().confirm(aid, body.item, body.text))
        return {"accepted": True}

    @app.post("/api/interview/{aid}/webrtc/offer")
    async def post_offer(body: OfferIn, aid: int = Depends(auth.applicant_guard)):
        """WebRTC 시그널링: 마이크·카메라·DataChannel 을 서버로 받는다. 같은 지원 건의 재접속은 새 연결로 바꾼다."""
        return await app.state.media.handle_offer(aid, body.sdp, body.type)

    @app.post("/api/interview/{aid}/font")
    def post_font(body: FontIn, aid: int = Depends(auth.applicant_guard)):
        try:
            orch().set_font(aid, body.scale)
        except ValueError:
            raise HTTPException(422, "글자 크기는 normal/large/xlarge 입니다")
        return {"ok": True}

    @app.get("/api/interview/{aid}/tts/{item}")
    def get_tts(item: int, aid: int = Depends(auth.applicant_guard)):
        data = _guard(lambda: orch().tts_audio(aid, item, replay=False))
        return Response(content=data, media_type="audio/mpeg")

    @app.post("/api/interview/{aid}/replay/{item}")
    def post_replay(item: int, aid: int = Depends(auth.applicant_guard)):
        try:
            data = orch().tts_audio(aid, item, replay=True)
        except ReplayDenied as e:
            raise HTTPException(403, str(e))
        except NotPending as e:
            raise HTTPException(409, str(e))
        return Response(content=data, media_type="audio/mpeg")

    @app.post("/api/interview/{aid}/proctor", status_code=202)
    def post_proctor(body: ProctorIn, aid: int = Depends(auth.applicant_guard)):
        """감독 로그(IV-03): 기록만 한다. 경고·자동 종료·점수 반영 없음(UI-178, R6)."""
        if body.kind != "tab_hidden":
            raise HTTPException(422, "화면에서는 tab_hidden 만 보낸다")
        snap = orch().runner.snapshot(aid)
        with psycopg.connect(database_url(), autocommit=True) as c:
            c.execute("INSERT INTO proctor_events(application_id,phase,session_id,item,kind) VALUES(%s,'interview',%s,%s,'tab_hidden')",
                      (aid, snap.get("session_id"), body.item))
        return {"recorded": True}

    @app.get("/api/test/interview/{aid}/sample/{item}")
    def get_sample(item: int, aid: int = Depends(auth.applicant_guard)):
        """시험 모드 전용: 지금 질문의 모범 답안. 점수·저장과 무관하다."""
        try:
            return orch().sample(aid, item)
        except NotPending as e:
            raise HTTPException(404, str(e))

    @app.get("/api/interview/{aid}/guide")
    def get_guide(aid: int = Depends(auth.applicant_guard)):
        with psycopg.connect(database_url(), autocommit=True) as c:
            row = c.execute("""SELECT p.announce_at FROM applications a JOIN job_postings p USING(posting_code)
                               WHERE a.application_id=%s""", (aid,)).fetchone()
        return {"announce_at": row[0].isoformat() if row and row[0] else None,
                "message": "결과는 발표일 다음 날 알림과 메일로 안내합니다"}

    @app.get("/api/interview/{aid}/events")
    async def get_events(aid: int = Depends(auth.applicant_guard)):
        """SSE: 상태 변화와 STT 중간 자막(Redis pub/sub, TTL 짧음)."""
        async def gen():
            r = aredis.Redis.from_url(redis_url(), decode_responses=True)
            ps = r.pubsub()
            await ps.subscribe(f"evt:{aid}")
            try:
                first = await asyncio.get_running_loop().run_in_executor(None, orch().state, aid)
                yield f"data: {json.dumps({'type': 'state', 'state': first}, ensure_ascii=False)}\n\n"
                while True:
                    msg = await ps.get_message(ignore_subscribe_messages=True, timeout=15.0)
                    yield f"data: {msg['data']}\n\n" if msg else ": keepalive\n\n"
            finally:
                await ps.unsubscribe(f"evt:{aid}")
                await r.aclose()
        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    # ---------------------------------------------------------------- 관리자: ADM-033
    @app.get("/api/admin/interviews/{aid}")
    def admin_interview(aid: int, _: int = Depends(auth.admin_guard)):
        with psycopg.connect(database_url(), autocommit=True) as c:
            return admin_view.interview_result(c, aid)

    @app.get("/api/admin/interviews/{aid}/turns/{item}")
    def admin_turn(aid: int, item: int, detail: bool = False, _: int = Depends(auth.admin_guard)):
        with psycopg.connect(database_url(), autocommit=True) as c:
            r = admin_view.turn_detail(c, aid, item, include_detail=detail)
        if r is None:
            raise HTTPException(404)
        return r

    @app.get("/api/admin/notifications")
    def admin_notifications(_: int = Depends(auth.admin_guard)):
        with psycopg.connect(database_url(), autocommit=True, row_factory=psycopg.rows.dict_row) as c:
            return c.execute("SELECT notice_id,kind,application_id,body,created_at,read_at FROM admin_notifications "
                             "ORDER BY notice_id DESC LIMIT 50").fetchall()

    @app.post("/api/test/resume-pdf")
    async def test_resume_pdf(response: Response, file: UploadFile = File(...)):
        """이력서 PDF 를 올리면 읽어서 자동으로 DB 로 보낸다(필수요청사항). 시험 모드: 지원자 생성 + 화상 대기 상태로 시드 + 로그인."""
        if not settings()["test_mode"]:
            raise HTTPException(404)
        raw = await file.read()
        if len(raw) > 30 * 1024 * 1024:
            raise HTTPException(413, "파일이 너무 큽니다")
        loop = asyncio.get_running_loop()
        try:
            parsed = await loop.run_in_executor(None, pdf_parse.parse_pdf, raw, file.filename)
        except pdf_parse.PdfError as e:
            raise HTTPException(422, str(e))

        def store() -> int:
            with psycopg.connect(database_url(), autocommit=True) as c:
                aid = resume_to_db.ingest(c, parsed, is_test=True, seed_status="coding")
                resume_to_db.seed_s2_inputs(c, aid, parsed)
                return aid
        try:
            aid = await loop.run_in_executor(None, store)
        except resume_to_db.IngestError as e:
            raise HTTPException(422, str(e))
        auth.set_session(response, "applicant", aid)
        return {"application_id": aid, "posting_code": parsed["posting_code"], "warnings": parsed["warnings"],
                "counts": {k: len(parsed[k]) for k in ("educations", "awards", "careers", "certs", "trainings", "skills", "projects")}}

    @app.get("/api/test/applications")
    def test_applications():
        """시험 지원자 목록(시험 모드에서만). 지원 건 번호와 공고 코드·상태뿐이다."""
        if not settings()["test_mode"]:
            raise HTTPException(404)
        with psycopg.connect(database_url(), autocommit=True, row_factory=psycopg.rows.dict_row) as c:
            return c.execute("SELECT application_id, posting_code, status FROM applications WHERE is_test ORDER BY application_id").fetchall()

    # 11-23: 서버가 스스로 Orchestrator 를 만들 때는 lifespan 에서 만들어지므로 여기서는 아직 None 이다.
    # 등록 시점의 값을 넘기면 관리자 API(날짜 넘기기·D 이어가기 등)가 None 을 쥐고 500 이 난다. 호출 때마다 holder 를 읽는 대리 객체를 넘긴다.
    class _LazyOrch:
        def __getattr__(self, name):
            o = holder["orch"]
            if o is None:
                raise RuntimeError("Orchestrator 가 아직 준비되지 않았습니다")
            return getattr(o, name)

    lazy = holder["orch"] if holder["orch"] is not None else _LazyOrch()
    screens_api.register(app, lazy)
    accounts_api.register(app, lazy)
    d_api.register(app, lazy)
    coding_api.register(app, lazy)

    # ---------------------------------------------------------------- 화면(정적)
    app.mount("/static", StaticFiles(directory=WEB / "static"), name="static")

    def page(name: str):
        return FileResponse(WEB / name)

    @app.get("/me/results/{pid}")
    def p_doc_result(pid: str):
        return page("me_results.html")

    @app.get("/interview/{aid}/coding")
    def p_coding(aid: int):
        return page("coding.html")

    @app.get("/interview/{aid}/ready")
    def p_ready(aid: int):
        return page("ready.html")

    @app.get("/interview/{aid}/live")
    def p_live(aid: int):
        return page("live.html")

    @app.get("/interview/{aid}/done")
    def p_done(aid: int):
        return page("done.html")

    @app.get("/admin/results/{aid}/interview")
    def p_admin(aid: int):
        return page("admin_interview.html")

    for path, name in d_api.PAGES:
        app.add_api_route(path, (lambda n: (lambda: page(n)))(name), methods=["GET"], include_in_schema=False)
    for path, name in [("/login", "login.html"), ("/signup", "signup.html"), ("/signup/social", "signup_social.html"), ("/me", "me.html"),
                       ("/jobs", "home.html"), ("/me/applications/{aid}/edit", "apply.html"), ("/jobs/{code}/apply", "apply.html"), ("/dev", "index.html")]:
        app.add_api_route(path, (lambda n: (lambda: page(n)))(name), methods=["GET"], include_in_schema=False)

    @app.get("/")
    def p_index():
        return page("home.html")

    @app.get("/healthz")
    def health():
        return {"ok": True}

    return app


def factory() -> FastAPI:
    """uvicorn app.main:factory --factory --port 8000"""
    return create_app()

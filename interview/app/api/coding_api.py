"""코딩 테스트 API(7-1단계, CAN-010·ADM-034). 지원자 응답에는 지문·예제·상태·전체/그룹별 통과 수뿐이다(CT-S03·34, T-CT-12).
시험 판 경고(CT-S02): 격리 컨테이너 없이 서버에서 지원자 코드를 실행한다. 믿을 수 있는 사람만 응시한다."""
from __future__ import annotations

import threading

import psycopg
from fastapi import Depends, HTTPException
from pydantic import BaseModel

from app.api import auth
from app.s1 import admin_view, session as S
from app.settings import database_url

WARNING = admin_view.WARNING


class CodeIn(BaseModel):
    language: str
    code: str
    note: str | None = None


def _db() -> psycopg.Connection:
    return psycopg.connect(database_url(), autocommit=True)


def _err(e: S.CodingError) -> HTTPException:
    status = {"NOT_FOUND": 404, "NOT_ELIGIBLE": 409, "OUTSIDE_WINDOW": 403, "ALREADY_STARTED": 409, "LOCKED": 409, "NOT_STARTED": 409, "NO_SLOT": 409}.get(e.code, 422)
    return HTTPException(status, {"code": e.code, "message": e.msg})


def _bg(fn, *a) -> None:
    threading.Thread(target=fn, args=a, daemon=True).start()


def register(app, orch) -> None:
    def s1():
        return orch.runner.s1

    def after_lock(aid: int) -> None:
        """시간이 끝나 잠긴 세션은 timeout 신호로 그래프를 마저 돌린다(종료 처리·화상 대기로)."""
        try:
            s1().signal(aid, "timeout")
        except Exception:  # noqa: BLE001  다음 날짜 신호가 다시 시도한다
            pass

    @app.get("/api/coding/{aid}/state")
    def coding_state(aid: int = Depends(auth.applicant_guard)):
        with _db() as c:
            was = c.execute("SELECT status FROM coding_session WHERE application_id=%s AND deadline_at IS NOT NULL ORDER BY session_id DESC LIMIT 1", (aid,)).fetchone()
            try:
                out = S.state(c, aid)
            except S.CodingError as e:
                raise _err(e)
            if was and was[0] == "active" and out.get("locked"):
                _bg(after_lock, aid)
        return out

    @app.post("/api/coding/{aid}/start")
    def coding_start(aid: int = Depends(auth.applicant_guard)):
        with _db() as c:
            try:
                r = S.start(c, aid)
            except S.CodingError as e:
                raise _err(e)
        s1().start(aid, r["session_id"])
        return {"ok": True}

    @app.put("/api/coding/{aid}/slots/{slot}/code")
    def coding_save(slot: int, body: CodeIn, aid: int = Depends(auth.applicant_guard)):
        with _db() as c:
            try:
                S.save_code(c, aid, slot, body.language, body.code)
            except S.CodingError as e:
                raise _err(e)
        return {"ok": True}

    @app.get("/api/test/coding/{aid}/slots/{slot}/demo-fill")
    def coding_demo_fill(slot: int, language: str = "python", aid: int = Depends(auth.applicant_guard)):
        """시험 모드 전용 '모범 답안 채우기'(11-24). 시험 모드가 꺼져 있거나 시험 지원 건이 아니면 없는 주소(404)."""
        with _db() as c:
            try:
                return S.demo_fill_code(c, aid, slot, language)
            except S.CodingError as e:
                if e.code == "NOT_FOUND":
                    raise HTTPException(404, "Not Found")
                raise _err(e)

    @app.get("/api/test/coding/{aid}/slots/{slot}/demo-note")
    def coding_demo_note(slot: int, language: str = "python", aid: int = Depends(auth.applicant_guard)):
        """시험 모드 전용 '모범 답안 채우기'의 코드 설명(11-24). 시험 모드가 아니거나 시험 지원 건이 아니면 없는 주소(404)."""
        with _db() as c:
            try:
                return S.demo_fill_note(c, aid, slot, language)
            except S.CodingError as e:
                if e.code == "NOT_FOUND":
                    raise HTTPException(404, "Not Found")
                raise _err(e)

    @app.post("/api/coding/{aid}/slots/{slot}/run-sample")
    def coding_run(slot: int, body: CodeIn, aid: int = Depends(auth.applicant_guard)):
        with _db() as c:
            try:
                return S.run_sample(c, aid, slot, body.language, body.code)
            except S.CodingError as e:
                raise _err(e)

    @app.post("/api/coding/{aid}/slots/{slot}/submit", status_code=202)
    def coding_submit(slot: int, body: CodeIn, aid: int = Depends(auth.applicant_guard)):
        with _db() as c:
            try:
                return S.submit(c, aid, slot, body.language, body.code, body.note)
            except S.CodingError as e:
                raise _err(e)

    @app.get("/api/coding/{aid}/submissions/{sid}")
    def coding_submission(sid: int, aid: int = Depends(auth.applicant_guard)):
        with _db() as c:
            try:
                return S.submission_view(c, aid, sid)
            except S.CodingError as e:
                raise _err(e)

    @app.post("/api/coding/{aid}/slots/{slot}/finish")
    def coding_finish(slot: int, aid: int = Depends(auth.applicant_guard)):
        with _db() as c:
            try:
                r = S.finish_slot(c, aid, slot)
            except S.CodingError as e:
                raise _err(e)
        if slot == 2:
            _bg(lambda: s1().signal(aid, "ct2_done"))                    # 3번 준비(채점 완료를 기다린 뒤 배정). 응답은 바로 돌려준다
        elif slot == 3:
            _bg(lambda: s1().signal(aid, "ct3_done"))
        return {"ok": True, "slot": slot}

    @app.get("/api/coding/{aid}/result")
    def coding_result(aid: int = Depends(auth.applicant_guard)):
        """UI-159: 통과 수만. 등급·환산 점수·정답·케이스·리뷰·화상 난이도는 돌려주지 않는다."""
        with _db() as c:
            try:
                return S.result_view(c, aid)
            except S.CodingError as e:
                raise _err(e)

    @app.get("/api/admin/results/{aid}/coding-detail")
    def admin_coding_detail(aid: int, _: int = Depends(auth.admin_guard)):
        """ADM-034: 3번 환산 점수가 맨 앞. 케이스 판정·정답·리뷰·출제 이유는 관리자만 본다(데이터는 app/s1/admin_view.py)."""
        with _db() as c:
            return admin_view.detail(c, aid)

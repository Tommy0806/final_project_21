"""WebRTC 미디어 허브(aiortc). 브라우저 ↔ 서버로 마이크 오디오·카메라 영상·DataChannel 이 들어온다.
- 오디오: 답변 구간만 메모리에서 VAD → faster-whisper. 인식 직후 버퍼를 버린다. 디스크에 쓰지 않는다(IV-86).
- 영상: 표본(기본 1초 간격)만 얼굴 워커로 분석한다. 저장하지 않는다(IV-72).
- DataChannel `ctrl`: 화면 → 서버 answer_start / answer_end / tab_hidden / heartbeat, 서버 → 화면 caption.
- 화면이 시계를 돌린다(IV-85). 신호가 끊겨도 서버 타이머가 무응답(6초)·시간 초과(180초)를 마감한다.
- 재접속하면 같은 지원 건의 새 연결로 바뀌고 같은 문항에서 이어진다(IV-88)."""
from __future__ import annotations

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

import av
import cv2
import numpy as np
from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription

from app.media import face, stt
from app.media.vad import SR, Segmenter
from app.settings import settings


class PeerSession:
    def __init__(self, hub: "MediaHub", aid: int, pc: RTCPeerConnection):
        self.hub, self.aid, self.pc = hub, aid, pc
        self.phase = "idle"                 # idle | thinking | answering | finalizing
        self.item: int | None = None
        self.nontech = False
        self.answer_seconds = settings()["s2"]["answer_seconds"]
        self.silent_seconds: float | None = None
        self.seg = Segmenter()
        self.parts: list[str] = []
        self.started: float | None = None
        self._chain: asyncio.Future | None = None
        self._resampler = av.AudioResampler(format="s16", layout="mono", rate=SR)
        self._last_sample = 0.0
        self.proctor: face.Proctor | None = None
        self.identity_frames: list[np.ndarray] = []
        self.identity_pending = False
        self.channel = None
        self.tasks: list[asyncio.Task] = []
        self.closed = False

    # ---------------------------------------------------------------- 문항 상태
    def set_question(self, item: int, nontech: bool, answer_seconds: float, silent_seconds: float | None) -> None:
        self.phase, self.item, self.nontech = "thinking", item, nontech
        self.answer_seconds, self.silent_seconds = answer_seconds, silent_seconds
        self.parts, self.started = [], None
        self.seg.reset()
        if self.proctor:
            self.proctor.item = item

    def start_answer(self) -> None:
        if self.phase != "thinking":
            return
        self.phase, self.started = "answering", time.time()
        self.seg.reset()
        self.parts = []
        self.hub.orch.rd.set(f"astart:{self.aid}:{self.item}", f"{self.started:.3f}", nx=True, ex=6 * 3600)

    # ---------------------------------------------------------------- 오디오
    async def audio_loop(self, track) -> None:
        loop = asyncio.get_running_loop()
        try:
            while not self.closed:
                frame = await track.recv()
                if self.phase != "answering":
                    continue                                   # 답변 구간이 아니면 버린다
                for r in self._resampler.resample(frame):
                    pcm = r.to_ndarray().reshape(-1)
                    for seg in self.seg.feed(pcm, now=time.time()):
                        self._schedule_stt(loop, seg)
        except Exception:  # noqa: BLE001  연결 종료(MediaStreamError 등)
            return

    def _schedule_stt(self, loop, seg: np.ndarray) -> None:
        prev = self._chain
        holder = [seg]                                          # 참조를 담아 두었다가 인식 직후 비운다

        async def run():
            if prev is not None:
                await prev                                      # 문장 순서를 지킨다
            text = await loop.run_in_executor(self.hub.stt_pool, stt.transcribe, holder[0])
            holder.clear()                                      # 인식 직후 음성을 버린다(IV-86)
            if text:
                self.parts.append(text)
                self.hub.caption(self.aid, self.item, " ".join(self.parts))
        self._chain = asyncio.ensure_future(run())

    async def finalize(self, forced: str | None = None) -> None:
        if self.phase != "answering":
            return
        self.phase = "finalizing"
        loop = asyncio.get_running_loop()
        tail = self.seg.flush()
        if tail is not None:
            self._schedule_stt(loop, tail)
        if self._chain is not None:
            await self._chain
        text = " ".join(self.parts).strip()
        speech_ms = self.seg.speech_ms
        input_ms = int((time.time() - (self.started or time.time())) * 1000)
        if forced:
            status = forced
        elif not text:
            status = "silent" if (self.nontech and speech_ms == 0) else "no_stt"
        else:
            status = "ok"
        item = self.item
        self.seg.reset()                                        # 음성 버퍼 폐기
        self._chain = None
        self.parts, self.phase = [], "idle"
        if status == "ok" and text and settings()["answer"]["confirm_enabled"]:
            await loop.run_in_executor(None, self.hub.begin_confirm, self.aid, item, text, input_ms)      # E-07: 인식 글 확인
        else:
            await loop.run_in_executor(None, self.hub.submit_answer, self.aid, item, status, text, input_ms)
        await loop.run_in_executor(self.hub.face_pool, self.hub.flush_affect, self.aid, item)

    async def ticker(self) -> None:
        """화면 신호가 없어도 서버가 6초 침묵(비기술)·180초 시간 초과를 마감한다."""
        while not self.closed:
            await asyncio.sleep(0.2)
            if self.phase != "answering" or self.started is None:
                continue
            el = time.time() - self.started
            if self.nontech and self.silent_seconds and self.seg.speech_ms == 0 and el >= self.silent_seconds:
                await self.finalize("silent")
            elif el >= self.answer_seconds:
                await self.finalize("timeout")

    # ---------------------------------------------------------------- 영상
    async def video_loop(self, track) -> None:
        loop = asyncio.get_running_loop()
        c = settings()["face"]
        try:
            while not self.closed:
                frame = await track.recv()
                now = time.time()
                if now - self._last_sample < c["sample_seconds"]:
                    continue
                self._last_sample = now
                img = frame.to_ndarray(format="bgr24")           # 메모리에서만 쓴다. 저장하지 않는다(IV-72)
                if self.identity_pending:
                    self.identity_frames.append(img)
                    if len(self.identity_frames) >= self.hub.identity_n:
                        frames, self.identity_frames, self.identity_pending = self.identity_frames, [], False
                        await loop.run_in_executor(self.hub.face_pool, self.hub.identity_result, self, frames)
                    continue
                if self.proctor is not None:
                    await loop.run_in_executor(self.hub.face_pool, self.proctor.analyze, img)
        except Exception:  # noqa: BLE001
            return

    # ---------------------------------------------------------------- DataChannel
    async def on_message(self, raw: str) -> None:
        try:
            m = json.loads(raw)
        except ValueError:
            return
        t = m.get("type")
        if t == "answer_start":
            self.start_answer()
        elif t == "answer_end":
            await self.finalize()
        elif t == "tab_hidden":
            self.hub.record_event(self.aid, "tab_hidden", {}, self.item)
        elif t == "heartbeat":
            self.hub.heartbeat(self.aid)

    async def close(self) -> None:
        self.closed = True
        for t in self.tasks:
            t.cancel()
        self.seg.reset()
        self.parts = []
        try:
            await self.pc.close()
        except Exception:  # noqa: BLE001
            pass


class MediaHub:
    def __init__(self, orch, event_sink: Callable[[int, str, dict, int | None], None] | None = None):
        self.orch = orch
        self.sessions: dict[int, PeerSession] = {}
        self.stt_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stt")
        self.face_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="face")
        self.identity_n = 3
        self._event_sink = event_sink
        self.loop: asyncio.AbstractEventLoop | None = None
        orch.media = self

    # ---------------------------------------------------------------- 시그널링
    async def handle_offer(self, aid: int, sdp: str, typ: str) -> dict:
        self.loop = asyncio.get_running_loop()
        old = self.sessions.pop(aid, None)
        if old:
            await old.close()                                    # 재접속: 새 연결로 바꾼다(IV-88)
        ice = [RTCIceServer(urls=u) for u in settings()["web"].get("ice_servers", [])]
        pc = RTCPeerConnection(RTCConfiguration(iceServers=ice))
        sess = PeerSession(self, aid, pc)
        self.sessions[aid] = sess
        await asyncio.get_running_loop().run_in_executor(None, self._prepare_proctor, sess)

        @pc.on("track")
        def on_track(track):
            fn = sess.audio_loop if track.kind == "audio" else sess.video_loop
            sess.tasks.append(asyncio.ensure_future(fn(track)))

        @pc.on("datachannel")
        def on_dc(ch):
            sess.channel = ch

            @ch.on("message")
            def on_msg(msg):
                asyncio.ensure_future(sess.on_message(msg))

        @pc.on("connectionstatechange")
        async def on_state():
            if pc.connectionState in ("failed", "closed"):
                if self.sessions.get(aid) is sess:
                    self.sessions.pop(aid, None)
                await sess.close()

        sess.tasks.append(asyncio.ensure_future(sess.ticker()))
        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type=typ))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        # 이미 진행 중인 문항이 있으면 그 문항으로 이어 받는다
        st = await asyncio.get_running_loop().run_in_executor(None, self.orch.state, aid)
        if st.get("stage") == "live":
            sess.set_question(st["item"], st["nontech"], st["answer_seconds"], st["silent_seconds"])
        return {"sdp": pc.localDescription.sdp, "type": pc.localDescription.type}

    def _prepare_proctor(self, sess: PeerSession) -> None:
        """감독 워커 준비: 기준 사진·동의는 DB 에서 읽는다(시험 지원자는 기준 사진 없음 → 본인 확인을 건너뛴다, 결정 11-15)."""
        ref, biometric, affect = None, False, False
        try:
            with self.orch._db() as c:
                row = c.execute("""SELECT a.is_test, pii.photo_path FROM applications a LEFT JOIN candidate_pii pii USING(candidate_id)
                                   WHERE a.application_id=%s""", (sess.aid,)).fetchone()
                cons = dict(c.execute("SELECT kind, agreed FROM applicant_consents WHERE application_id=%s", (sess.aid,)).fetchall())
            biometric, affect = bool(cons.get("biometric")), bool(cons.get("affect"))
            if row and not row[0] and row[1] and biometric:
                ref = cv2.imread(row[1])
        except Exception:  # noqa: BLE001
            pass
        sess.proctor = face.Proctor(on_event=lambda k, d: self.record_event(sess.aid, k, d, sess.item),
                                    reference_bgr=ref, biometric=biometric, affect=affect)
        sess.identity_pending = ref is not None

    # ---------------------------------------------------------------- 오케스트레이터가 부르는 것
    def on_question(self, aid: int, item: int, nontech: bool, answer_seconds: float, silent_seconds: float | None) -> None:
        s = self.sessions.get(aid)
        if s is not None and self.loop is not None:
            self.loop.call_soon_threadsafe(s.set_question, item, nontech, answer_seconds, silent_seconds)

    def on_answered(self, aid: int, item: int) -> None:
        """REST 로 답이 제출됐다(글로 답하기·타이머 폴백). 진행 중이던 음성 녹음은 버린다(IV-86)."""
        s = self.sessions.get(aid)
        if s is not None and self.loop is not None:
            def cancel():
                if s.item == item and s.phase in ("thinking", "answering", "finalizing"):
                    s.phase = "idle"
                    s.seg.reset()
                    s.parts, s._chain = [], None
            self.loop.call_soon_threadsafe(cancel)
            self.face_pool.submit(self.flush_affect, aid, item)

    def flush_affect(self, aid: int, item: int | None) -> None:
        """문항이 끝날 때: 그 문항의 얼굴 감정 평균을 저장한다(affect_batch). 동의가 없으면 표본 자체가 없고 저장도 하지 않는다(IV-70)."""
        s = self.sessions.get(aid)
        if s is None or s.proctor is None or item is None:
            return
        samples, frames = s.proctor.take_item(item)
        try:
            from app.s2 import affect
            sid = self.orch.runner.snapshot(aid).get("session_id")
            if sid:
                with self.orch._db() as c:
                    affect.record_item(c, sid, item, samples, frames)
        except Exception:  # noqa: BLE001  감정은 참고용이라 실패해도 면접에 영향을 주지 않는다
            pass

    def take_partial(self, aid: int) -> str:
        s = self.sessions.get(aid)
        return " ".join(s.parts).strip() if s is not None else ""

    # ---------------------------------------------------------------- 기록·전달
    def submit_answer(self, aid: int, item: int, status: str, text: str, input_ms: int) -> None:
        try:
            self.orch.answer(aid, item, status, text, "voice", input_ms)
        except Exception:  # noqa: BLE001  이미 답했거나 문항이 지나갔다
            pass

    def begin_confirm(self, aid: int, item: int, text: str, input_ms: int) -> None:
        try:
            self.orch.begin_confirm(aid, item, text, input_ms)
        except Exception:  # noqa: BLE001  확인 창을 못 열면 인식된 글 그대로 제출한다(면접이 멈추지 않는다)
            self.submit_answer(aid, item, "ok", text, input_ms)

    def caption(self, aid: int, item: int | None, text: str) -> None:
        """STT 중간 자막: Redis 에 짧은 TTL 로 두고 SSE 로 보낸다(LG-18)."""
        self.orch.rd.set(f"stt:partial:{aid}:{item}", text, ex=30)
        self.orch.publish(aid, {"type": "caption", "item": item, "text": text})

    def heartbeat(self, aid: int) -> None:
        try:
            with self.orch._db() as c:
                c.execute("""INSERT INTO exam_heartbeat(application_id,phase,last_seen_at) VALUES(%s,'interview',now())
                             ON CONFLICT(application_id) DO UPDATE SET last_seen_at=now(), phase='interview'""", (aid,))
        except Exception:  # noqa: BLE001
            pass

    def record_event(self, aid: int, kind: str, detail: dict, item: int | None) -> None:
        """응시 감독 로그(IV-03): 기록만 한다. 점수·judge·순위에 넣지 않고 경고·자동 종료도 없다(R6, UI-178)."""
        if self._event_sink is not None:
            self._event_sink(aid, kind, detail, item)
            return
        sid = self.orch.runner.snapshot(aid).get("session_id")
        with self.orch._db() as c:
            c.execute("INSERT INTO proctor_events(application_id,phase,session_id,item,kind,detail) VALUES(%s,'interview',%s,%s,%s,%s)",
                      (aid, sid, item, kind, json.dumps(detail, default=str)))

    def identity_result(self, sess: PeerSession, frames: list[np.ndarray]) -> None:
        """본인 확인(FR-01): 증명사진 ↔ 웹캠 얼굴. 실패·불일치도 면접을 막지 않고 기록만 한다(FR-03)."""
        ref = sess.proctor.reference_bgr if sess.proctor else None
        if ref is None:
            return
        res = face.verify_identity(ref, frames)
        sid = self.orch.runner.snapshot(sess.aid).get("session_id")
        if sid:
            with self.orch._db() as c:
                c.execute("UPDATE interview_session SET settings = settings || %s::jsonb WHERE session_id=%s",
                          (json.dumps({"identity": {k: v for k, v in res.items() if k != "votes"}}), sid))
        if res["status"] == "mismatch":
            self.record_event(sess.aid, "identity_mismatch", {k: res.get(k) for k in ("distance", "threshold", "model")}, sess.item)

    async def close(self) -> None:
        for s in list(self.sessions.values()):
            await s.close()
        self.sessions.clear()
        self.stt_pool.shutdown(wait=False, cancel_futures=True)
        self.face_pool.shutdown(wait=False, cancel_futures=True)

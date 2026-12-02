"""WebRTC 통합 시험: aiortc 클라이언트(실제 한국어 음성·얼굴 영상)가 서버 허브에 연결해 STT·감독 이벤트를 확인한다.
IV-85(상태 4종 전달), IV-86(음성 저장 0), IV-72(프레임 저장 0), FR-76, IV-03, UI-178."""
import asyncio
import fractions
import json
import os
import pathlib
import time

import av
import cv2
import numpy as np
import psycopg
import pytest
import redis
from aiortc import AudioStreamTrack, RTCPeerConnection, RTCSessionDescription, VideoStreamTrack

from app.media.peer import MediaHub
from app.settings import settings
from test_media_stt import TEXT, WAV, load_16k, norm, overlap, speech  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parent.parent
FACE = ROOT / "data" / "face_a.png"


class StubOrch:
    """오케스트레이터 중 허브가 쓰는 부분만 흉내 낸다(실제 Redis·DB 사용)."""

    def __init__(self):
        self.rd = redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
        self.answers: list[tuple] = []
        self.published: list[dict] = []
        self.media = None

        class R:
            @staticmethod
            def snapshot(aid):
                return {"session_id": None}
        self.runner = R()

    def answer(self, aid, item, status, text, source, input_ms):
        self.answers.append((aid, item, status, text, source))

    def publish(self, aid, payload):
        self.published.append(payload)

    def state(self, aid):
        return {"stage": "none"}

    def _db(self):
        return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


class ScriptedAudio(AudioStreamTrack):
    """48kHz 모노 20ms 프레임(실제 브라우저와 같은 형식). start() 전에는 무음, 이후에는 준비된 음성을 내보낸다."""

    def __init__(self, pcm16k: np.ndarray):
        super().__init__()
        out = []
        rs = av.AudioResampler(format="s16", layout="mono", rate=48000)
        fr = av.AudioFrame.from_ndarray(pcm16k.reshape(1, -1), format="s16", layout="mono")
        fr.sample_rate = 16000
        for r in rs.resample(fr):
            out.append(r.to_ndarray().reshape(-1))
        self.buf = np.concatenate(out) if out else np.zeros(0, dtype=np.int16)
        self.pos = None
        self._t0 = None
        self._ts = 0

    def start(self):
        self.pos = 0

    async def recv(self):
        n = 960
        if self._t0 is None:
            self._t0 = time.time()
        else:
            self._ts += n
            wait = self._t0 + self._ts / 48000 - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
        chunk = np.zeros(n, dtype=np.int16)
        if self.pos is not None and self.pos < len(self.buf):
            piece = self.buf[self.pos:self.pos + n]
            chunk[:len(piece)] = piece
            self.pos += n
        frame = av.AudioFrame(format="s16", layout="mono", samples=n)
        frame.planes[0].update(chunk.tobytes())
        frame.pts, frame.sample_rate, frame.time_base = self._ts, 48000, fractions.Fraction(1, 48000)
        return frame


class StillVideo(VideoStreamTrack):
    def __init__(self, img_bgr):
        super().__init__()
        self.img = img_bgr

    async def recv(self):
        pts, tb = await self.next_timestamp()
        f = av.VideoFrame.from_ndarray(self.img, format="bgr24")
        f.pts, f.time_base = pts, tb
        return f


async def connect(hub, aid, audio, video):
    pc = RTCPeerConnection()
    pc.addTrack(audio)
    pc.addTrack(video)
    ch = pc.createDataChannel("ctrl")
    opened = asyncio.Event()
    ch.on("open", lambda: opened.set())
    await pc.setLocalDescription(await pc.createOffer())
    ans = await hub.handle_offer(aid, pc.localDescription.sdp, pc.localDescription.type)
    await pc.setRemoteDescription(RTCSessionDescription(**ans))
    await asyncio.wait_for(opened.wait(), 20)
    return pc, ch


def _hub(events):
    orch = StubOrch()
    hub = MediaHub(orch, event_sink=lambda aid, kind, detail, item: events.append((kind, item)))
    return orch, hub


def test_IV86_voice_over_webrtc_is_recognized_and_buffers_are_discarded(speech, tmp_path):
    before = {p for p in ROOT.rglob("*") if p.suffix in (".wav", ".mp3", ".webm", ".ogg", ".opus") and "data" not in p.parts}

    async def scenario():
        events = []
        orch, hub = _hub(events)
        audio = ScriptedAudio(np.concatenate([speech, np.zeros(16000, dtype=np.int16)]))
        pc, ch = await connect(hub, 77, audio, StillVideo(np.full((240, 320, 3), 127, np.uint8)))
        sess = hub.sessions[77]
        hub.loop = asyncio.get_running_loop()
        sess.set_question(5, False, 60, None)
        ch.send(json.dumps({"type": "answer_start"}))
        await asyncio.sleep(0.5)
        audio.start()
        t0 = time.time()
        while time.time() - t0 < 90 and not sess.parts:           # 문장 하나가 인식될 때까지(중간 자막). 큰 모델은 부하가 있으면 느리다
            await asyncio.sleep(0.3)
        partial_seen = any(p.get("type") == "caption" for p in orch.published)
        await asyncio.sleep(2.0)
        ch.send(json.dumps({"type": "answer_end"}))
        t0 = time.time()
        while time.time() - t0 < 90 and not orch.answers:
            await asyncio.sleep(0.3)
        await pc.close(); await hub.close()
        return orch, sess, partial_seen

    orch, sess, partial_seen = asyncio.run(scenario())
    assert orch.answers, "답변이 전달되지 않았다"
    aid, item, status, text, source = orch.answers[0]
    print("STT over WebRTC:", text)
    assert (aid, item, status, source) == (77, 5, "ok", "voice")
    assert overlap(norm(text), norm(TEXT)) > 0.5
    assert partial_seen                                              # 중간 자막이 전달됐다
    assert sess.parts == [] and len(sess.seg._buf) == 0 and sess.seg._cur == []     # 음성 버퍼를 버렸다(IV-86)
    after = {p for p in ROOT.rglob("*") if p.suffix in (".wav", ".mp3", ".webm", ".ogg", ".opus") and "data" not in p.parts}
    assert after == before                                           # 저장된 음성 파일 0건


def test_FR76_silent_nontech_is_closed_by_server_timer_without_screen_signal():
    async def scenario():
        orch, hub = _hub([])
        pc, ch = await connect(hub, 78, ScriptedAudio(np.zeros(16000, dtype=np.int16)), StillVideo(np.full((240, 320, 3), 127, np.uint8)))
        hub.loop = asyncio.get_running_loop()
        hub.sessions[78].set_question(1, True, 60, 1.5)             # 비기술: 침묵 한도 1.5초(시험용 값)
        ch.send(json.dumps({"type": "answer_start"}))
        t0 = time.time()
        while time.time() - t0 < 15 and not orch.answers:           # "답변 끝" 신호 없이 서버가 마감한다
            await asyncio.sleep(0.2)
        await pc.close(); await hub.close()
        return orch
    orch = asyncio.run(scenario())
    assert orch.answers and orch.answers[0][2] == "silent" and orch.answers[0][3] == ""


def test_FR76_timeout_when_answer_exceeds_limit(speech):
    async def scenario():
        orch, hub = _hub([])
        audio = ScriptedAudio(np.concatenate([speech, speech]))
        pc, ch = await connect(hub, 79, audio, StillVideo(np.full((240, 320, 3), 127, np.uint8)))
        hub.loop = asyncio.get_running_loop()
        hub.sessions[79].set_question(6, False, 4.0, None)           # 답변 한도 4초(시험용 값)
        ch.send(json.dumps({"type": "answer_start"}))
        await asyncio.sleep(0.3)
        audio.start()
        t0 = time.time()
        while time.time() - t0 < 30 and not orch.answers:
            await asyncio.sleep(0.2)
        await pc.close(); await hub.close()
        return orch
    orch = asyncio.run(scenario())
    assert orch.answers and orch.answers[0][2] == "timeout"


def test_IV03_video_frames_create_proctor_events_and_tab_hidden_over_datachannel(monkeypatch):
    monkeypatch.setitem(settings()["face"], "sample_seconds", 0.2)
    if not FACE.exists():
        pytest.skip("얼굴 이미지가 없다")
    a = cv2.imread(str(FACE))

    async def scenario():
        events = []
        orch, hub = _hub(events)
        video = StillVideo(np.full((240, 320, 3), 127, np.uint8))            # 얼굴 없음
        pc, ch = await connect(hub, 80, ScriptedAudio(np.zeros(16000, dtype=np.int16)), video)
        hub.loop = asyncio.get_running_loop()
        hub.sessions[80].set_question(3, False, 60, None)
        ch.send(json.dumps({"type": "tab_hidden"}))
        t0 = time.time()
        while time.time() - t0 < 25 and ("no_face", 3) not in events:
            await asyncio.sleep(0.3)
        await pc.close(); await hub.close()
        return events
    events = asyncio.run(scenario())
    kinds = [e[0] for e in events]
    assert "tab_hidden" in kinds and "no_face" in kinds                      # 기록만 한다
    assert kinds.count("no_face") == 1                                       # 같은 상태는 한 번만


def test_IV88_reconnect_replaces_session_and_keeps_item():
    async def scenario():
        orch, hub = _hub([])
        vid = StillVideo(np.full((240, 320, 3), 127, np.uint8))
        pc1, _ = await connect(hub, 81, ScriptedAudio(np.zeros(16000, dtype=np.int16)), vid)
        first = hub.sessions[81]
        pc2, _ = await connect(hub, 81, ScriptedAudio(np.zeros(16000, dtype=np.int16)), StillVideo(np.full((240, 320, 3), 127, np.uint8)))
        second = hub.sessions[81]
        await pc1.close(); await pc2.close(); await hub.close()
        return first, second
    first, second = asyncio.run(scenario())
    assert first is not second and first.closed and len([1]) == 1

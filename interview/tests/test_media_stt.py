"""STT·VAD 시험(IV-86): 실제 한국어 음성(Windows 내장 음성 합성)을 서버 안 faster-whisper 로 인식한다.
Windows 가 아니거나 한국어 음성이 없으면 건너뛴다."""
import pathlib
import subprocess
import sys

import av
import numpy as np
import pytest

from app.media import stt
from app.media.vad import SR, Segmenter

ROOT = pathlib.Path(__file__).resolve().parent.parent
TEXT = "먼저 지표로 병목 구간을 좁히고, 대기열 길이와 처리 지연을 확인한 다음 소비자 수를 조정하겠습니다."
WAV = ROOT / "data" / "audio" / "ko1.wav"


def load_16k(path) -> np.ndarray:
    out = []
    with av.open(str(path)) as c:
        rs = av.AudioResampler(format="s16", layout="mono", rate=SR)
        for f in c.decode(audio=0):
            for r in rs.resample(f):
                out.append(r.to_ndarray().reshape(-1))
        for r in rs.resample(None):
            out.append(r.to_ndarray().reshape(-1))
    return np.concatenate(out)


@pytest.fixture(scope="module")
def speech():
    if not WAV.exists():
        if sys.platform != "win32":
            pytest.skip("한국어 음성 샘플을 만들 수 없다")
        WAV.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "tools" / "make_ko_wav.ps1"),
                        "-Text", TEXT, "-Out", str(WAV)], check=True)
    return load_16k(WAV)


def norm(s: str) -> str:
    return "".join(ch for ch in s if ch.isalnum())


def overlap(a: str, b: str) -> float:
    A, B = {a[i:i + 2] for i in range(len(a) - 1)}, {b[i:i + 2] for i in range(len(b) - 1)}
    return len(A & B) / max(len(B), 1)


def test_IV86_stt_recognizes_korean_speech_in_memory(speech):
    text = stt.transcribe(speech)
    print("STT:", text)
    assert overlap(norm(text), norm(TEXT)) > 0.6          # 같은 문장을 알아듣는다(2글자 조각 60% 이상)


def test_vad_segments_speech_and_reports_silence(speech):
    gap = np.zeros(SR * 2, dtype=np.int16)
    audio = np.concatenate([gap, speech, gap, speech[: SR * 2], gap])
    seg = Segmenter()
    segs = []
    for i in range(0, len(audio), 1600):                  # 100ms 씩 먹인다(실시간 흐름)
        segs += seg.feed(audio[i:i + 1600])
    tail = seg.flush()
    if tail is not None:
        segs.append(tail)
    assert len(segs) >= 2                                  # 무음으로 갈라진 두 발화
    assert seg.speech_ms > 2000
    quiet = Segmenter()
    quiet.feed(gap)
    assert quiet.speech_ms == 0 and quiet.flush() is None   # 6초 침묵 판정의 근거(말소리 0)


def test_stt_empty_or_tiny_audio_returns_empty():
    assert stt.transcribe(np.zeros(100, dtype=np.int16)) == ""

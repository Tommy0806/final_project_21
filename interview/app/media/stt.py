"""음성 인식(STT): 서버 안 faster-whisper. 외부로 음성을 보내지 않는다(IV-86, NF-06). 인식 직후 음성 버퍼는 버린다."""
from __future__ import annotations

import threading
from functools import lru_cache

import numpy as np

from app.settings import ROOT, settings


@lru_cache
def _model():
    from faster_whisper import WhisperModel

    c = settings()["stt"]
    return WhisperModel(c["model"], device=c["device"], compute_type=c["compute_type"])


_lock = threading.Lock()     # 모델은 한 번에 하나만 돌린다(CPU 서버)


@lru_cache
def _hotwords() -> str | None:
    """기술 용어 힌트. 파일이 없으면 힌트 없이 돈다."""
    f = settings()["stt"].get("hotwords_file")
    if not f:
        return None
    path = ROOT / f
    if not path.exists():
        return None
    words = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        if ln.strip() and not ln.lstrip().startswith("#"):
            words += [w.strip() for w in ln.replace(",", " , ").split(",") if w.strip()]
    return " ".join(words) or None


def transcribe(pcm16_16k: np.ndarray) -> str:
    """16kHz mono int16 → 글. 실패하면 빈 글(호출한 쪽이 no_stt 로 처리한다)."""
    if pcm16_16k is None or len(pcm16_16k) < 1600:
        return ""
    audio = pcm16_16k.astype(np.float32) / 32768.0
    try:
        with _lock:
            c = settings()["stt"]
            segs, _ = _model().transcribe(audio, language=c["language"], beam_size=c.get("beam_size", 1),
                                          condition_on_previous_text=False, vad_filter=False, hotwords=_hotwords())
            return " ".join(s.text.strip() for s in segs).strip()
    except Exception:  # noqa: BLE001
        return ""
    finally:
        del audio                # 음성은 인식 직후 지운다

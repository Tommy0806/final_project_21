"""음성 구간 검출(VAD): 에너지 기반 + 적응형 잡음 바닥. 답변 구간을 문장 단위로 잘라 STT 에 넘긴다.
메모리에서만 다룬다. 디스크에 쓰지 않는다(IV-86)."""
from __future__ import annotations

import numpy as np

SR = 16000
FRAME = SR // 50            # 20ms


class Segmenter:
    def __init__(self, *, silence_ms: int = 700, min_ms: int = 300, max_ms: int = 15000, min_rms: float = 220.0, ratio: float = 3.0):
        self.silence_frames = silence_ms // 20
        self.min_frames = min_ms // 20
        self.max_frames = max_ms // 20
        self.min_rms, self.ratio = min_rms, ratio
        self.reset()

    def reset(self) -> None:
        self._buf = np.zeros(0, dtype=np.int16)
        self._cur: list[np.ndarray] = []
        self._sil = 0
        self._noise = 120.0
        self.speech_ms = 0              # 이번 답변에서 말소리로 판정된 총 길이
        self.last_speech_ts: float | None = None
        self._in = False

    def _is_speech(self, fr: np.ndarray) -> bool:
        rms = float(np.sqrt(np.mean(fr.astype(np.float64) ** 2)))
        thr = max(self.min_rms, self._noise * self.ratio)
        if rms < thr:
            self._noise = 0.95 * self._noise + 0.05 * rms          # 조용할 때만 잡음 바닥을 갱신
            return False
        return True

    def feed(self, pcm: np.ndarray, now: float | None = None) -> list[np.ndarray]:
        """16kHz mono int16 을 먹이고, 끝난 발화 구간(들)을 돌려준다."""
        self._buf = np.concatenate([self._buf, pcm.astype(np.int16)])
        out: list[np.ndarray] = []
        while len(self._buf) >= FRAME:
            fr, self._buf = self._buf[:FRAME], self._buf[FRAME:]
            if self._is_speech(fr):
                self._in = True
                self._sil = 0
                self._cur.append(fr)
                self.speech_ms += 20
                self.last_speech_ts = now
            elif self._in:
                self._cur.append(fr)
                self._sil += 1
                if self._sil >= self.silence_frames:
                    seg = self._take()
                    if seg is not None:
                        out.append(seg)
            if self._in and len(self._cur) >= self.max_frames:
                seg = self._take()
                if seg is not None:
                    out.append(seg)
        return out

    def _take(self) -> np.ndarray | None:
        speech_frames = len(self._cur) - self._sil
        seg = np.concatenate(self._cur) if self._cur else None
        self._cur, self._sil, self._in = [], 0, False
        return seg if seg is not None and speech_frames >= self.min_frames else None

    def flush(self) -> np.ndarray | None:
        """답변이 끝났을 때 남은 구간을 내보낸다."""
        return self._take() if self._cur else None

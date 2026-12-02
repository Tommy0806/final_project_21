"""얼굴 워커(DeepFace): 본인 확인(FR-01), 응시 감독 로그 4종 중 얼굴 쪽 3종(IV-03), 감정 참고값(FR-04b 입력).
- 나이·성별·인종은 절대 부르지 않는다. 감정은 actions=['emotion'] 만 부른다(FR-04).
- 영상 프레임은 메모리에서만 쓰고 저장하지 않는다(IV-72).
- 결과는 점수·judge 에 넣지 않고 사람 검토 표시로만 쓴다(FR-08, R6). 자동 불합격·경고 창 없음(UI-178).
- 라이브니스(동작 지시)는 만들지 않는다(N60). 위장 판정(FR-05)은 설정으로 켠다."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from app.settings import settings

ACTIONS = ["emotion"]          # FR-04: 이 목록 밖의 actions 는 호출하지 않는다
_lock = threading.Lock()       # DeepFace(TensorFlow)는 한 번에 하나


def _deepface():
    from deepface import DeepFace
    return DeepFace


def detect_faces(frame_bgr: np.ndarray) -> list[dict]:
    """얼굴 상자 목록. 신뢰도·크기 기준을 넘은 것만 센다."""
    c = settings()["face"]
    with _lock:
        objs = _deepface().extract_faces(img_path=frame_bgr, detector_backend=c["detector"], enforce_detection=False, align=False,
                                         anti_spoofing=bool(c["antispoof"]))
    h, w = frame_bgr.shape[:2]
    out = []
    for o in objs:
        a = o["facial_area"]
        if o.get("confidence", 0) >= c["min_confidence"] and (a["w"] * a["h"]) / (w * h) >= c["min_area_ratio"]:
            out.append({"confidence": float(o["confidence"]), "area": a, "is_real": o.get("is_real")})
    return out


def verify_identity(reference_bgr: np.ndarray, frames_bgr: list[np.ndarray]) -> dict:
    """지원서 증명사진과 웹캠 얼굴을 1:1 로 비교한다(FR-01). 여러 프레임의 다수결.
    오인식·오거부율은 실측해서 보고한다(기준값 없음 — 임의로 채우지 않는다)."""
    c = settings()["face"]
    votes, dists, thr, n_face = [], [], None, 0
    for fr in frames_bgr:
        try:
            with _lock:
                r = _deepface().verify(img1_path=fr, img2_path=reference_bgr, model_name=c["model"], detector_backend=c["detector"],
                                       distance_metric="cosine", enforce_detection=True, align=True)
        except ValueError:            # 얼굴이 없다
            continue
        n_face += 1
        votes.append(bool(r["verified"]))
        dists.append(float(r["distance"]))
        thr = float(r["threshold"])
    if not votes:
        return {"status": "no_face", "frames": len(frames_bgr)}
    ok = sum(votes) * 2 > len(votes)
    return {"status": "verified" if ok else "mismatch", "votes": votes, "distance": round(float(np.median(dists)), 4),
            "threshold": thr, "model": c["model"], "frames": len(frames_bgr)}


def emotion(frame_bgr: np.ndarray) -> dict | None:
    """얼굴 감정 7값(참고용, 평가 미반영). 목소리 감정은 분석하지 않는다(IV-71)."""
    try:
        with _lock:
            r = _deepface().analyze(img_path=frame_bgr, actions=ACTIONS, detector_backend=settings()["face"]["detector"],
                                    enforce_detection=False, silent=True)
        return {k: float(v) for k, v in r[0]["emotion"].items()}
    except Exception:  # noqa: BLE001
        return None


@dataclass
class Proctor:
    """프레임 표본을 받아 감독 이벤트를 만든다. 상태가 바뀔 때 한 번만 기록한다(같은 상태가 이어지는 동안 반복 기록 없음)."""
    on_event: Callable[[str, dict], None]
    reference_bgr: np.ndarray | None = None
    biometric: bool = False
    affect: bool = False
    now: Callable[[], float] = time.time
    item: int | None = None
    _runs: dict = field(default_factory=lambda: {"no_face": 0, "multi_face": 0, "mismatch": 0})
    _active: dict = field(default_factory=lambda: {"no_face": False, "multi_face": False, "identity_mismatch": False})
    _last_verify: float = 0.0
    emotions: dict[int, list[dict]] = field(default_factory=dict)
    frames: dict[int, int] = field(default_factory=dict)       # 문항별로 분석한 프레임 수(저장하지 않고 세기만 한다)

    def analyze(self, frame_bgr: np.ndarray) -> dict:
        c = settings()["face"]
        faces = detect_faces(frame_bgr)
        n = len(faces)
        if self.item is not None:
            self.frames[self.item] = self.frames.get(self.item, 0) + 1
        self._edge("no_face", n == 0, c["event_samples"], {"faces": n})
        self._edge("multi_face", n >= 2, c["event_samples"], {"faces": n})
        res = {"faces": n}
        if n == 1 and self.biometric and self.reference_bgr is not None and self.now() - self._last_verify >= c["reverify_seconds"]:
            self._last_verify = self.now()                       # FR-06: 면접 중 주기적 재확인(간격은 제안값, 실측 뒤 확정)
            v = verify_identity(self.reference_bgr, [frame_bgr])
            res["identity"] = v["status"]
            self._edge("identity_mismatch", v["status"] == "mismatch", 1, {k: v.get(k) for k in ("distance", "threshold", "model")})
        if n == 1 and self.affect:                                # 동의 없으면 계산 0건(IV-70)
            e = emotion(frame_bgr)
            if e is not None and self.item is not None:
                self.emotions.setdefault(self.item, []).append(e)
        return res

    def take_item(self, item: int) -> tuple[list[dict], int]:
        """문항이 끝났을 때 그 문항의 감정 표본과 프레임 수를 꺼내 간다(메모리에서 비운다, IV-72)."""
        return self.emotions.pop(item, []), self.frames.pop(item, 0)

    def _edge(self, kind: str, cond: bool, need: int, detail: dict) -> None:
        key = "mismatch" if kind == "identity_mismatch" else kind
        self._runs[key] = self._runs[key] + 1 if cond else 0
        if cond and self._runs[key] >= need and not self._active[kind]:
            self._active[kind] = True
            self.on_event(kind, detail)
        elif not cond:
            self._active[kind] = False

"""얼굴 워커 시험: 본인 확인(FR-01), 감독 이벤트(FR-07, IV-03), 나이·성별·인종 호출 0건(FR-04), 동의 없이 감정 0건(IV-70)."""
import pathlib

import cv2
import numpy as np
import pytest

from app.media import face

ROOT = pathlib.Path(__file__).resolve().parent.parent
IMG = ROOT / "data" / "face_a.png"


@pytest.fixture(scope="module")
def a():
    if not IMG.exists():
        from skimage import data
        cv2.imwrite(str(IMG), cv2.cvtColor(data.astronaut(), cv2.COLOR_RGB2BGR))
    return cv2.imread(str(IMG))


def test_FR07_detects_zero_one_and_many_faces(a):
    blank = np.full_like(a, 127)
    assert len(face.detect_faces(blank)) == 0
    assert len(face.detect_faces(a)) == 1
    assert len(face.detect_faces(np.hstack([a, a]))) == 2


def test_FR01_same_person_verified_and_no_face_reported(a):
    ref = a
    ok = face.verify_identity(ref, [cv2.flip(a, 1), a])                 # 같은 사람(좌우 반전 포함)
    assert ok["status"] == "verified" and ok["distance"] < ok["threshold"] and ok["model"] == "ArcFace"
    none = face.verify_identity(ref, [np.full_like(a, 127)])
    assert none["status"] == "no_face"                                    # 실패해도 예외로 면접을 막지 않는다(FR-03)


def test_FR01_mismatch_path_when_distance_exceeds_threshold(a, monkeypatch):
    class FakeDF:
        @staticmethod
        def verify(**kw):
            return {"verified": False, "distance": 0.9, "threshold": 0.68}
    monkeypatch.setattr(face, "_deepface", lambda: FakeDF)
    r = face.verify_identity(a, [a, a, a])
    assert r["status"] == "mismatch" and r["votes"] == [False, False, False]


def test_IV03_proctor_events_recorded_once_per_state_and_not_repeated(a):
    events = []
    p = face.Proctor(on_event=lambda k, d: events.append(k))
    blank, two = np.full_like(a, 127), np.hstack([a, a])
    for _ in range(2):
        p.analyze(blank)
    assert events == []                                                   # 깜빡임(2회)은 기록하지 않는다
    for _ in range(4):
        p.analyze(blank)
    assert events == ["no_face"]                                          # 3회 이어지면 한 번만
    p.analyze(a)                                                          # 돌아옴 → 상태 해제
    for _ in range(3):
        p.analyze(two)
    assert events == ["no_face", "multi_face"]
    for _ in range(3):
        p.analyze(a)
    assert events == ["no_face", "multi_face"]                            # 정상 상태에서는 이벤트 없음. 자동 불합격·경고 없음


def test_FR04_only_emotion_action_and_no_emotion_without_consent(a, monkeypatch):
    calls = []

    class Spy:
        @staticmethod
        def analyze(**kw):
            calls.append(kw["actions"])
            return [{"emotion": {"happy": 90.0, "neutral": 10.0}}]

        @staticmethod
        def extract_faces(**kw):
            return [{"confidence": 0.95, "facial_area": {"x": 0, "y": 0, "w": 200, "h": 200}}]
    monkeypatch.setattr(face, "_deepface", lambda: Spy)
    no_consent = face.Proctor(on_event=lambda *a: None, affect=False)
    no_consent.item = 3
    no_consent.analyze(a)
    assert calls == [] and no_consent.emotions == {}                       # 동의 없으면 계산 0건(IV-70)
    consented = face.Proctor(on_event=lambda *a: None, affect=True)
    consented.item = 3
    consented.analyze(a)
    assert calls == [["emotion"]]                                          # 나이·성별·인종 호출 0건(FR-04)
    assert face.ACTIONS == ["emotion"] and consented.emotions[3][0]["happy"] == 90.0


def test_FR06_periodic_reverify_records_mismatch_only_with_consent_and_reference(a, monkeypatch):
    seen = []

    class Fake:
        @staticmethod
        def extract_faces(**kw):
            return [{"confidence": 0.95, "facial_area": {"x": 0, "y": 0, "w": 200, "h": 200}}]

        @staticmethod
        def verify(**kw):
            seen.append(1)
            return {"verified": False, "distance": 0.9, "threshold": 0.68}
    monkeypatch.setattr(face, "_deepface", lambda: Fake)
    events = []
    t = [0.0]
    p = face.Proctor(on_event=lambda k, d: events.append(k), reference_bgr=a, biometric=True, now=lambda: t[0])
    t[0] = 100.0
    p.analyze(a)
    assert events == ["identity_mismatch"]
    t[0] = 110.0
    p.analyze(a)
    assert len(seen) == 1                                                  # 재확인 간격(60초) 안에서는 다시 부르지 않는다
    no_ref = face.Proctor(on_event=lambda k, d: events.append("X"), biometric=True, now=lambda: 999.0)
    no_ref.analyze(a)
    assert "X" not in events                                               # 기준 사진이 없으면 건너뛴다(시험 지원자)

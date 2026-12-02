"""서버가 뜰 때 서버 안 모델을 미리 올려 둔다. 첫 질문·첫 답변이 모델 로딩 때문에 늦어지지 않게 한다. 실패해도 서버는 뜬다."""
import threading


def _safe(fn):
    try:
        fn()
    except Exception:  # noqa: BLE001
        pass


def start() -> threading.Thread:
    def run():
        import numpy as np
        from app.media import face, stt
        from app.s2 import local_models
        _safe(lambda: stt.transcribe(np.zeros(16000, dtype=np.int16) + 1))   # faster-whisper
        _safe(lambda: local_models.ce_score("질문", "답변"))                    # bge-reranker
        _safe(lambda: local_models.nli("전제", "가설"))                         # NLI
        _safe(lambda: face.detect_faces(np.full((240, 320, 3), 127, np.uint8)))   # DeepFace 검출기

    t = threading.Thread(target=run, name="warmup", daemon=True)
    t.start()
    return t

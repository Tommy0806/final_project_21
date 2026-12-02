"""면접관 음성(TTS) 호출은 이 한 곳에서만 한다(N63). 제공사·요금제는 설정값이다(tts.provider, tts.plan).
- 서버가 외부 음성 서비스를 부른다. 브라우저는 외부를 직접 부르지 않는다(IV-80).
- 보내는 것은 점검을 모두 통과한 최종 질문 글뿐이다. 상황 카드·답변·근거 문서는 보내지 않는다(R4 예외 2).
- 실패하거나 한도가 끝나면 TtsError. 호출한 쪽이 글만 보이고 면접을 계속한다(IV-81)."""
from __future__ import annotations

import os
from typing import Callable

from app.settings import settings


class TtsError(RuntimeError):
    pass


_backend_override: Callable[[str], bytes] | None = None


def set_backend(fn: Callable[[str], bytes] | None) -> None:
    """시험에서 가짜 음성 백엔드를 끼운다. 운영에서는 쓰지 않는다."""
    global _backend_override
    _backend_override = fn


def _elevenlabs(text: str) -> bytes:
    key = os.environ.get("ELEVENLABS_API_KEY")
    if not key:
        raise TtsError("ELEVENLABS_API_KEY 가 없다")
    from elevenlabs.client import ElevenLabs

    cfg = settings()["tts"]
    try:
        stream = ElevenLabs(api_key=key).text_to_speech.convert(
            voice_id=cfg["voice_id"], text=text, model_id=cfg["model_id"], output_format=cfg["output_format"])
        data = b"".join(stream)
    except Exception as e:  # noqa: BLE001  한도 초과·인증·네트워크 모두 같은 처리
        raise TtsError(f"{type(e).__name__}: {str(e)[:160]}") from e
    if not data:
        raise TtsError("빈 음성")
    return data


def speak(text: str) -> bytes:
    """질문 글 → 음성 바이트(mp3). 외부로 나가는 글은 text 하나뿐이다."""
    if not text or not text.strip():
        raise TtsError("빈 글")
    if _backend_override is not None:
        return _backend_override(text)
    provider = settings()["tts"]["provider"]
    if provider == "elevenlabs":
        return _elevenlabs(text)
    raise TtsError(f"알 수 없는 제공사: {provider}")

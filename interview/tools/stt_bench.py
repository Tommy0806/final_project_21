"""STT 설정 비교(합성 음성): 모델 × 힌트(hotwords) × beam 을 같은 음성으로 재서 글자 오류율(CER)과 기술 용어 적중률, 시간을 낸다.
음성은 저장하지 않는 시스템이라 실제 음성으로는 못 잰다. 합성 음성은 깨끗하므로 잡음·작은 음량 버전도 함께 잰다(상대 비교용).
사용: python tools/stt_bench.py"""
import pathlib
import sys
import time

import av
import numpy as np

sys.path.insert(0, ".")
from app.settings import ROOT  # noqa: E402

AUD = ROOT / "data" / "audio"
PASSAGES = {
    "p1": "먼저 대기열 길이와 처리 지연을 지표로 확인하겠습니다. 같은 메시지가 중복 처리된다면 멱등 키를 두고 레디스에 처리 이력을 저장해 한 번만 처리되게 하겠습니다. 재시도가 폭주하면 지수 백오프와 최대 재시도 횟수를 두고, 트랜잭션 경계는 디비 쓰기 직전까지로 좁히겠습니다.",
    "p2": "좌석 선점은 레디스 락을 잡고 TTL을 두어 결제가 끝나지 않으면 자동으로 풀리게 하겠습니다. 이후 데이터베이스 조건부 업데이트로 최종 확정하고, 캐시 무효화는 쓰기 직후에 하되 실패하면 짧은 TTL로 보완하겠습니다. p95 지연과 에러율로 개선 여부를 검증하겠습니다.",
    "p3": "영상의 태그가 비어 있으면 수집기에서 격리 큐로 보내고 추론 서버에는 넘기지 않겠습니다. 영상 UID와 해시를 비교해 중복을 걸러내고, API는 멱등하게 설계해서 재전송에도 결과가 한 번만 저장되게 하겠습니다.",
}
TERMS = ["대기열", "멱등", "레디스", "지수 백오프", "트랜잭션", "TTL", "캐시", "무효화", "격리 큐", "추론 서버", "해시", "p95", "UID", "API", "데이터베이스", "디비"]
HOT = "레디스 멱등 트랜잭션 지수 백오프 TTL 캐시 무효화 대기열 격리 큐 추론 서버 해시 UID API 데이터베이스 p95 DICOM"


def load16k(path) -> np.ndarray:
    out = []
    with av.open(str(path)) as c:
        rs = av.AudioResampler(format="s16", layout="mono", rate=16000)
        for f in c.decode(audio=0):
            out += [r.to_ndarray().reshape(-1) for r in rs.resample(f)]
        out += [r.to_ndarray().reshape(-1) for r in rs.resample(None)]
    return np.concatenate(out)


def degrade(a: np.ndarray, seed=0) -> np.ndarray:
    """노트북 마이크 흉내: 음량 0.45배 + 잡음(신호 대비 약 15dB)."""
    rng = np.random.default_rng(seed)
    x = a.astype(np.float64) * 0.45
    n = rng.normal(0, np.sqrt(np.mean(x ** 2)) / (10 ** (15 / 20)), len(x))
    return np.clip(x + n, -32768, 32767).astype(np.int16)


def norm(s: str) -> str:
    return "".join(ch for ch in s.lower() if ch.isalnum())


def cer(ref: str, hyp: str) -> float:
    r, h = norm(ref), norm(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = d[j]
            d[j] = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev = cur
    return d[len(h)] / max(len(r), 1)


def make_audio():
    from app.tts import provider
    AUD.mkdir(parents=True, exist_ok=True)
    for k, t in PASSAGES.items():
        f = AUD / f"bench_{k}.mp3"
        if not f.exists():
            f.write_bytes(provider.speak(t))


def run(model, device, compute, beam, hot, mode, clips):
    from faster_whisper import WhisperModel
    t0 = time.time()
    m = WhisperModel(model, device=device, compute_type=compute)
    load = time.time() - t0
    cers, hits, tot_t, tot_audio = [], 0, 0.0, 0.0
    nterm = 0
    for k, audio in clips.items():
        ref = PASSAGES[k.split("_")[0]]
        kw = dict(language="ko", beam_size=beam, condition_on_previous_text=False, vad_filter=False)
        if mode == "hotwords":
            kw["hotwords"] = HOT
        elif mode == "prompt":
            kw["initial_prompt"] = "백엔드 개발 면접 답변입니다. " + HOT
        t1 = time.time()
        segs, _ = m.transcribe(audio.astype(np.float32) / 32768.0, **kw)
        hyp = " ".join(s.text.strip() for s in segs)
        tot_t += time.time() - t1
        tot_audio += len(audio) / 16000
        cers.append(cer(ref, hyp))
        for term in TERMS:
            if norm(term) in norm(ref):
                nterm += 1
                hits += norm(term) in norm(hyp)
    return {"cer": float(np.mean(cers)), "terms": hits / max(nterm, 1), "rtf": tot_t / tot_audio, "load": load}


if __name__ == "__main__":
    make_audio()
    clean = {f"{k}_clean": load16k(AUD / f"bench_{k}.mp3") for k in PASSAGES}
    noisy = {f"{k}_noisy": degrade(v) for (k, _), v in zip(clean.items(), clean.values())}
    configs = [("small", "cpu", "int8", 1, "none"), ("small", "cpu", "int8", 5, "none"), ("small", "cpu", "int8", 5, "hotwords"), ("small", "cpu", "int8", 5, "prompt"),
               ("medium", "cpu", "int8", 5, "hotwords"), ("large-v3-turbo", "cpu", "int8", 5, "hotwords"), ("large-v3-turbo", "cpu", "int8", 5, "none")]
    only = sys.argv[1:]
    print(f"{'model':16s}{'beam':>5s} {'hint':9s}{'set':6s}{'CER':>7s}{'용어':>7s}{'RTF':>7s}")
    for cfg in configs:
        if only and cfg[0] not in only:
            continue
        for name, clips in (("clean", clean), ("noisy", noisy)):
            try:
                r = run(*cfg, name, clips) if False else run(cfg[0], cfg[1], cfg[2], cfg[3], cfg[4], cfg[4], clips)
                print(f"{cfg[0]:16s}{cfg[3]:>5d} {cfg[4]:9s}{name:6s}{100 * r['cer']:6.1f}%{100 * r['terms']:6.0f}%{r['rtf']:7.2f}", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"{cfg[0]:16s} 실패: {type(e).__name__}: {str(e)[:120]}", flush=True)

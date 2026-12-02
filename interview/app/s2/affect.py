"""감정 참고 수치(통합 TRD 5.8, FR-04b·IV-70~72): 얼굴 감정만. 평가에 쓰지 않는다(R6). 외부로 내보내지 않는다.
흐름: 실시간 표본(프레임은 저장하지 않음, IV-72) → 문항이 끝날 때 7감정 평균을 저장(affect_batch) → 면접이 끝나면 PAD → 지표 5개
(affect_compute, 코드) → 설명 글(affect_agent: 사내 모델, 도구 ≤2·LLM ≤3, 숫자는 도구 값만, 해석 낱말 금지). 실패해도 수치는 남는다.
PAD 좌표표 값과 지표 식은 TRD 에 아직 값이 없어 '제안값'으로 판 번호를 붙여 쌓았다(0002)."""
from __future__ import annotations

import json
import re
import statistics

import psycopg

from app.llm import router
from app.prompts import s2 as P
from app.settings import settings

EMOTIONS = ["angry", "disgust", "fear", "happy", "sad", "surprise", "neutral"]
TRAITS = ["confidence", "stability", "tension", "openness", "passion"]
TRAIT_NAME = {"confidence": "자신감", "stability": "안정감", "tension": "긴장", "openness": "개방성", "passion": "열정"}
BANNED = re.compile(r"(거짓|진실|속이|속임|숨기|숨김|의도|거짓말|정직|불안정한 사람|우울|질병|진단)")


def cfg() -> dict:
    return settings()["affect"]


# ------------------------------------------------------------------ 동의와 켬
def ensure_run(conn: psycopg.Connection, session_id: int, application_id: int) -> str:
    """세션마다 한 번: 감정 동의를 세션에 복사한다(읽는 곳 하나). 동의가 없거나 기능이 꺼져 있으면 계산 0건(IV-70)."""
    row = conn.execute("SELECT agreed FROM applicant_consents WHERE application_id=%s AND kind='affect'", (application_id,)).fetchone()
    consent, enabled = bool(row and row[0]), bool(cfg()["enabled"])
    status = "pending" if consent and enabled else ("no_consent" if not consent else "disabled")
    conn.execute(
        """INSERT INTO interview_affect_run(session_id,consent,enabled,status,face_model,face_backend,pad_map_version,trait_formula_version)
           VALUES(%s,%s,%s,%s,'deepface-emotion',%s,%s,%s) ON CONFLICT(session_id) DO NOTHING""",
        (session_id, consent, enabled, status, settings()["face"]["detector"], cfg()["pad_map_version"], cfg()["trait_formula_version"]))
    return status


def allowed(conn: psycopg.Connection, session_id: int) -> bool:
    r = conn.execute("SELECT consent AND enabled FROM interview_affect_run WHERE session_id=%s", (session_id,)).fetchone()
    return bool(r and r[0])


# ------------------------------------------------------------------ affect_batch: 문항 하나의 표본 평균을 저장
def record_item(conn: psycopg.Connection, session_id: int, item: int, samples: list[dict], frames: int) -> bool:
    """samples: 프레임마다 DeepFace 7감정(0~100). 프레임 자체는 저장하지 않고 평균만 쓴다(IV-72). 동의가 없으면 쓰지 않는다."""
    if not allowed(conn, session_id):
        return False
    found = len(samples)
    low = found < cfg()["min_samples"]
    mean = {e: (sum(s.get(e, 0.0) for s in samples) / found if found else 0.0) for e in EMOTIONS}
    top = sorted(mean, key=lambda e: -mean[e])[:2] if found else []
    conn.execute(
        """INSERT INTO interview_affect(session_id,item,face_frames,face_found,top_axes,low_sample) VALUES(%s,%s,%s,%s,%s,%s)
           ON CONFLICT(session_id,item) DO UPDATE SET face_frames=EXCLUDED.face_frames, face_found=EXCLUDED.face_found,
             top_axes=EXCLUDED.top_axes, low_sample=EXCLUDED.low_sample""", (session_id, item, frames, found, top, low))
    if found:
        for e, v in mean.items():
            conn.execute("""INSERT INTO interview_affect_value(session_id,item,modality,axis,value) VALUES(%s,%s,'face',%s,%s)
                            ON CONFLICT(session_id,item,modality,axis) DO UPDATE SET value=EXCLUDED.value""", (session_id, item, e, float(v)))
    return True


# ------------------------------------------------------------------ affect_compute: PAD → 지표 5개 (코드)
def _pad_map(conn, version: str) -> dict[str, tuple[float, float, float]]:
    return {e: (p, a, d) for e, p, a, d in conn.execute("SELECT emotion,p,a,d FROM pad_map WHERE version=%s", (version,)).fetchall()}


def trait_values(pad: tuple[float, float, float]) -> dict[str, float]:
    """지표 = 50 + 50 × 가중합(PAD), 0~100 으로 자른다. 가중치는 설정(R8, 제안식 판 trait-proposal-1)."""
    p, a, d = pad
    out = {}
    for t, w in cfg()["trait_weights"].items():
        v = 50 + 50 * (w["P"] * p + w["A"] * a + w["D"] * d)
        out[t] = round(max(0.0, min(100.0, v)), 1)
    return out


def compute(conn: psycopg.Connection, session_id: int) -> dict:
    pm = _pad_map(conn, cfg()["pad_map_version"])
    items = conn.execute("SELECT item, low_sample FROM interview_affect WHERE session_id=%s AND face_found>0 ORDER BY item", (session_id,)).fetchall()
    n = 0
    for item, low in items:
        vals = dict(conn.execute("SELECT axis,value FROM interview_affect_value WHERE session_id=%s AND item=%s AND modality='face'", (session_id, item)).fetchall())
        tot = sum(vals.values()) or 1.0
        pad = tuple(sum(vals.get(e, 0.0) / tot * pm[e][i] for e in EMOTIONS) for i in range(3))
        conn.execute("""INSERT INTO interview_affect_pad(session_id,item,p,a,d) VALUES(%s,%s,%s,%s,%s)
                        ON CONFLICT(session_id,item) DO UPDATE SET p=EXCLUDED.p,a=EXCLUDED.a,d=EXCLUDED.d""", (session_id, item, *pad))
        for t, v in trait_values(pad).items():
            conn.execute("""INSERT INTO interview_affect_trait(session_id,item,trait,value) VALUES(%s,%s,%s,%s)
                            ON CONFLICT(session_id,item,trait) DO UPDATE SET value=EXCLUDED.value""", (session_id, item, t, v))
        n += 1
    return {"items": n}


# ------------------------------------------------------------------ 보기용: 감정 뷰 3개로만 읽는다(R6)
def display(conn: psycopg.Connection, session_id: int | None) -> dict:
    if session_id is None:
        return {"status": "none"}
    run = conn.execute("SELECT consent, enabled, status, agent_status, fail_reason, pad_map_version, trait_formula_version FROM interview_affect_run WHERE session_id=%s",
                       (session_id,)).fetchone()
    if not run:
        return {"status": "none", "label": "분석 없음"}
    consent, enabled, status, agent_status, fail, padv, tfv = run
    base = {"status": status, "consent": consent, "pad_map_version": padv, "trait_formula_version": tfv, "agent_status": agent_status,
            "caption": "표정 기반 참고 수치, 평가 미반영"}
    if not consent:
        return {**base, "label": "동의 없음"}
    if not enabled:
        return {**base, "label": "기능 꺼짐"}
    rows = conn.execute("SELECT item, trait, value, low_sample FROM v_interview_affect_trait WHERE session_id=%s ORDER BY item", (session_id,)).fetchall()
    if not rows:
        return {**base, "label": "분석 없음" if status in ("done", "failed") else "계산 전"}
    per: dict[int, dict] = {}
    for item, trait, v, low in rows:
        per.setdefault(item, {"item": item, "low_sample": bool(low), "traits": {}})["traits"][trait] = round(float(v), 1)
    good = [x for x in per.values() if not x["low_sample"]] or list(per.values())
    mean = {t: round(statistics.fmean(x["traits"][t] for x in good), 1) for t in TRAITS if all(t in x["traits"] for x in good)}
    z = conn.execute("SELECT item, trait, z FROM v_interview_affect_trait_z WHERE session_id=%s AND abs(z) >= %s ORDER BY item", (session_id, cfg()["z_threshold"])).fetchall()
    unusual: dict[int, list[str]] = {}
    for item, trait, zz in z:
        if not per.get(item, {}).get("low_sample"):
            unusual.setdefault(item, []).append(f"{TRAIT_NAME[trait]} {'높음' if zz > 0 else '낮음'}")
    notes = [r[0] for r in conn.execute("SELECT body FROM affect_note WHERE session_id=%s ORDER BY note_id", (session_id,)).fetchall()]
    return {**base, "label": None, "traits": [{"key": t, "name": TRAIT_NAME[t], "value": mean.get(t)} for t in TRAITS], "per_item": list(per.values()),
            "unusual": [{"item": i, "why": w} for i, w in sorted(unusual.items())], "notes": notes,
            "counts": {"items": len(per), "low_sample": sum(1 for x in per.values() if x["low_sample"])}}


# ------------------------------------------------------------------ affect_agent: 지표를 설명만 한다
def _numbers_ok(text: str, allowed_nums: set[str]) -> bool:
    for m in re.findall(r"\d+(?:\.\d+)?", text):
        if "." in m or len(m) >= 2:               # 소수·두 자리 이상 숫자는 도구 값에 있어야 한다(한 자리는 개수·문항 번호로 본다)
            if m not in allowed_nums and str(int(float(m))) not in allowed_nums:
                return False
    return True


def explain(conn: psycopg.Connection, session_id: int) -> dict:
    """도구 ≤ 2(지표 읽기, 튀는 문항 읽기), LLM ≤ 3(숫자 검증·해석 낱말 검사에 걸리면 다시). 사내 모델만. 실패하면 수치만 남긴다."""
    limits = cfg()["agent"]
    d = display(conn, session_id)
    if "traits" not in d:
        return {"status": "skipped", "tool_calls": 0, "llm_calls": 0}
    tools = 2                                                                      # read_traits + read_unusual (둘 다 코드)
    allowed_nums = {f"{t['value']}" for t in d["traits"]} | {str(int(round(t["value"]))) for t in d["traits"]} | {str(u["item"]) for u in d["unusual"]}
    facts = {"지표(0~100, 문항 평균)": {t["name"]: t["value"] for t in d["traits"]},
             "평소와 달랐던 문항": [{"번호": u["item"], "내용": u["why"]} for u in d["unusual"]], "표본이 적은 문항 수": d["counts"]["low_sample"]}
    prompt = P.render(P.AFFECT, facts=P.data("facts", json.dumps(facts, ensure_ascii=False)))
    calls, note, model = 0, None, None
    for _ in range(limits["max_llm_calls"]):
        calls += 1
        try:
            out = router.call(conn, session_id, None, "affect_note", prompt, 2, max_tokens=500)     # min_tier 2 → 사내 모델만(R4)
        except router.AuthError:
            raise
        except Exception:  # noqa: BLE001
            continue
        text = str(out.get("note", "")).strip()
        if text and not BANNED.search(text) and _numbers_ok(text, allowed_nums):
            note, model = text, settings()["llm"]["internal"]["model"]
            break
        prompt += "\n[주의] 해석 낱말을 쓰지 말고, 아래 값에 있는 숫자만 쓰세요."
    if note:
        conn.execute("INSERT INTO affect_note(session_id,item,body,model,prompt_version) VALUES(%s,NULL,%s,%s,%s)", (session_id, note, model, P.VERSION))
    conn.execute("UPDATE interview_affect_run SET agent_status=%s, agent_model=%s, agent_tool_calls=%s, agent_llm_calls=%s WHERE session_id=%s",
                 ("done" if note else "failed", model, tools, calls, session_id))
    return {"status": "done" if note else "failed", "tool_calls": tools, "llm_calls": calls}


def run_batch(conn: psycopg.Connection, session_id: int) -> str:
    """면접이 끝난 뒤 일괄 작업. 실패해도 보고서는 진행한다(수치만 남는다)."""
    run = conn.execute("SELECT consent, enabled, status FROM interview_affect_run WHERE session_id=%s", (session_id,)).fetchone()
    if not run or not (run[0] and run[1]):
        return run[2] if run else "none"                                          # 동의가 없으면 계산 0건(IV-70)
    try:
        compute(conn, session_id)
        explain(conn, session_id)
        conn.execute("UPDATE interview_affect_run SET status='done' WHERE session_id=%s", (session_id,))
        return "done"
    except router.AuthError:
        raise
    except Exception as e:  # noqa: BLE001
        conn.execute("UPDATE interview_affect_run SET status='failed', fail_reason=%s WHERE session_id=%s", (f"{type(e).__name__}: {str(e)[:150]}", session_id))
        return "failed"

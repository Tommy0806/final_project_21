"""입력 검증(3.4절): 웹 양식과 PDF 추출값에 같은 규칙. 문자열은 NFC 정규화 뒤 판정한다. 오류는 모두 모아 한 번에 돌려준다(APP-31).
형식: {"field", "code", "level", "meta"}. 반려(reject)는 제출을 막고, 경고(warn)는 막지 않는다(V3). 기본 pydantic 오류 문구는 화면에 나가지 않는다(APP-33)."""
from __future__ import annotations

import datetime as dt
import re
import unicodedata

from app.settings import settings

PLACEHOLDERS = {"-", "없음", "n/a", "na", "null", "none", "무", "해당없음", "해당 없음"}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"01[016789]-?\d{3,4}-?\d{4}")
MESSAGES = {
    "FIELD_REQUIRED": "필수 항목입니다.", "FIELD_PLACEHOLDER": "'없음' 대신 내용을 입력해 주세요.", "LIST_EMPTY": "1개 이상 입력해 주세요.",
    "TEXT_TOO_LONG": "글이 너무 깁니다.", "TEXT_LOW_QUALITY": "반복된 내용이 있습니다. 확인해 주세요.", "ENUM_INVALID": "목록에서 선택해 주세요.",
    "FORMAT_INVALID": "형식이 올바르지 않습니다.", "POSTING_CLOSED": "접수가 마감된 공고입니다.", "PERIOD_REVERSED": "종료일이 시작일보다 빠릅니다.",
    "DATE_IN_FUTURE": "시작일은 미래일 수 없습니다.", "RESUME_EDIT_CLOSED": "수정 기간이 끝났습니다.",
}


def nfc(v):
    if isinstance(v, str):
        return unicodedata.normalize("NFC", v)
    if isinstance(v, list):
        return [nfc(x) for x in v]
    if isinstance(v, dict):
        return {k: nfc(x) for k, x in v.items()}
    return v


def blank(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip()) or (isinstance(v, (list, dict)) and not v)


def placeholder(v) -> bool:
    return isinstance(v, str) and v.strip().lower() in PLACEHOLDERS


def err(field: str, code: str, level: str = "reject", **meta) -> dict:
    return {"field": field, "code": code, "level": level, "meta": meta, "message": MESSAGES.get(code, "")}


def low_quality(text: str) -> bool:
    """V3: 같은 문자 10회 이상 연속, 같은 문장 반복, 한글·영문 외 문자 과다. 경고만 한다."""
    if not text:
        return False
    if re.search(r"(.)\1{9,}", text):
        return True
    sents = [s.strip() for s in re.split(r"[.!?。\n]", text) if len(s.strip()) >= 6]
    if len(sents) >= 3 and max(sents.count(s) for s in set(sents)) >= 3:
        return True
    letters = len(re.findall(r"[가-힣A-Za-z]", text))
    other = len(re.findall(r"[^\w\s.,!?()·\-:;/%'\"~+#&@\[\]]", text))
    return len(text) >= 20 and letters / max(1, len(text.replace(" ", ""))) < 0.3 and other > letters


def _d(s) -> dt.date | None:
    m = re.match(r"(\d{4})-(\d{2})(?:-(\d{2}))?", str(s or ""))
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3) or 1))
    except ValueError:
        return None


def validate(form: dict, *, today: dt.date, is_test: bool, photo: bool, consent: bool | None, posting_open: bool = True, check_consent: bool = True) -> list[dict]:
    f = nfc(form)
    out: list[dict] = []
    pii = f.get("pii") or {}
    if not posting_open:
        out.append(err("posting", "POSTING_CLOSED"))
    for key in ("name", "gender", "birth_date", "phone", "email"):                 # APP-01 필수 항목
        v = pii.get(key)
        if blank(v):
            out.append(err(f"pii.{key}", "FIELD_REQUIRED"))
        elif placeholder(v):
            out.append(err(f"pii.{key}", "FIELD_PLACEHOLDER"))
    if pii.get("gender") and not placeholder(pii["gender"]) and pii["gender"] not in ("남", "여"):
        out.append(err("pii.gender", "ENUM_INVALID", allowed=["남", "여"]))
    if pii.get("email") and not placeholder(pii["email"]) and not EMAIL.fullmatch(pii["email"]):
        out.append(err("pii.email", "FORMAT_INVALID"))
    if pii.get("phone") and not placeholder(pii["phone"]) and not PHONE.fullmatch(pii["phone"].replace(" ", "")):
        out.append(err("pii.phone", "FORMAT_INVALID"))
    if pii.get("birth_date") and not placeholder(pii["birth_date"]):
        b = _d(pii["birth_date"])
        if b is None or b >= today:
            out.append(err("pii.birth_date", "FORMAT_INVALID"))
    if not photo and not is_test:                                                  # 증명사진 필수. 시험 지원자는 건너뜀(APP-T02)
        out.append(err("photo", "FIELD_REQUIRED"))
    if check_consent and not consent:                                              # 외부 AI 처리 동의는 응시 조건(APP-02)
        out.append(err("consent_external", "FIELD_REQUIRED"))
    # V5 업무 규칙: 종료일 ≥ 시작일, 시작일은 미래 불가
    maxlen = settings()["application"]["max_text_chars"]
    for name, rows, s_key, e_key in (("educations", f.get("educations"), "start_ym", "end_ym"), ("careers", f.get("careers"), "start_ym", "end_ym"),
                                      ("projects", f.get("projects"), "start_date", "end_date")):
        for i, r in enumerate(rows or []):
            s, e = _d(r.get(s_key)), _d(r.get(e_key))
            if s and e and s > e:
                out.append(err(f"{name}.{i}.{e_key}", "PERIOD_REVERSED"))
            if s and s > today:
                out.append(err(f"{name}.{i}.{s_key}", "DATE_IN_FUTURE"))
    for i, p in enumerate(f.get("projects") or []):
        for k in ("motivation", "process_result", "reflection", "role"):
            t = p.get(k) or ""
            if len(t) > maxlen:
                out.append(err(f"projects.{i}.{k}", "TEXT_TOO_LONG", max=maxlen))
            elif low_quality(t):
                out.append(err(f"projects.{i}.{k}", "TEXT_LOW_QUALITY", "warn"))
    for k, t in (f.get("essays") or {}).items():
        if t and len(t) > maxlen:
            out.append(err(f"essays.{k}", "TEXT_TOO_LONG", max=maxlen))
        elif t and low_quality(t):
            out.append(err(f"essays.{k}", "TEXT_LOW_QUALITY", "warn"))
    for i, c in enumerate(f.get("careers") or []):
        t = c.get("duty_detail") or ""
        if len(t) > maxlen:
            out.append(err(f"careers.{i}.duty_detail", "TEXT_TOO_LONG", max=maxlen))
        elif low_quality(t):
            out.append(err(f"careers.{i}.duty_detail", "TEXT_LOW_QUALITY", "warn"))
    return out

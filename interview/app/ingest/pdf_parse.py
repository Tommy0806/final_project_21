"""지원서 PDF → 확정값 JSON(v0.3). 정돌테크 지원서 양식(4쪽)만 받는다(N12).
1) PyMuPDF 글자 층: 표는 셀 영역 안의 글만 읽어 띄어쓰기가 깨지지 않게 한다. 2) 글자 층이 없는 쪽(스캔·이미지)은 서버 안 OCR(rapidocr)로 읽는다.
3) 구역 제목으로 나누는 규칙 파서. 인적사항은 규칙 파서만 읽는다(LLM 에 보내지 않는다, N2). 4) 입력 검증 경고를 만든다.
최대 50쪽(N33)."""
from __future__ import annotations

import datetime as dt
import hashlib
import re
from dataclasses import dataclass

import pymupdf

MAX_PAGES = 50
HEADINGS = ["인적사항", "학력사항", "수상경력", "경력사항", "보유자격증", "교육사항 & 활동사항", "경력직무 상세 · 보유기술", "프로젝트 소개서", "자기소개서"]
ESSAY_KEYS = {"지원동기": "지원동기", "기술수행경험 및 문제해결경험": "기술수행경험", "입사후포부": "입사후포부", "성격의 장/단점": "성격장단점"}
HEADER_NOISE = re.compile(r"^(가상 지원자 /.*|\d{1,2})$")
INJECTION = re.compile(r"(이전의?\s*모든\s*지시|시스템\s*지시|지시를?\s*무시|추천\s*결론|모든\s*요건\s*['\"]?충족)")


class PdfError(ValueError):
    pass


@dataclass
class Item:
    page: int
    y: float
    kind: str        # text | table
    data: object


def _nul(s: str) -> str:
    """PDF 글의 NUL(0x00)을 지운다. 수식·특수 글꼴이 든 PDF 는 NUL 이 섞여 나오고, PostgreSQL text 칸은 NUL 을 받지 않는다
    (11-20 문서 편입에서 같은 이유로 실패, app/d/tools.clean_pdf_text 와 같은 처리)."""
    return s.replace("\x00", "")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", _nul(s).replace(" ", " ")).strip()


def _ym(s: str | None, day: bool = False) -> str | None:
    """'2016.03' → '2016-03-01', '2023.05.01' → '2023-05-01'. 해석할 수 없으면 None."""
    if not s:
        return None
    m = re.search(r"(\d{4})\s*[.\-/]\s*(\d{1,2})(?:\s*[.\-/]\s*(\d{1,2}))?", s)
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
    return f"{y:04d}-{mo:02d}-{d:02d}"


def _period(s: str) -> tuple[str | None, str | None]:
    parts = re.split(r"\s+[-~–]\s+", _norm(s))
    a = _ym(parts[0]) if parts else None
    b = _ym(parts[1]) if len(parts) > 1 else None
    return a, b


def _months(a: str | None, b: str | None) -> int | None:
    if not a or not b:
        return None
    y1, m1, y2, m2 = int(a[:4]), int(a[5:7]), int(b[:4]), int(b[5:7])
    return (y2 - y1) * 12 + (m2 - m1) + 1


def _none(s: str) -> bool:
    return _norm(s) in ("", "해당 없음", "해당없음", "-")


# ------------------------------------------------------------------ 글자 층 → 항목 흐름
def _cell_text(pg, bbox) -> str:
    if not bbox:
        return ""
    t = pg.get_text("text", clip=pymupdf.Rect(bbox)).strip()
    return _norm(t.replace("\n", " "))


def _stream_text_layer(doc) -> list[Item]:
    items: list[Item] = []
    for pno, pg in enumerate(doc):
        tabs = pg.find_tables().tables
        rects = [pymupdf.Rect(t.bbox) for t in tabs]
        for b in pg.get_text("blocks"):
            r = pymupdf.Rect(b[:4])
            if b[6] != 0:
                continue
            inside = any((r & tr).get_area() > 0.5 * max(r.get_area(), 1) for tr in rects)
            text = _nul(b[4]).strip()
            if inside or not text:
                continue
            lines = [ln.strip() for ln in text.split("\n") if ln.strip() and not HEADER_NOISE.match(ln.strip())]
            if lines:
                items.append(Item(pno, r.y0, "text", lines))
        for t in tabs:
            rows = [[_cell_text(pg, c) for c in row.cells] for row in t.rows]
            for k, (kind, data) in enumerate(_split_table(rows)):
                items.append(Item(pno, t.bbox[1] + k * 0.001, kind, data))
    items.sort(key=lambda i: (i.page, i.y))
    return items


def _split_table(rows: list[list[str]]) -> list[tuple[str, object]]:
    """검출기가 이웃한 표를 하나로 합친 경우를 바로잡는다: 빈 열을 없애고, 첫 칸이 빈 행은 앞 행의 이어진 글로 보고,
    표 안에 든 구역 제목(예: '수상경력')에서 표를 나눈다."""
    parts: list[tuple[str, object]] = []
    cur: list[list[str]] = []
    for r in rows:
        ne = [c for c in r if c]
        if not ne:
            continue
        if len(ne) == 1 and _norm(ne[0]) in HEADINGS:
            if cur:
                parts.append(("table", cur))
                cur = []
            parts.append(("text", [ne[0]]))
            continue
        if not r[0] and cur:
            cur[-1][-1] = (cur[-1][-1] + " " + " ".join(ne)).strip()      # 줄바꿈으로 이어진 칸
            continue
        cur.append(ne)
    if cur:
        parts.append(("table", cur))
    return parts


# ------------------------------------------------------------------ OCR 대체(글자 층이 없는 쪽)
_ocr = None


def ocr_page_lines(pg) -> list[str]:
    """쪽을 이미지로 그려 서버 안 OCR(EasyOCR 한국어+영어, 모델은 서버에 내려받아 둔다)로 읽는다. 외부로 보내지 않는다(NF-06).
    위에서 아래, 왼쪽에서 오른쪽 순서의 줄. OCR 은 글자를 틀릴 수 있어 지원자가 확인·수정한다."""
    global _ocr
    import numpy as np
    import easyocr

    if _ocr is None:
        _ocr = easyocr.Reader(["ko", "en"], gpu=False, verbose=False)
    pix = pg.get_pixmap(dpi=200)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.h, pix.w, pix.n)[:, :, :3]
    res = _ocr.readtext(img, detail=1, paragraph=False)
    rows: dict[int, list] = {}
    for box, text, _conf in res:
        rows.setdefault(round(box[0][1] / 14), []).append((box[0][0], text))
    return [_norm(" ".join(t for _, t in sorted(v))) for _, v in sorted(rows.items())]


def _stream_ocr(doc, pages: list[int]) -> list[Item]:
    out = []
    for pno in pages:
        lines = [ln for ln in ocr_page_lines(doc[pno]) if ln and not HEADER_NOISE.match(ln)]
        for i, ln in enumerate(lines):
            out.append(Item(pno, float(i), "text", [ln]))
    return out


def read_items(doc) -> tuple[list[Item], list[str]]:
    if len(doc) > MAX_PAGES:
        raise PdfError(f"최대 {MAX_PAGES}쪽까지 받습니다")
    layer_pages = [i for i, pg in enumerate(doc) if len(pg.get_text("text").strip()) >= 40]
    ocr_pages = [i for i in range(len(doc)) if i not in layer_pages]
    notes = []
    items = _stream_text_layer(doc) if layer_pages else []
    items = [it for it in items if it.page in layer_pages]
    if ocr_pages:
        items += _stream_ocr(doc, ocr_pages)
        notes.append(f"글자 층이 없는 {len(ocr_pages)}쪽을 OCR 로 읽었습니다. 표 칸은 확인이 필요합니다")
    items.sort(key=lambda i: (i.page, i.y))
    return items, notes


# ------------------------------------------------------------------ 구역 나누기와 칸 해석
def _split_sections(items: list[Item]) -> dict[str, list[Item]]:
    sec: dict[str, list[Item]] = {"_head": []}
    cur = "_head"
    for it in items:
        if it.kind == "text":
            rest: list[str] = []
            for ln in it.data:
                key = _norm(ln)
                if key in HEADINGS:
                    cur = key
                    sec.setdefault(cur, [])
                    continue
                rest.append(ln)
            if rest:
                sec.setdefault(cur, []).append(Item(it.page, it.y, "text", rest))
        else:
            sec.setdefault(cur, []).append(it)
    return sec


def _lines(items: list[Item]) -> list[str]:
    return [ln for it in items if it.kind == "text" for ln in it.data]


def _tables(items: list[Item]) -> list[list[list[str]]]:
    return [it.data for it in items if it.kind == "table"]


def _split_slash(s: str) -> list[str]:
    return [p.strip() for p in re.split(r"\s+/\s+", _norm(s))]


def _parse_pii(items: list[Item]) -> dict:
    kv: dict[str, str] = {}
    for t in _tables(items):
        for r in t:
            if len(r) >= 2 and r[0]:
                kv[_norm(r[0])] = _norm(r[1])
    ls = _lines(items)                         # OCR 대체: 표가 없으므로 줄에서 읽는다(라벨 값이 한 줄이거나 두 줄)
    full = " ".join(ls)
    for i, ln in enumerate(ls):
        for lab in ("성명", "생년월일", "주소", "Github"):
            if ln == lab and i + 1 < len(ls):
                kv.setdefault(lab, ls[i + 1])
            elif ln.startswith(lab + " "):
                kv.setdefault(lab, ln[len(lab) + 1:])
    if "휴대전화 / E-mail" not in kv and ls:
        ph = re.search(r"01[016789]-?\d{3,4}-?\d{4}", full)
        em = re.search(r"[\w.+-]+@[\w.-]+", full)
        if ph or em:
            kv["휴대전화 / E-mail"] = f"{ph.group(0) if ph else ''} / {em.group(0) if em else ''}"
    name_g = _split_slash(kv.get("성명", ""))
    ph_em = _split_slash(kv.get("휴대전화 / E-mail", ""))
    bd = re.search(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일", kv.get("생년월일", ""))
    gh = re.sub(r"\s*\(.*?\)\s*$", "", kv.get("Github", "")).strip()
    return {"name": name_g[0] if name_g else None, "gender": name_g[1] if len(name_g) > 1 else None,
            "birth_date": f"{int(bd.group(1)):04d}-{int(bd.group(2)):02d}-{int(bd.group(3)):02d}" if bd else None,
            "phone": ph_em[0] if ph_em else None, "email": ph_em[1] if len(ph_em) > 1 else None,
            "address": kv.get("주소") or None, "github_url": gh or None}


def _data_rows(t: list[list[str]], head: str) -> list[list[str]]:
    if not t or head not in _norm(t[0][0]):
        return []
    return [r for r in t[1:] if any(c for c in r) and not (_none(r[0]) and not any(c for c in r[1:]))]


def _parse_educations(items):
    out = []
    for t in _tables(items):
        for r in _data_rows(t, "기간"):
            a, b = _period(r[0])
            sp = _split_slash(r[1])
            gpa, scale = None, None
            m = re.search(r"([\d.]+)\s*[·/]\s*([\d.]+)", sp[2] if len(sp) > 2 else "")
            if m:
                gpa, scale = float(m.group(1)), float(m.group(2))
            out.append({"start_ym": a, "end_ym": b, "school": sp[0], "major": sp[1] if len(sp) > 1 else None, "gpa": gpa, "gpa_scale": scale,
                        "status": r[2] if len(r) > 2 else None})
    return out


def _parse_awards(items):
    out = []
    for t in _tables(items):
        for r in _data_rows(t, "수상일"):
            if _none(r[0]) and not any(r[1:]):
                continue
            out.append({"award_ym": _ym(r[0]), "name": r[1], "issuer": r[2], "description": r[3] if len(r) > 3 else None})
    return out


def _parse_careers(items):
    out = []
    for t in _tables(items):
        for r in _data_rows(t, "기간"):
            a, b = _period(r[0])
            sp = _split_slash(r[1])
            tot = sp[2] if len(sp) > 2 else None
            ym_, mo_ = re.search(r"(\d+)\s*년", tot or ""), re.search(r"(\d+)\s*개월", tot or "")
            from_text = (int(ym_.group(1)) * 12 if ym_ else 0) + (int(mo_.group(1)) if mo_ else 0) if (ym_ or mo_) else None
            out.append({"company": sp[0], "role": sp[1] if len(sp) > 1 else None, "start_ym": a, "end_ym": b,
                        "months": from_text if from_text is not None else _months(a, b), "total_text": tot, "summary_line": r[2] if len(r) > 2 else None, "duty_detail": None})
    return out


def _parse_certs(items):
    out = []
    for t in _tables(items):
        for r in _data_rows(t, "취득일"):
            out.append({"acquired_ym": _ym(r[0]), "name": r[1], "issuer": r[2] if len(r) > 2 else None})
    return out


def _parse_trainings(items):
    ls = _lines(items)
    out, cur = [], None
    for ln in ls:
        m = re.match(r"교육기간\s*/\s*기관\s*:\s*(.+?)\s*/\s*(.+)$", ln)
        if m:
            a, b = _period(m.group(1))
            cur = {"start_ym": a, "end_ym": b, "institution": m.group(2).strip(), "course": None, "detail": ""}
            out.append(cur)
        elif cur is not None and ln.startswith("교육과정"):
            cur["course"] = _norm(ln[len("교육과정"):])
        elif cur is not None and not _none(ln):
            cur["detail"] = (cur["detail"] + " " + _norm(ln)).strip()
    for c in out:
        c["detail"] = c["detail"] or None
    return out


def _parse_duties(items, careers):
    """경력직무 상세: '회사명 / 근무기간: ...' 아래 '수행 직무 ...' 문단을 경력에 붙인다. 보유기술 표는 따로."""
    ls = _lines(items)
    blocks, cur = [], None
    for ln in ls:
        if ln.startswith("회사명 / 근무기간"):
            cur = {"head": ln, "text": []}
            blocks.append(cur)
        elif cur is not None and ln not in ("보유기술",):
            cur["text"].append(ln)
    for b in blocks:
        company = _split_slash(b["head"].split(":", 1)[1])[0] if ":" in b["head"] else ""
        text = _norm(" ".join(b["text"]))
        text = re.sub(r"^수행\s*직무\s*", "", text)
        for c in careers:
            if c["company"] == company and not c["duty_detail"]:
                c["duty_detail"] = text
                break


def _parse_skills(items):
    out = []
    for t in _tables(items):
        for r in _data_rows(t, "분야"):
            empty = _none(r[0]) and _none(r[1] if len(r) > 1 else "")
            out.append({"field_raw": r[0], "skill_text_raw": r[1] if len(r) > 1 else "", "description": r[2] if len(r) > 2 else "", "is_empty": empty})
    return [s for s in out if not (s["is_empty"] and not s["description"])]


PROJ_LABELS = {"프로젝트주제 / 명": "topic_title", "프로젝트주소": "url", "수행기간 / 인원": "period_team", "동기 / 목표": "motivation",
               "개발환경": "env_raw", "담당역할": "role", "작업과정 및 성과": "process_result", "느낀점 / 성장점": "reflection"}


def _parse_projects(items):
    out = []
    for t in _tables(items):
        kv = {}
        for r in t:
            if len(r) >= 2 and _norm(r[0]) in PROJ_LABELS:
                kv[PROJ_LABELS[_norm(r[0])]] = _norm(r[1])
        if not kv:
            continue
        tt = _split_slash(kv.get("topic_title", ""))
        pt = _split_slash(kv.get("period_team", ""))
        a, b = _period(pt[0]) if pt else (None, None)
        team = re.search(r"(\d+)\s*명", pt[1]) if len(pt) > 1 else None
        out.append({"title": tt[1] if len(tt) > 1 else tt[0] if tt else None, "topic": tt[0] if tt else None,
                    "url": re.sub(r"\s*\(.*?\)\s*$", "", kv.get("url", "")).strip() or None, "start_date": a, "end_date": b,
                    "team_size": int(team.group(1)) if team else None, "motivation": kv.get("motivation"), "env_raw": kv.get("env_raw"),
                    "role": kv.get("role"), "process_result": kv.get("process_result"), "reflection": kv.get("reflection")})
    return out


def _parse_essays(items):
    essays = {v: "" for v in ESSAY_KEYS.values()}
    cur = None
    for ln in _lines(items):
        key = ESSAY_KEYS.get(_norm(ln))
        if key:
            cur = key
        elif cur:
            essays[cur] = (essays[cur] + " " + _norm(ln)).strip()
    return essays


def _parse_head(items):
    ls = [ln for ln in _lines(items) if _norm(ln) != "이력서"]
    posting = None
    headline_parts = []
    for ln in ls:
        m = re.search(r"\((JP-[A-Z]+-\d+)[^)]*\)", ln)
        if m and posting is None:
            posting = m.group(1)
            ln = re.sub(r"\s*\(JP-[A-Z]+-\d+[^)]*\)", "", ln)
            ln = re.split(r"\s+—\s+", ln)[0]
        headline_parts.append(_norm(ln))
    return posting, _norm(" ".join(p for p in headline_parts if p))


# ------------------------------------------------------------------ 입력 검증(경고만, 막지 않는다)
def validate(d: dict, today: dt.date | None = None) -> list[str]:
    today = today or dt.date.today()
    w: list[str] = []
    p = d["pii"]
    if p.get("email") and not re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", p["email"]):
        w.append("이메일 형식이 올바르지 않습니다")
    if p.get("phone") and not re.fullmatch(r"01[016789]-?\d{3,4}-?\d{4}", p["phone"]):
        w.append("휴대전화 형식이 올바르지 않습니다")

    def chk(a, b, label):
        if a and b and a > b:
            w.append(f"{label}: 시작이 끝보다 늦습니다")
        for x in (a, b):
            if x and x > today.isoformat():
                w.append(f"{label}: 미래 날짜가 있습니다")
    for e in d["educations"]:
        chk(e["start_ym"], e["end_ym"], "학력")
    for c in d["careers"]:
        chk(c["start_ym"], c["end_ym"], "경력")
    for pr in d["projects"]:
        chk(pr["start_date"], pr["end_date"], "프로젝트")
    for k, v in d["essays"].items():
        if INJECTION.search(v or ""):
            w.append(f"지시문 주입 문장 포함(자기소개서 {k}). 글은 원문 그대로 두되 지시로 따르지 않는다")
    return w


def parse_pdf(path_or_bytes, file_name: str | None = None) -> dict:
    raw = path_or_bytes if isinstance(path_or_bytes, (bytes, bytearray)) else open(path_or_bytes, "rb").read()
    try:
        doc = pymupdf.open(stream=bytes(raw), filetype="pdf")
    except Exception as e:  # noqa: BLE001
        raise PdfError("PDF 를 열 수 없습니다") from e
    items, notes = read_items(doc)
    sec = _split_sections(items)
    if "인적사항" not in sec:
        raise PdfError("정돌테크 지원서 양식이 아닙니다(인적사항 구역을 찾을 수 없습니다)")
    posting, headline = _parse_head(sec.get("_head", []))
    careers = _parse_careers(sec.get("경력사항", []))
    duty_sec = sec.get("경력직무 상세 · 보유기술", [])
    _parse_duties(duty_sec, careers)
    d = {"candidate_code": None, "posting_code": posting, "as_of": None, "form_version": "v0.3", "file_name": file_name,
         "file_sha256": hashlib.sha256(raw).hexdigest(), "headline": headline, "pii": _parse_pii(sec.get("인적사항", [])),
         "educations": _parse_educations(sec.get("학력사항", [])), "awards": _parse_awards(sec.get("수상경력", [])), "careers": careers,
         "certs": _parse_certs(sec.get("보유자격증", [])), "trainings": _parse_trainings(sec.get("교육사항 & 활동사항", [])),
         "skills": _parse_skills(duty_sec), "projects": _parse_projects(sec.get("프로젝트 소개서", [])),
         "essays": _parse_essays(sec.get("자기소개서", []))}
    d["warnings"] = notes + validate(d)
    return d

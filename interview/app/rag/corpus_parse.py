"""코퍼스 마크다운 파서와 검증 (META_SPEC v0.3, 통합 TRD 7.4·RC-30~35).
문서 = `#` 제목 뒤 META 한 줄 또는 `##` 섹션마다 doc= 가 붙은 META. 섹션 = 청크."""
from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass, field

META = re.compile(r"<!--\s*meta:\s*(.*?)\s*-->")
FORBID = re.compile(r"<!--\s*forbid:\s*(.*?)\s*-->")

DOC_TYPES = {"project", "research", "incident", "open_issue", "test_result", "unit_code", "criteria", "talent", "notice"}
TIER0_TYPES = {"criteria", "talent", "unit_code", "notice"}

# 섹션 공개 구분 (5.6). "— <역할>" 제목은 "—" 뒤 낱말로 판정한다.
SITUATION = ["개요", "현상", "영향 범위", "탐지 경위", "경과", "남은 위험", "문제 정의", "관련 연구", "가설", "막힌 지점",
             "한계와 남은 문제", "배경과 요구사항", "제약", "남은 과제", "시험 조건", "남은 질문", "남은 문제"]
HIDDEN = ["초록", "방법", "진행한 실험", "실험 결과", "사내 기술 보고서", "처음 세운 가설과 확인", "원인", "즉시 조치", "후속 조치",
          "선택하지 않은 대안", "지금까지 시도한 것", "버린 방법", "현재 방식", "결정 이유", "운영 수치", "결과", "판단"]
EXCLUDED = ["참고 문헌"]


@dataclass
class Chunk:
    chunk_id: str
    doc_id: str
    ord: int
    sec: str
    heading: str
    topic: str | None
    dept: list[str]
    level: list[str]
    ct_band: str
    related: list[str]
    forbid: list[str]
    text: str
    algo: str | None
    visibility: str | None  # tier 1·2 만 situation/hidden/excluded


@dataclass
class Doc:
    doc_id: str
    doc_type: str
    title: str
    tier: int
    topic: str | None
    disclosure: str
    status: str | None
    stages: list[str]
    source_file: str
    paired_doc: str | None
    chunks: list[Chunk] = field(default_factory=list)


def _kv(s: str) -> dict[str, str]:
    out = {}
    for part in s.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _lst(v: str | None) -> list[str]:
    return [x.strip() for x in v.split("|") if x.strip()] if v else []


def classify_heading(heading: str) -> str:
    """상황/숨김/제외 판정. 제목에 '—'가 있으면 마지막 '—' 뒤, '>' 가 있으면 마지막 '>' 뒤 낱말을 본다."""
    role = heading
    if "—" in role:
        role = role.rsplit("—", 1)[1]
    if ">" in role:
        role = role.rsplit(">", 1)[1]
    role = re.sub(r"^\s*[\d.]+\s*", "", role).strip()
    for w in EXCLUDED:
        if w in role:
            return "excluded"
    # 긴 낱말부터 맞춰 '한계와 남은 문제' 가 '남은 문제' 보다 먼저 걸리게 한다
    cands = [(w, "situation") for w in SITUATION] + [(w, "hidden") for w in HIDDEN]
    for w, kind in sorted(cands, key=lambda x: -len(x[0])):
        if role == w or w in role:
            return kind
    return "hidden"  # 모르면 숨김 쪽(평가에만 쓴다 — 안전한 쪽)


def parse_file(path: pathlib.Path) -> list[Doc]:
    docs: dict[str, Doc] = {}
    order: list[Doc] = []
    cur: Doc | None = None
    lines = path.read_text(encoding="utf-8").splitlines()
    i, n = 0, len(lines)
    title = ""
    while i < n:
        ln = lines[i]
        if ln.startswith("# "):
            title = ln[2:].strip()
            m = META.search(lines[i + 1]) if i + 1 < n else None
            if m and "doc" in _kv(m.group(1)):
                kv = _kv(m.group(1))
                cur = Doc(kv["doc"], kv["doc_type"], title, int(kv["tier"]), kv.get("topic"), kv["disclosure"],
                          kv.get("status"), _lst(kv.get("stages")), path.name, kv.get("paired_doc"))
                docs[cur.doc_id] = cur
                order.append(cur)
            i += 1
            continue
        if ln.startswith("## "):
            heading = ln[3:].strip()
            j = i + 1
            kv: dict[str, str] = {}
            forbid: list[str] = []
            while j < n and (META.search(lines[j]) or FORBID.search(lines[j])):
                m = META.search(lines[j])
                if m:
                    kv = _kv(m.group(1))
                f = FORBID.search(lines[j])
                if f:
                    forbid = _lst(f.group(1))
                j += 1
            k = j
            while k < n and not lines[k].startswith("## ") and not lines[k].startswith("# "):
                k += 1
            body = "\n".join(lines[j:k]).strip()
            if "doc" in kv:  # 섹션마다 문서 META 가 붙는 파일(JDC, 카드, 단위코드, 인재상 행동지표)
                d = docs.get(kv["doc"])
                if d is None:
                    d = Doc(kv["doc"], kv["doc_type"], heading if kv["doc"] == heading.split()[0] else title,
                            int(kv["tier"]), kv.get("topic"), kv["disclosure"], kv.get("status"),
                            _lst(kv.get("stages")), path.name, kv.get("paired_doc"))
                    docs[d.doc_id] = d
                    order.append(d)
                cur = d
                tok = heading.split()[0]
                sec = tok if tok != d.doc_id else "s1"
            else:
                sec = kv.get("sec", f"s{len(cur.chunks) + 1}") if cur else "s1"
            if cur is None:
                raise ValueError(f"{path.name}: 문서 META 없이 섹션 '{heading}'")
            vis = classify_heading(heading) if cur.tier in (1, 2) else None
            cur.chunks.append(Chunk(f"{cur.doc_id}#{sec}", cur.doc_id, len(cur.chunks) + 1, sec, heading,
                                    kv.get("topic", cur.topic), _lst(kv.get("dept")), _lst(kv.get("level")),
                                    kv.get("ct_band", ""), _lst(kv.get("related")), forbid, body, kv.get("algo"), vis))
            i = k
            continue
        i += 1
    return order


def parse_dir(d: pathlib.Path) -> list[Doc]:
    out: list[Doc] = []
    for p in sorted(d.glob("*.md")):
        out.extend(parse_file(p))
    return out


def validate(docs: list[Doc]) -> list[str]:
    """RC-30·32·35 의 핵심 검사. 위반 문구 목록을 돌려준다(빈 목록 = 통과)."""
    errs: list[str] = []
    ids = {d.doc_id for d in docs}
    sec_ids = {c.sec for d in docs for c in d.chunks}  # related 가 JDC 항목(JDC-BE-01) 같은 섹션 ID를 가리킬 수 있다
    seen_chunks: set[str] = set()
    for d in docs:
        if d.doc_type not in DOC_TYPES:
            errs.append(f"{d.doc_id}: doc_type {d.doc_type}")
        if not 0 <= d.tier <= 3:
            errs.append(f"{d.doc_id}: tier {d.tier}")
        if d.tier == 0 and d.doc_type not in TIER0_TYPES:
            errs.append(f"{d.doc_id}: tier0 에 {d.doc_type}")
        if d.tier in (0, 3) and d.disclosure != "public":
            errs.append(f"{d.doc_id}: tier{d.tier} 인데 disclosure={d.disclosure}")
        if d.tier in (1, 2) and "1차" in d.stages:
            errs.append(f"{d.doc_id}: tier1·2 는 1차 불가")
        if d.paired_doc and d.paired_doc not in ids:
            errs.append(f"{d.doc_id}: paired_doc {d.paired_doc} 없음")
        for c in d.chunks:
            if c.chunk_id in seen_chunks:
                errs.append(f"중복 chunk_id {c.chunk_id}")
            seen_chunks.add(c.chunk_id)
            if d.tier in (1, 2) and not c.forbid:
                errs.append(f"{c.chunk_id}: FORBID_MISSING")
            for r in c.related:
                if r not in ids and r not in sec_ids:
                    errs.append(f"{c.chunk_id}: related {r} 없음")
    return errs

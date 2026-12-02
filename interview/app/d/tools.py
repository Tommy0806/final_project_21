"""D 에이전트 도구 19개(2.2절). 감독 LLM 은 한 번에 도구 하나만 부른다. 순서는 도구 자신이 지킨다: 어긴 호출은 거절되고 실행되지 않는다(거절은 오류 카운터에 쌓인다, DOC-10·11).
- 상태는 doc_runs.proposals 에 둔다(thread 가 끊겨도 같은 기록에서 이어진다). 도구 호출은 모두 doc_tool_calls 에 남는다(DOC-13).
- 상한(R7·DOC-12): 단계 25, LLM 호출 80, 종류당 재생성 2회, 오류 6회. 값은 설정에서 읽는다. 에이전트가 고르고 도구가 거절한다.
- 감독 LLM 이 보는 도구 결과에는 tier 1·2 본문을 넣지 않는다(DOC-N02): 문서 ID·개수·요약만."""
from __future__ import annotations

import hashlib
import json
import re

import psycopg
import pymupdf
from psycopg.types.json import Jsonb

from app.d import corpus_write as CW
from app.d import docgen, vocab as V
from app.llm import router
from app.settings import settings

BASE = ["read_document", "describe_figures", "classify", "set_label", "reject_document", "translate_and_store", "propose_talent_values", "propose_screening_guide_update",
        "propose_tech_docs", "propose_open_issues", "propose_incident_docs", "regenerate_doc", "propose_staffing_request", "propose_jd_items", "propose_tech_cards",
        "submit_for_approval", "apply_to_corpus", "hold_for_human", "finish"]
assert len(BASE) == 19

TECH_ORDER = ["read_document", "classify", "set_label", "translate_and_store", "propose_tech_docs", "propose_open_issues", "propose_staffing_request", "propose_jd_items",
              "propose_tech_cards", "submit_for_approval", "apply_to_corpus", "finish"]
HR_KEYS = ["인재상", "채용", "인사", "면접", "역량 평가", "복지", "근무"]        # 의미 라우팅의 원형(임베딩 대신 사전 점검에 쓰는 보조 낱말)


class Rejected(Exception):
    pass


def cfg() -> dict:
    return settings()["doc_agent"]


class Ctx:
    """도구 한 번의 실행 맥락. doc_runs 한 줄을 읽고 쓴다."""

    def __init__(self, conn: psycopg.Connection, run_id: int, url: str):
        self.c, self.run_id, self.url = conn, run_id, url
        r = conn.execute("SELECT proposals, body_text, ko_text, chunks, label, doc_kind, hr_content, topic, product, llm_calls, steps, tool_errors, regen, file_sha256 FROM doc_runs WHERE run_id=%s", (run_id,)).fetchone()
        self.p = r[0] if isinstance(r[0], dict) else json.loads(r[0] or "{}")
        self.st = self.p.setdefault("state", {})
        self.body, self.ko, self.chunks, self.label, self.kind, self.hr, self.topic, self.product, self.llm_calls, self.steps, self.errors, self.regen, self.sha = r[1], r[2], (r[3] if isinstance(r[3], list) else json.loads(r[3] or "[]")), r[4], r[5], r[6], r[7], r[8], r[9], r[10], r[11], (r[12] if isinstance(r[12], dict) else json.loads(r[12] or "{}")), r[13]

    def save(self) -> None:
        self.c.execute("""UPDATE doc_runs SET proposals=%s, body_text=%s, ko_text=%s, chunks=%s, label=%s, doc_kind=%s, hr_content=%s, topic=%s, product=%s, llm_calls=%s, steps=%s,
                          tool_errors=%s, regen=%s, updated_at=now() WHERE run_id=%s""",
                       (Jsonb(self.p), self.body, self.ko, Jsonb(self.chunks), self.label, self.kind, self.hr, self.topic, self.product, self.llm_calls, self.steps, self.errors, Jsonb(self.regen), self.run_id))

    def need(self, *keys: str) -> None:
        for k in keys:
            if not self.st.get(k):
                raise Rejected(f"먼저 {k} 가 필요합니다")

    def llm(self, purpose: str, prompt: str, *, max_tokens: int = 3000, meta: dict | None = None) -> dict:
        """편입 단계의 LLM(DOC-05): 시험 판은 Anthropic, 설정으로 사내 모델로 바꿀 수 있다. 호출 상한을 코드가 지킨다(R7)."""
        if self.llm_calls >= cfg()["max_llm_calls"]:
            raise Rejected("LLM 호출 상한에 닿았습니다")
        tier = 3 if cfg()["llm"] == "external" else 1                        # 1 이면 사내 모델로만 간다(router 규칙)
        self.llm_calls += 1
        out = router.call(self.c, 0, None, purpose, prompt, tier, max_tokens=max_tokens, meta=meta or {}, doc_run=self.run_id, node=purpose)
        return out


def _chunk_text(text: str, lo: int = 200, hi: int = 500) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out, cur = [], ""
    for p in paras:
        while len(p) > hi:
            cut = p.rfind(" ", lo, hi) if " " in p[lo:hi] else hi
            cut = cut if cut > lo else hi
            if cur:
                out.append(cur); cur = ""
            out.append(p[:cut].strip()); p = p[cut:].strip()
        if len(cur) + len(p) + 1 <= hi:
            cur = (cur + " " + p).strip()
        else:
            if cur:
                out.append(cur)
            cur = p
    if cur:
        out.append(cur)
    merged: list[str] = []
    for c in out:                                                              # 너무 짧은 조각은 앞 조각에 붙인다
        if merged and len(c) < lo and len(merged[-1]) + len(c) + 1 <= hi:
            merged[-1] += " " + c
        else:
            merged.append(c)
    return merged


def clean_pdf_text(s: str) -> str:
    """PDF 에서 뽑은 글의 NUL(0x00)을 지운다. 수식 글꼴이 든 PDF 는 NUL 이 섞여 나오는데, PostgreSQL text 칸은 NUL 을 받지 않아
    문서 편입이 'DataError: … cannot contain NUL' 로 실패했다(11-20, 계정주가 넣은 논문 PDF)."""
    return s.replace("\x00", "")


# ------------------------------------------------------------------ 도구
def read_document(x: Ctx, **_) -> dict:
    """PDF 본문을 뽑고 참고문헌을 뗀 뒤 200~500자 청크로 나눈다(DOC-20). 가장 먼저 부른다."""
    raw = x.c.execute("SELECT file_bytes FROM doc_runs WHERE run_id=%s", (x.run_id,)).fetchone()[0]
    if x.body is None and not raw:
        raise Rejected("올린 파일을 찾을 수 없습니다")
    pages = images = 0
    if x.body is None:
        doc = pymupdf.open(stream=bytes(raw), filetype="pdf")
        pages = doc.page_count
        text, imgs = [], 0
        for pg in doc:
            text.append(clean_pdf_text(pg.get_text()))
            imgs += len(pg.get_images())
        images = imgs
        body = "\n\n".join(text)
    else:
        body = x.body
        pages = x.p.get("pages", 1)
    ref_at = max(body.rfind("참고 문헌"), body.rfind("참고문헌"), body.rfind("References"))
    ref_chars = 0
    if ref_at > len(body) * 0.5:
        ref_chars = len(body) - ref_at
        body = body[:ref_at]
    x.body = body
    x.chunks = _chunk_text(body)
    x.st["read_document"] = True
    return {"pages": pages, "body_chars": len(body), "chunks": len(x.chunks), "images": images, "sparse": len(body) < 400, "reference_chars": ref_chars, "excerpt": body[:300]}


def describe_figures(x: Ctx, **_) -> dict:
    """그림·스캔 쪽 설명을 본문에 덧붙인다(DOC-26, S). 이 판은 그림 없는 문서를 기본으로 하고, 그림이 있으면 개수만 알린다."""
    x.need("read_document")
    x.st["describe_figures"] = True
    return {"figures": 0, "appended": 0, "note": "그림 설명(비전)은 아직 쓰지 않는다. 본문만 쓴다"}


def classify(x: Ctx, **_) -> dict:
    """청크마다 인사/기술을 표시하고 인사 비율로 자동 판정한다: ≥0.5 비기술, ≥0.15 인사 LLM 확인, 그 밖은 기술 LLM 확인(DOC-21)."""
    x.need("read_document")
    from app.rag.loader import _embed  # 의미 라우팅: 인사·기술 원형과의 가까움
    model = settings()["corpus"]["embed_model"]
    hr_proto = ["채용 면접 인재상 역량 평가 지원자 선발 기준", "근무 복지 인사 제도 조직 문화 교육 휴가"]
    tech_proto = ["서버 데이터베이스 모델 학습 배포 장애 대응 시스템 구조 코드 성능", "알고리즘 API 네트워크 대기열 캐시 지연 처리량 설계"]
    vecs = _embed(model, hr_proto + tech_proto + [c[:400] for c in x.chunks[:200]])
    import math
    def cos(a, b):
        d = sum(i * j for i, j in zip(a, b)); na = math.sqrt(sum(i * i for i in a)); nb = math.sqrt(sum(j * j for j in b))
        return d / (na * nb) if na and nb else 0.0
    hrp, tp = vecs[:2], vecs[2:4]
    hr = 0
    for v in vecs[4:]:
        if max(cos(v, p) for p in hrp) > max(cos(v, p) for p in tp):
            hr += 1
    n = max(1, len(vecs) - 4)
    ratio = hr / n
    t = cfg()["thresholds"]
    auto = "non_tech" if ratio >= t["hr_ratio_non_tech"] else "tech"
    llm_label = None
    hr_llm = tech_llm = None
    if ratio >= t["hr_ratio_check"]:                                          # 인사 LLM 확인
        hr_llm = x.llm("d_classify_hr", f"아래 문서가 채용·인사(인재상·평가 기준 등)에 관한 문서인지 판단하세요. JSON만: {{\"hr\": true}}\n<data name=\"excerpt\">{x.body[:1500]}</data>", max_tokens=200).get("hr")
    else:
        tech_llm = x.llm("d_classify_tech", f"아래 문서가 소프트웨어·AI 제품의 기술 문서인지 판단하세요. JSON만: {{\"tech\": true}}\n<data name=\"excerpt\">{x.body[:1500]}</data>", max_tokens=200).get("tech")
    x.p["classify"] = {"hr_chunk_ratio": round(ratio, 3), "auto": auto, "hr_llm": hr_llm, "tech_llm": tech_llm}
    x.st["classify"] = True
    return {"hr_chunk_ratio": round(ratio, 3), "thresholds": t, "hr_llm": hr_llm, "tech_llm": tech_llm, "label": auto}


def set_label(x: Ctx, label: str = "", hr_content: bool = False, doc_kind: str = "", reason: str = "", **_) -> dict:
    """감독 LLM 이 최종 분류를 확정한다. 자동 판정과 다르면 이유가 필수이고 기록된다(DOC-22)."""
    x.need("classify")
    if label not in ("기술", "비기술"):
        raise Rejected("label 은 기술 또는 비기술이어야 합니다")
    auto = "기술" if x.p["classify"]["auto"] == "tech" else "비기술"
    differs = label != auto
    if differs and not reason.strip():
        raise Rejected("자동 판정과 다르면 reason 이 필요합니다")
    x.label, x.hr, x.kind = ("tech" if label == "기술" else "non_tech"), bool(hr_content), doc_kind or None
    x.p["label_reason"] = reason
    x.st["set_label"] = True
    return {"allowed": TECH_ORDER if label == "기술" else ["translate_and_store", "propose_talent_values", "propose_screening_guide_update", "submit_for_approval", "finish"], "differs_from_auto": differs}


def reject_document(x: Ctx, reason: str = "", **_) -> dict:
    """회사와 무관한 문서를 거부한다. 사유가 필수이고 ADM-022 목록에 보인다(DOC-23)."""
    x.need("classify")
    if x.st.get("set_label"):
        raise Rejected("set_label 뒤에는 거부할 수 없습니다")
    if not reason.strip():
        raise Rejected("거부 사유가 필요합니다")
    x.label = "unrelated"
    x.c.execute("UPDATE doc_runs SET status='rejected', reject_reason=%s WHERE run_id=%s", (reason, x.run_id))
    x.st["finished"] = True
    x.st["rejected"] = True
    return {"held": True, "rejected": True}


def translate_and_store(x: Ctx, **_) -> dict:
    """본문을 한국어로 번역한다(3000자 단위). 같은 PDF 는 번역을 다시 쓴다(DOC-24)."""
    x.need("set_label")
    hit = x.c.execute("SELECT ko_text FROM doc_translations WHERE file_sha256=%s", (x.sha,)).fetchone()
    reused = False
    if hit:
        x.ko, reused = hit[0], True
    else:
        parts = [x.body[i:i + 3000] for i in range(0, len(x.body), 3000)]
        ko = []
        for pt in parts:
            if re.search(r"[가-힣]", pt) and len(re.findall(r"[가-힣]", pt)) > len(pt) * 0.3:
                ko.append(pt)                                                  # 이미 한국어면 번역하지 않는다
            else:
                ko.append(str(x.llm("d_translate", f"다음 글을 자연스러운 한국어로 번역하세요. JSON만: {{\"ko\": \"...\"}}\n<data name=\"text\">{pt}</data>", max_tokens=4500).get("ko", pt)))
        x.ko = "\n\n".join(ko)
        x.c.execute("INSERT INTO doc_translations(file_sha256,ko_text) VALUES(%s,%s) ON CONFLICT DO NOTHING", (x.sha, x.ko))
    ko_chunks = _chunk_text(x.ko)
    x.p["ko_chunks"] = ko_chunks
    x.st["translate_and_store"] = True
    return {"ko_chars": len(x.ko), "ko_chunks": len(ko_chunks), "vector_store": "pgvector(임시 라우팅 벡터는 배정 때 계산)", "translation_reused": reused}


def _kind_chunks(x: Ctx, kind: str) -> str:
    """번역본 청크를 종류별로 배정한다(DOC-25): 종류마다 상위 16개. 검색어와의 가까움(임베딩)으로 고른다."""
    from app.rag.loader import _embed
    chunks = x.p.get("ko_chunks") or _chunk_text(x.ko or x.body or "")
    q = {"project3": "시스템 구성 부서별 역할 기본 기술 개요", "project2": "설계 결정 이유 현재 방식 제약 운영", "project1": "난제 목표 가설 막힌 지점 한계", "research": "연구 실험 가설 방법 결과 한계",
         "unit_code": "알고리즘 자료구조 구현 코드", "open_issue": "미해결 장애 원인 불명 남은 질문", "incident_detail": "장애 원인 조치 경과 영향", "incident_public": "장애 개요 원인 조치"}[kind]
    model = settings()["corpus"]["embed_model"]
    vecs = _embed(model, [q] + [c[:400] for c in chunks])
    import math
    def cos(a, b):
        d = sum(i * j for i, j in zip(a, b)); na = math.sqrt(sum(i * i for i in a)); nb = math.sqrt(sum(j * j for j in b))
        return d / (na * nb) if na and nb else 0.0
    order = sorted(range(len(chunks)), key=lambda i: -cos(vecs[0], vecs[i + 1]))[:16]
    x.p.setdefault("assigned", {})[kind] = sorted(order)
    return "\n---\n".join(chunks[i] for i in sorted(order))


def _next_index(conn: psycopg.Connection, prefix: str, docs: dict, kind: str) -> int:
    """문서 ID 번호: 코퍼스에 있는 가장 큰 번호 + 1. 장애 회고 공개판은 상세판과 같은 번호를 쓴다."""
    if kind == "incident_public" and docs.get("incident_detail"):
        return int(re.search(r"-(\d+)$", docs["incident_detail"]["doc_id"]).group(1))
    rows = conn.execute("SELECT doc_id FROM company_docs WHERE doc_id LIKE %s", (prefix + "%",)).fetchall()
    nums = [int(m.group(1)) for (d,) in rows if (m := re.match(rf"{re.escape(prefix)}(\d+)", d))]
    mine = [int(m.group(1)) for d in docs.values() if (m := re.match(rf"{re.escape(prefix)}(\d+)", d.get("doc_id", "")))]
    return max(nums + mine + [0]) + 1


def _gen(x: Ctx, kind: str, extra: str = "") -> dict:
    raw = x.llm(f"d_gen_{kind}", docgen.prompt(kind, _kind_chunks(x, kind), extra), max_tokens=cfg()["gen_max_tokens"], meta={"kind": kind})
    topic = x.topic or re.sub(r"[^A-Z]", "", str(raw.get("topic") or "").upper())[:6]
    if not (3 <= len(topic) <= 6):
        topic = (x.topic or "NEW")
    x.p.setdefault("raw", {})[kind] = raw                                       # LLM 원본을 남긴다(DOC-14)
    if not x.topic:
        x.topic, x.product = topic, str(raw.get("product") or topic)
    prefix = {"unit_code": "UNT-A", "open_issue": f"ISS-{x.topic}-", "incident_detail": f"INC-{x.topic}-", "incident_public": f"INC-{x.topic}-"}.get(kind)
    idx = _next_index(x.c, prefix, x.p.get("docs") or {}, kind) if prefix else 1                 # 이미 있는 문서 ID 와 겹치지 않는 번호
    res = docgen.build(kind, raw, x.topic, idx)
    x.p.setdefault("docs", {})
    if res["ok"]:
        x.p["docs"][kind] = {k: res[k] for k in ("kind", "doc_id", "markdown", "file", "tier", "doc_type", "forbid")}
    return {k: res.get(k) for k in ("kind", "ok", "sections", "need_at_least")} | {"dropped": res.get("dropped", []), "doc_id": res.get("doc_id")}


def propose_tech_docs(x: Ctx, **_) -> dict:
    """기술 문서를 종류별로 만든다(DOC-30): 3급·2급·1급 프로젝트, 연구 논문, 단위 코드. 최소 섹션에 못 미치면 그 종류는 실패로 표시한다."""
    x.need("translate_and_store")
    if x.label != "tech":
        raise Rejected("기술 문서가 아닙니다")
    results = {k: _gen(x, k) for k in cfg()["tech_kinds"]}
    x.p["tech_results"] = results
    x.st["propose_tech_docs"] = True
    ok = [k for k, r in results.items() if r["ok"]]
    return {"product": x.product, "topic_code": x.topic, "results": results, "coverage": _coverage(x), "vocab_notes": [], "ok_kinds": ok}


def _coverage(x: Ctx) -> dict:
    """화상용(직무 × 난이도 섹션 수)과 코딩용(직무 × 등급 허용 유형의 단위 코드 수) coverage(DOC-45). 부족하면 반영은 하되 알림에 붙는다."""
    docs = x.p.get("docs", {})
    interview = {k: len(re.findall(r"^## ", d["markdown"], flags=re.M)) for k, d in docs.items() if k.startswith("project") or k == "research"}
    units = len(re.findall(r"^## ", docs.get("unit_code", {}).get("markdown", ""), flags=re.M))
    return {"interview_sections": interview, "unit_codes": units, "low": [] if units >= 3 else ["3번 출제 대체 문제 가능성"]}


def propose_open_issues(x: Ctx, **_) -> dict:
    x.need("propose_tech_docs")
    x.st["propose_open_issues"] = True
    r = _gen(x, "open_issue")
    return {"issues": 1 if r["ok"] else 0, "dropped": r.get("dropped", []), "doc_id": r.get("doc_id")}


def propose_incident_docs(x: Ctx, **_) -> dict:
    """장애 회고 상세판 + 공개판 한 쌍(사후분석 문서일 때만)."""
    x.need("propose_open_issues")
    if x.kind != "사후분석":
        raise Rejected("사후분석 문서가 아닙니다")
    a, b = _gen(x, "incident_detail"), _gen(x, "incident_public")
    if a.get("doc_id") and b.get("doc_id"):                                     # 공개판 paired_doc = 상세판
        d = x.p["docs"]["incident_public"]
        d["markdown"] = d["markdown"].replace("; status=done;", f"; status=done; paired_doc={a['doc_id']};", 1)
    x.st["propose_incident_docs"] = True
    return {"detail": a, "public": b}


def regenerate_doc(x: Ctx, kind: str = "", instruction: str = "", **_) -> dict:
    """그 종류만 다시 쓴다. 종류당 2회를 넘으면 거절한다(DOC-12)."""
    x.need("propose_tech_docs")
    if kind not in V.KINDS:
        raise Rejected("알 수 없는 문서 종류입니다")
    n = int(x.regen.get(kind, 0))
    if n >= cfg()["max_regen_per_kind"]:
        raise Rejected(f"{kind} 재생성 상한({cfg()['max_regen_per_kind']}회)에 닿았습니다")
    x.regen[kind] = n + 1
    return _gen(x, kind, instruction)


def propose_staffing_request(x: Ctx, dept: str | None = None, **_) -> dict:
    """인력 요청 제안. 입력은 방금 만든 기술 문서의 공개 섹션(tier 0·3)과 단위 코드 요약뿐이다(2.8절)."""
    x.need("propose_tech_docs")
    from app.d import staffing
    r = staffing.propose(x, dept)
    x.st["propose_staffing_request"] = True
    return r


def propose_jd_items(x: Ctx, **_) -> dict:
    x.need("propose_staffing_request")
    from app.d import staffing
    r = staffing.propose_jd(x)
    x.st["propose_jd_items"] = True
    return r


def propose_tech_cards(x: Ctx, **_) -> dict:
    x.need("propose_jd_items")
    from app.d import staffing
    r = staffing.propose_cards(x)
    x.st["propose_tech_cards"] = True
    return r


def propose_talent_values(x: Ctx, **_) -> dict:
    """비기술 문서에서 인재상(09)·행동지표(16) 후보를 만든다(hr_content=true 일 때만)."""
    x.need("translate_and_store")
    if x.label != "non_tech" or not x.hr:
        raise Rejected("인사 내용이 있는 비기술 문서만 인재상 후보를 만듭니다")
    out = x.llm("d_talent", f"문서에서 인재상 가치와 행동 지표 후보를 정리하세요. JSON만: {{\"values\": [{{\"code\": \"OWN\", \"name\": \"주인의식\", \"indicators\": [\"...\"]}}]}}\n<data name=\"doc\">{(x.ko or x.body)[:6000]}</data>")
    x.p["talent"] = out.get("values") or []
    x.st["propose_talent_values"] = True
    return {"candidates": len(x.p["talent"])}


def propose_screening_guide_update(x: Ctx, **_) -> dict:
    x.need("translate_and_store")
    if x.label != "non_tech":
        raise Rejected("비기술 문서만 서류 가이드 후보를 만듭니다")
    out = x.llm("d_guide", f"서류 전형 가이드(18)에 더할 섹션 후보를 정리하세요. JSON만: {{\"sections\": [{{\"title\": \"...\", \"body\": \"...\"}}]}}\n<data name=\"doc\">{(x.ko or x.body)[:6000]}</data>")
    x.p["guide"] = out.get("sections") or []
    x.st["propose_screening_guide_update"] = True
    return {"candidates": len(x.p["guide"])}


def submit_for_approval(x: Ctx, **_) -> dict:
    """승인이 필요한 후보(hrq·talent09·talent16·guide)를 승인 대기에 올린다. 후보가 없으면 거절한다(DOC-82)."""
    submitted = []
    if x.label == "tech" and x.p.get("staffing"):
        submitted.append({"kind": "hrq", "title": "인력 요청"})
    if x.label == "non_tech":
        if x.p.get("talent"):
            submitted += [{"kind": "talent09", "title": "인재상"}, {"kind": "talent16", "title": "행동 지표"}]
        if x.p.get("guide"):
            submitted.append({"kind": "guide", "title": "서류 가이드"})
    if not submitted:
        raise Rejected("올릴 후보가 없습니다")
    x.p["submitted"] = submitted
    x.st["submit_for_approval"] = True
    return {"submitted": submitted}


def apply_to_corpus(x: Ctx, exclude_docs: list[str] | None = None, **_) -> dict:
    """검사를 통과한 기술 문서·JD·기술 카드를 코퍼스에 쓴다(2.6절). 쓴 문서는 확인 대기다. 실패하면 되돌리고 사유를 돌려준다."""
    x.need("submit_for_approval")                       # 11-24: 승인 대기에 올린 뒤에만 반영한다(시스템 지시의 순서를 도구가 지킨다, R7)
    if not x.st.get("propose_tech_docs"):
        raise Rejected("기술 문서가 없습니다")
    docs = [d for k, d in x.p.get("docs", {}).items() if not exclude_docs or d["doc_id"] not in exclude_docs]
    extra = x.p.get("jd_docs", []) + x.p.get("card_docs", [])
    docs = docs + [e for e in extra if not exclude_docs or e["doc_id"] not in exclude_docs]
    if not docs:
        raise Rejected("반영할 문서가 없습니다")
    try:
        res = CW.apply_docs(x.url, x.run_id, [{"doc_id": d["doc_id"], "markdown": d["markdown"], "file": d["file"]} for d in docs], source=f"doc_run:{x.run_id}", fail_at=x.p.get("fail_at"))
    except CW.CorpusBusy as e:
        raise Rejected(str(e))
    except CW.CorpusWriteFailed as e:
        x.p["apply_error"] = {"stage": e.stage, "errors": e.errors[:5]}
        return {"applied": False, "stage": e.stage, "errors": e.errors[:5], "hint": "regenerate_doc 로 고치거나 exclude_docs 로 빼고 다시 반영하세요"}
    x.p["applied"] = res
    x.c.execute("UPDATE doc_runs SET corpus_version=%s WHERE run_id=%s", (res["version"], x.run_id))
    x.st["apply_to_corpus"] = True
    return {"applied": True, "version": res["version"], "docs": res["docs"], "changes": res["docs"], "coverage": _coverage(x)}


def hold_for_human(x: Ctx, reason: str = "", **_) -> dict:
    x.c.execute("UPDATE doc_runs SET status='held', hold_reason=%s WHERE run_id=%s", (reason or "사람이 확인해야 합니다", x.run_id))
    x.st["finished"] = True
    x.st["held"] = True
    return {"held": True}


def finish(x: Ctx, summary: str = "", **_) -> dict:
    """미처리 후보가 있으면 거절한다. 문서 확인·인력 요청은 사람이 이어서 한다(R1: 자동으로 넘기지 않는다)."""
    if x.label == "tech" and not (x.st.get("apply_to_corpus") or x.p.get("apply_error")):
        raise Rejected("미처리 후보가 있습니다(apply_to_corpus)")
    if x.label == "non_tech" and not x.st.get("submit_for_approval"):
        raise Rejected("미처리 후보가 있습니다(submit_for_approval)")
    if not x.st.get("set_label"):
        raise Rejected("set_label 전에는 끝낼 수 없습니다")
    x.p["summary"] = summary
    x.st["finished"] = True
    return {"finished": True}


TOOLS = {n: globals()[n] for n in BASE}

"""S2 도구 6개와 가드(5.10절). 규칙판과 에이전트판이 같은 함수를 부른다(07b).
- 도구는 {ok: True, ...} 또는 {ok: False, rejected: <사유>} 를 돌려준다. 거절은 센다(IV-A02).
- 기준(70점·CE 0.4·깊이·상한)은 여기서 코드로 막는다(R7). 에이전트 프롬프트로 막지 않는다.
- 에이전트가 받는 글: 문서 ID·주제·점검을 통과한 질문 글·점수·CE·가린 답변. tier 1·2 본문은 돌려주지 않는다(IV-A04).
- ask_candidate 는 대기 전에 아무것도 쓰지 않는다. 저장은 score_answer 가 같은 키(session_id,item)로 덮어쓴다(IV-A09).
- 꼬리 검색의 RAG-Fusion(07장 7.2, RAG-20)은 설정 s2.tail_fusion.enabled 로 켜고 끈다(11-23 계정주 결정으로 켬). 개념 나누기는 사내 모델이 하고(R4),
  나눈 구절이 답변 원문에 그대로 있는지는 코드가 확인한다(R7). 끄면 검색·호출이 지금과 같다."""
from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Callable

import psycopg

from app.llm import router
from app.llm.mask import find_forbidden
from app.prompts import s2 as P
from app.rag.search import Filters, fused_search, posting_forbid_words, search
from app.s2 import checks, local_models, scoring
from app.settings import settings

RUBRIC_TECH = [("accuracy", "기술 정확성", 30, "설명한 개념·원인 분석·해결 방법이 기술적으로 맞는가"),
               ("applicability", "회사 프로젝트 적용 가능성", 30, "회사의 기술 스택·아키텍처·실제 사례에 적용 가능한가"),
               ("depth", "문제 해결 깊이", 25, "원인→선택지→트레이드오프→결정 이유까지 설명하는가"),
               ("evidence", "구체성과 근거", 15, "본인 역할·수치·측정 결과 같은 확인 가능한 사실로 말하는가")]
KINDS = {"main", "retry", "tail1", "tail2", "supp"}
TIER_OF = {"main": 3, "retry": 3, "tail1": 2, "tail2": 1}


@dataclass
class Turn:
    item: int
    kind: str                 # q1 q2 main retry tail1 tail2 supp
    track: str                # nontech | tech
    qid: str
    topic: str | None = None
    depth: int = 0
    band: str = "중"
    question: str = ""
    situation: str | None = None
    doc_ids: list[str] = field(default_factory=list)
    evidence: list[dict] = field(default_factory=list)   # {chunk_id, role, rrf_rank, filter_ok}
    jdc_id: str | None = None
    min_tier: int = 0
    checks: dict = field(default_factory=dict)
    fallback: bool = False
    supp_of: int | None = None
    retry_of: int | None = None
    answer: str | None = None
    status: str | None = None
    asked: bool = False
    scored: bool = False
    score: float | None = None
    ce: float | None = None
    evaluated: bool = False
    meta: dict = field(default_factory=dict)


@dataclass
class Run:
    session_id: int
    application_id: int
    band_now: str = "중"
    turns: list[Turn] = field(default_factory=list)
    topic_order: list[str] = field(default_factory=list)
    used_topics: list[str] = field(default_factory=list)
    closed_topics: list[str] = field(default_factory=list)
    retried_topics: list[str] = field(default_factory=list)
    cur_topic: str | None = None
    expected: dict | None = None            # score_answer 가 정한 다음 행동 {action, band}
    cands: dict = field(default_factory=dict)  # doc_id -> {topic, doc_type, rank, chunk_ids}
    used_events: list[str] = field(default_factory=list)
    used_jdcs: list[str] = field(default_factory=list)
    rejected: int = 0
    next_item: int = 1
    round_no: int = 0                        # 주제를 한 바퀴 다 쓰면 다음 바퀴(계정주 11-16)

    def counted(self) -> list[Turn]:
        return [t for t in self.turns if t.kind != "supp"]

    def tech_count(self) -> int:
        return len([t for t in self.counted() if t.track == "tech"])

    def by_qid(self, qid: str) -> Turn | None:
        return next((t for t in self.turns if t.qid == qid), None)

    def last_scored(self) -> Turn | None:
        xs = [t for t in self.turns if t.scored and t.kind != "supp" and t.track == "tech"]
        return xs[-1] if xs else None


QUOTE_MARKS = " \"'“”‘’"


def _norm_space(x: str | None) -> str:
    return re.sub(r"\s+", " ", x or "").strip()


def event_key(doc_id: str) -> str:
    """같은 사건의 공개판(-P)·상세판은 한 번만(FR-79)."""
    return re.sub(r"-P$", "", doc_id)


def rej(code: str, run: Run) -> dict:
    run.rejected += 1
    return {"ok": False, "rejected": code}


class Toolbox:
    def __init__(self, conn: psycopg.Connection, run: Run, ctx: dict, answer_fn: Callable[[dict], dict],
                 ce_fn: Callable[[str, str], float | None] | None = None):
        self.c, self.run, self.ctx, self.answer_fn = conn, run, ctx, answer_fn
        self.ce_fn = ce_fn or local_models.ce_score
        self.cfg = settings()["s2"]

    # ------------------------------------------------------------------ 공통
    def _llm(self, purpose: str, prompt: str, min_tier: int, item: int | None, *, forbid=None, meta=None, max_tokens=None):
        # R5·NF-21: 보내기 직전에 프롬프트 전체를 한 번 더 가린다(질문 글에 인용된 답변 등 어느 길로 들어왔든 이름·연락처·학교·회사 0건)
        prompt = self._masked(prompt)
        return router.call(self.c, self.run.session_id, item, purpose, prompt, min_tier, forbid=forbid or [],
                           pii=self.ctx["pii"], max_tokens=max_tokens or self.cfg["llm_max_tokens"], meta=meta)

    def _basic_forbid(self) -> list[str]:
        """1·2번·본 질문·재질문의 금지어(IV-42): 공고에 고정된 코퍼스 판(R11)의 기밀 청크 금지어 전부. 한 면접에서 한 번만 읽는다."""
        if getattr(self, "_basic_forbid_cache", None) is None:
            self._basic_forbid_cache = posting_forbid_words(self.c, self.run.application_id)
        return self._basic_forbid_cache

    def _forbid_for(self, chunk_ids: list[str]) -> list[str]:
        if not chunk_ids:
            return []
        rows = self.c.execute("SELECT forbid FROM doc_chunks WHERE chunk_id = ANY(%s)", (chunk_ids,)).fetchall()
        return sorted({w for (f,) in rows for w in f})

    def _chunks(self, doc_ids: list[str], visibility: list[str] | None = None) -> list[dict]:
        sql = """SELECT chunk_id,doc_id,heading,chunk_text,section_visibility FROM doc_chunks
                 WHERE doc_id = ANY(%s) {v} ORDER BY doc_id, ord"""
        params: list = [doc_ids]
        v = ""
        if visibility:
            v = "AND section_visibility = ANY(%s)"
            params.append(visibility)
        rows = self.c.execute(sql.format(v=v), params).fetchall()
        return [dict(chunk_id=r[0], doc_id=r[1], heading=r[2], text=r[3], vis=r[4]) for r in rows]

    def _masked(self, text: str) -> str:
        """외부로 나가는 답변 글 가리기(R5, NF-21): 이름·연락처에 더해 이력서의 학교·회사 이름까지(S0 와 같은 Blind)."""
        return self.ctx["blind"].mask(text)

    def _chain(self, topic: str | None, upto_item: int | None = None) -> str:
        parts = []
        for t in self.run.turns:
            if t.topic == topic and t.track == "tech" and t.answer is not None and (upto_item is None or t.item < upto_item):
                parts.append(f"Q: {t.situation + ' ' if t.situation else ''}{t.question}\nA: {self._masked(t.answer)[:self.cfg['answer_chars']['chain']]}")
        return "\n".join(parts) or "(없음)"

    def _band_candidates(self, band: str) -> list[str]:
        """그 난이도 문서가 없으면 아래 → 위 순서로 대체하고 기록한다(IV-22)."""
        i = scoring.BANDS.index(band)
        return [band] + [scoring.BANDS[j] for j in range(i - 1, -1, -1)] + [scoring.BANDS[j] for j in range(i + 1, 3)]

    # ------------------------------------------------------------------ 준비: 주제 순서(IV-11)
    def prepare_topics(self) -> list[str]:
        base = self.ctx["main_query"](self.run)
        f = Filters(tiers=[3], stage="2차", dept=self.ctx["dept"], exclude_prefixes=["PUB-"])
        hits = search(self.c, self.run.application_id, base, f, self.cfg["search_k"]["topics"])
        order: list[str] = []
        for h in hits:
            if h.topic and h.topic not in order:
                order.append(h.topic)
        self.run.topic_order = order
        return order

    # ------------------------------------------------------------------ 도구 1
    def search_evidence(self, query: str, scope: str, topic: str | None = None) -> dict:
        t0 = time.time()
        res = self._search_evidence(query, scope, topic)
        self._search_ms = getattr(self, "_search_ms", 0) + int((time.time() - t0) * 1000)   # 다음에 만드는 질문의 검색 시간
        if res.get("ok"):
            res["scope"] = scope
        return res

    def _search_evidence(self, query: str, scope: str, topic: str | None = None) -> dict:
        r = self.run
        if scope not in ("main", "tail1", "tail2"):
            return rej("bad_scope", r)
        if scope == "main":
            self._roll_if_exhausted()
            if topic and topic not in r.topic_order:
                return rej("topic_not_candidate", r)
            if topic and topic in r.used_topics:
                return rej("topic_used", r)
            if topic and topic in r.closed_topics:
                return rej("topic_closed", r)
            base = self.ctx["main_query"](r)
            res, used_band = [], None
            for band in self._band_candidates(r.expected["band"] if r.expected else r.band_now):
                f = Filters(tiers=[3], stage="2차", dept=self.ctx["dept"], ct_band=band, topic=topic,
                            exclude_prefixes=["PUB-"],
                            exclude_doc_ids=[d for e in r.used_events for d in (e, e + "-P")])
                if not topic:
                    f.topic = None
                k_main = self.cfg["search_k"]["main"]
                # 11-24: 쓴·닫힌 주제를 거른 뒤에 상위 k 로 자른다(전에는 자른 뒤에 걸러 아래 순위의 쓸 문서를 놓쳤다). 걸러질 수만큼 더 받는다
                res = search(self.c, r.application_id, base, f, k_main + len(set(r.used_topics) | set(r.closed_topics)), weak_query_for_bm25=base + " " + query)
                res = [h for h in res if h.topic not in r.used_topics and h.topic not in r.closed_topics][:k_main]
                if res:
                    used_band = band
                    break
            if not res:
                return {"ok": True, "candidates": [], "empty": True}
            self._prefer_alternate_type(res)
            r.cands = {}
            for h in res:                             # 11-24: 같은 문서의 섹션이 둘 이상이면 순위가 높은(먼저 나온) 것을 남기고 섹션은 모은다
                if h.doc_id in r.cands:
                    r.cands[h.doc_id]["chunk_ids"].append(h.chunk_id)
                else:
                    r.cands[h.doc_id] = {"topic": h.topic, "rank": h.rrf_rank, "chunk_ids": [h.chunk_id], "band": used_band}
            return {"ok": True, "band_used": used_band,
                    "candidates": [{"doc_id": h.doc_id, "topic": h.topic, "kind": "incident" if "INC-" in h.doc_id else "project",
                                    "title": h.heading, "summary": h.text[:self.cfg["candidate_summary_chars"]], "rrf_rank": h.rrf_rank} for h in res]}
        # 꼬리: 직전 답변 원문이 질의다(RAG-03, N47). 에이전트가 준 말은 BM25 에 덧붙일 뿐이다.
        last = r.last_scored()
        if not last or not r.cur_topic or r.cur_topic in r.closed_topics:
            return rej("no_topic_to_continue", r)
        if scope != f"tail{last.depth + 1}" if last.kind != "retry" else scope != "tail1":
            return rej("scope_depth_mismatch", r)
        ans = last.answer or ""
        k = self.cfg["search_k"]["tail"]
        fz = self._fusion_plan(ans, scope)            # None = RAG-Fusion 꺼짐(지금 검색 그대로)

        def find(f: Filters) -> list:
            if fz and fz["used"]:                     # 개념마다 검색해 RRF 로 합친 상위 k(RAG-20)
                return fused_search(self.c, r.application_id, fz["queries"], f, k,
                                    per_query_k=self.cfg["tail_fusion"]["per_concept_k"], weak_suffix=query)
            return search(self.c, r.application_id, ans, f, k, weak_query_for_bm25=ans + " " + query)

        if scope == "tail1":
            pref = self._paired_detail(last.doc_ids)
            f = Filters(tiers=[2], stage="2차", dept=self.ctx["dept"], topic=r.cur_topic)
            hits = find(f)
            if pref:
                ph = search(self.c, r.application_id, ans, Filters(tiers=[2], doc_ids=pref), self.cfg["search_k"]["tail_pref"])
                hits = (ph + [h for h in hits if h.doc_id not in {x.doc_id for x in ph}])[:k]
        else:
            tail1 = next((t for t in reversed(r.turns) if t.kind == "tail1"), None)
            rel = self._related_tier1(tail1.doc_ids[0]) if tail1 and tail1.doc_ids else []
            hits = []
            if rel:
                hits = find(Filters(tiers=[1], doc_ids=rel))
            if not hits:
                hits = find(Filters(tiers=[1], stage="2차", topic=r.cur_topic))
        if not hits:
            return {"ok": True, "candidates": [], "empty": True}
        r.cands = {}
        for h in hits:                                # 11-24: 같은 문서의 섹션이 둘이면 순위가 높은 것을 남기고 섹션은 모은다
            if h.doc_id in r.cands:
                r.cands[h.doc_id]["chunk_ids"].append(h.chunk_id)
            else:
                r.cands[h.doc_id] = {"topic": h.topic, "rank": h.rrf_rank, "chunk_ids": [h.chunk_id]}
        if fz is not None:                            # 개념 수 기록(RAG-20). 개념 구절(답변 글)은 체크포인트에 넣지 않는다(LG-10)
            rec = {k_: v for k_, v in fz.items() if k_ != "queries"}
            for h in hits:
                r.cands[h.doc_id]["fusion"] = {**rec, "sources": [list(x) for x in getattr(h, "sources", [])]}
        # tier 1·2 는 ID·주제만 돌려준다(R4)
        return {"ok": True, "candidates": [{"doc_id": h.doc_id, "topic": h.topic, "rrf_rank": h.rrf_rank} for h in hits]}

    def _fusion_plan(self, ans: str, scope: str) -> dict | None:
        """RAG-Fusion 라우터(RC-12): 답변의 개념 수가 min_concepts 이상이면 개념별 검색을 쓴다. 꺼져 있으면 None(아무것도 부르지 않는다).
        개념 나누기에 실패하면 답변 원문 한 번 검색(지금 방식)으로 간다. Fusion 을 검증 실패의 대체 경로로 쓰지 않는다(07장 7.2)."""
        fc = self.cfg.get("tail_fusion") or {}
        if not fc.get("enabled"):
            return None
        info: dict = {"concepts": 0, "used": False}
        try:
            qs = self._split_concepts(ans, TIER_OF[scope], self.run.next_item)
        except router.AuthError:
            raise
        except Exception as e:  # noqa: BLE001
            info["reason"] = f"split_failed:{type(e).__name__}"
            return info
        info["concepts"] = len(qs)
        if len(qs) >= fc["min_concepts"]:
            info.update(used=True, queries=qs)
        else:
            info["reason"] = "below_min_concepts"
        return info

    def _split_concepts(self, ans: str, tier: int, item: int) -> list[str]:
        """답변이 다루는 개념을 나눈다. 꼬리 검색은 기밀 문서(tier 1·2)를 찾는 일이므로 사내 모델로만 부른다(min_tier = 꼬리의 tier, R4).
        모델은 개념마다 답변의 구절을 그대로 옮긴다. 답변 원문(가린 글)에 그대로 없는 구절·짧은 구절·중복은 코드가 버리고, 상한에서 자른다(R7).
        그래서 검색 질의는 언제나 답변 원문의 일부다(RC-11)."""
        fc = self.cfg["tail_fusion"]
        src = _norm_space(self._masked(ans))
        out = self._llm("tail_concepts", P.render(P.CONCEPTS, answer=P.data("answer", src), max_n=str(fc["max_concepts"])), tier, item,
                        meta={"n": item}, max_tokens=fc["concept_max_tokens"])
        keep: list[str] = []
        for c in out.get("concepts") or []:
            quote = _norm_space(str(c.get("quote") if isinstance(c, dict) else c)).strip(QUOTE_MARKS)
            if len(quote) < fc["concept_min_chars"] or quote not in src or quote in keep:
                continue
            keep.append(quote)
        return keep[:fc["max_concepts"]]

    def _prefer_alternate_type(self, res) -> None:
        """프로젝트 ↔ 장애 회고는 적게 쓴 쪽을 먼저. 후보의 순서만 바꾸고 후보를 빼지 않는다(IV-11)."""
        used_inc = sum("INC-" in e for e in self.run.used_events)
        used_prj = len(self.run.used_events) - used_inc
        want_inc = used_inc < used_prj
        res.sort(key=lambda h: (("INC-" in h.doc_id) != want_inc, h.rrf_rank))

    def _paired_detail(self, doc_ids: list[str]) -> list[str]:
        if not doc_ids:
            return []
        rows = self.c.execute("SELECT paired_doc FROM company_docs WHERE doc_id = ANY(%s) AND paired_doc IS NOT NULL", (doc_ids,)).fetchall()
        return [x[0] for x in rows]

    def _related_tier1(self, doc_id: str) -> list[str]:
        rows = self.c.execute("""SELECT DISTINCT unnest(c.related) FROM doc_chunks c WHERE c.doc_id=%s""", (doc_id,)).fetchall()
        ids = [x[0] for x in rows]
        if not ids:
            return []
        ok = self.c.execute("SELECT doc_id FROM company_docs WHERE doc_id = ANY(%s) AND tier=1", (ids,)).fetchall()
        return [x[0] for x in ok]

    # ------------------------------------------------------------------ 도구 2
    def write_question(self, kind: str, topic: str | None = None, doc_ids: list[str] | None = None,
                       focus: str | None = None, difficulty: str | None = None) -> dict:
        """질문이 나가기까지의 시간(검색·생성·점검)을 문항마다 기록한다(IV-N01). 목표 값은 실측 뒤 정한다."""
        t0 = time.time()
        res = self._write_question(kind, topic, doc_ids, focus, difficulty)
        if res.get("ok") and res.get("question_id"):
            t = self.run.by_qid(res["question_id"])
            if t is not None:
                llm_ms = self.c.execute("SELECT coalesce(sum(latency_ms),0) FROM interview_llm_call WHERE session_id=%s AND item=%s",
                                        (self.run.session_id, t.item)).fetchone()[0]
                t.meta["timing"] = {"search_ms": getattr(self, "_search_ms", 0), "write_ms": int((time.time() - t0) * 1000),
                                    "llm_ms": int(llm_ms)}
                self._save(t)
        self._search_ms = 0
        return res

    def _write_question(self, kind: str, topic: str | None = None, doc_ids: list[str] | None = None,
                       focus: str | None = None, difficulty: str | None = None) -> dict:
        r, s = self.run, self.cfg
        if kind not in KINDS:
            return rej("bad_kind", r)
        if any(t.asked and not t.scored for t in r.turns) or any(not t.asked and not t.scored for t in r.turns):
            return rej("unanswered_question", r)
        if len(r.counted()) >= s["total_items"] and kind != "supp":
            return rej("item_limit", r)
        if kind != "supp" and r.tech_count() >= s["tech_items"]:
            return rej("tech_limit", r)
        if difficulty is not None and difficulty not in scoring.BANDS:
            return rej("bad_difficulty", r)
        last = r.last_scored()
        need_supp = last is not None and last.meta.get("need_supp") and not last.meta.get("supp_done")
        if kind == "supp":
            if not need_supp:
                return rej("supp_not_needed", r)
            return self._make_supp(last)
        if need_supp:
            return rej("supp_required", r)
        exp = r.expected
        if kind == "main":
            self._roll_if_exhausted()
            if topic is None and not doc_ids:
                return rej("topic_required", r)
            if exp and exp["action"] in ("tail", "retry") and r.cur_topic and r.cur_topic not in r.closed_topics:
                return rej("must_continue_topic", r)
            tp = topic or (r.cands.get(doc_ids[0], {}).get("topic") if doc_ids else None)
            if tp in r.used_topics:
                return rej("topic_used", r)
            if tp in r.closed_topics:
                return rej("topic_closed", r)
            if tp not in r.topic_order:
                return rej("topic_not_candidate", r)
            return self._make_main(tp, doc_ids, focus, difficulty)
        # retry / tail*
        if last is None or r.cur_topic is None:
            return rej("no_topic_to_continue", r)
        if last.status in ("silent", "no_stt") or not last.evaluated:
            return rej("prev_unanswered", r)
        if kind == "retry":
            if r.cur_topic in r.retried_topics:
                return rej("retry_limit", r)
            if not exp or exp["action"] != "retry":
                return rej("retry_not_allowed", r)
            if difficulty and difficulty != exp["band"]:
                return rej("difficulty_mismatch", r)
            return self._make_retry(last, doc_ids, difficulty)
        depth_want = 1 if kind == "tail1" else 2
        if not exp or exp["action"] != "tail" or depth_want != min(last.depth + 1, 2) or last.depth >= s["max_tail_depth"]:
            if last.depth >= s["max_tail_depth"]:
                return rej("depth_limit", r)
            if last.score is not None and (last.score < s["pass_score"] or (last.ce is not None and last.ce < s["ce_min"])):
                return rej("tail_criteria_not_met", r)
            return rej("tail_kind_mismatch", r)
        if any(t.kind == kind and t.topic == r.cur_topic for t in r.turns):
            return rej("tail_duplicate", r)
        return self._make_tail(last, kind, doc_ids)

    # --- 본 질문
    def _make_main(self, topic: str, doc_ids: list[str] | None, focus: str | None, difficulty: str | None) -> dict:
        r = self.run
        sel = doc_ids or [d for d, v in r.cands.items() if v["topic"] == topic][:1]
        if doc_ids and any(d not in r.cands or r.cands[d]["topic"] != topic for d in doc_ids):
            return rej("doc_not_candidate", r)
        band = (r.expected or {}).get("band") or r.band_now
        if difficulty and difficulty != band:
            return rej("difficulty_mismatch", r)
        item = self._alloc()
        t = Turn(item=item, kind="main", track="tech", qid=uuid.uuid4().hex[:12], topic=topic, depth=0, band=band, min_tier=3,
                 doc_ids=sel)
        if not sel:  # FR-80: 메타 필터 결과 0개 → 주제 개요 기본 질문
            t.fallback = True
            t.question = self._overview_question()
            t.checks = {"path": "basic", "fallback": "overview"}
        else:
            chunks = self._chunks(sel)
            ev = "\n\n".join(f"[{c['heading']}]\n{c['text']}" for c in chunks[:self.cfg["evidence_chunks"]["main"]])
            prompt = P.render(P.MAIN, job=self.ctx["job"], level=self.ctx["level"], band=band,
                              evidence=P.data("evidence", ev), experience=P.data("experience", self.ctx["experience_text"](r)),
                              asked=self._asked(), jd_list=self.ctx["jd_list"], used_jdcs=", ".join(r.used_jdcs) or "(없음)")
            try:
                out = self._llm("q_main", prompt, 3, item, forbid=[], meta={"doc_ids": sel, "n": item})
                q = out["question"].strip()
                sit = self._fit_card(out.get("situation") or "", 3, item)
                sit_masked = bool(sit and find_forbidden(sit, self._basic_forbid()))         # 11-23: 본 질문 상황 카드도 금지어를 가린다(IV-42)
                if sit_masked:
                    sit = checks.mask_forbidden(sit, self._basic_forbid())
                t.situation, t.jdc_id = sit, (out.get("jdc_id") or None)
                q, t.checks = checks.finalize_basic(q, limit=self.cfg["q_max_chars"], forbid=self._basic_forbid(),
                                                    shorten=self._shortener(3, item))
                if sit_masked:
                    t.checks["card_forbid_masked"] = True
                def regen() -> str | None:
                    hint = ("\n\n[주의] 아래 질문들과 겹치지 않게, 같은 상황이라도 다른 각도(다른 판단·다른 제약)로 쓰세요.\n"
                            + self._asked())
                    o = self._llm("q_main", prompt + hint, 3, item, meta={"doc_ids": sel, "n": item, "regen": True})
                    return (o.get("question") or "").strip()
                q, dd = self._dedupe(q, 3, item, regen, forbid=self._basic_forbid())   # 본 질문의 금지어 목록은 finalize_basic 과 같은 값
                t.checks["dedup"] = dd
                t.question = q
                t.evidence = self._ev_rows(sel, "primary")
            except router.AuthError:
                raise
            except Exception as e:  # noqa: BLE001  질문 생성 실패 → 개요 기본 질문(LG 대체 경로)
                t.fallback, t.checks = True, {"path": "basic", "fallback": "overview", "error": f"{type(e).__name__}: {str(e)[:200]}"}
                t.question = self._overview_question()
        r.turns.append(t)
        self._save(t)
        r.used_topics.append(topic)
        r.cur_topic = topic
        r.expected = None
        for d in sel:
            r.used_events.append(event_key(d))
        if t.jdc_id:
            r.used_jdcs.append(t.jdc_id)
        return self._qview(t)

    def _tail_card(self, text: str, forbid: list[str], hid: set[str], tier: int, item: int) -> tuple[str | None, dict]:
        """꼬리 상황 카드: 점검(금지어·출처 표현·정답 암시·사내 수치) → 걸리면 이유를 알려 1회 고쳐 쓰기(계정주 11-19, FR-53 과 같이 1회)
        → 200자 맞추기 → 다시 점검. 그래도 걸리면 카드만 빼고 질문은 그대로 낸다."""
        card, chk = checks.card_checks(text, forbid=forbid, hidden_numbers=hid)
        masked = chk.get("card_forbid_masked")
        if not card and (chk.get("card") or {}).get("dropped"):
            first = chk["card"]["dropped"]
            fixed = self._rewrite_card(checks.strip_doc_ids(text), first, tier, item)
            card, chk = checks.card_checks(fixed or "", forbid=forbid, hidden_numbers=hid)
            chk["card_fixed"] = {"first": first, "ok": bool(card)}
            masked = masked or chk.get("card_forbid_masked")
        if not card:
            chk["card_forbid_masked"] = masked
            return None, chk
        fitted = self._fit_card(card, tier, item)
        card, chk2 = checks.card_checks(fitted, forbid=forbid, hidden_numbers=hid)
        chk2["card_forbid_masked"] = masked or chk2.get("card_forbid_masked")
        if "card_fixed" in chk:
            chk2["card_fixed"] = chk["card_fixed"]
        return card, chk2

    def _rewrite_card(self, card: str, bad: list[str], tier: int, item: int) -> str | None:
        try:
            out = self._llm("q_card_rewrite", P.render(P.CARD_REWRITE, card=card, reasons=checks.explain(bad),
                                                       limit=str(self.cfg["card_max_chars"])), tier, item, meta={"n": item})
            return str(out.get("situation") or "").strip() or None
        except router.AuthError:
            raise
        except Exception:  # noqa: BLE001  고쳐 쓰기 실패: 카드 없이 질문만
            return None

    def _undangle(self, q: str, chk: dict, ans: str, forbid: list[str], hid: set[str], tier: int, item: int) -> str:
        """카드가 없는데 질문이 '이 상황'을 가리키면 카드 없이 읽히게 맞춘다(계정주 11-19).
        고쳐 쓰기를 아직 안 썼으면 1회 고쳐 쓰기(FR-53 수정 1회) → 이미 썼으면 맨 앞 '이 상황에서'만 코드로 지움 → 그래도 남으면 안전 틀."""
        if not checks.refers_to_card(q):
            return q
        info: dict = {"from": q}
        new = None
        if not chk.get("fixed"):
            fixed = self._rewrite(q, ["dangling_situation"], tier, item)
            chk["fixed"] = True
            if fixed:
                cand = checks.strip_doc_ids(checks.mask_forbidden(fixed, forbid))
                if not checks.refers_to_card(cand) and not checks.code_checks(cand, answer=ans, based_on=None, hidden_numbers=hid) \
                        and len(cand) <= self.cfg["q_max_chars"]:
                    new, info["how"] = cand, "rewrite"
        if new is None:
            cand = checks.strip_lead_situation(q)
            if cand and not checks.refers_to_card(cand) and not checks.code_checks(cand, answer=ans, based_on=None, hidden_numbers=hid):
                new, info["how"] = cand, "strip"
        if new is None:
            new, info["how"] = checks.safe_frame(ans, self.cfg["q_max_chars"]), "safe_frame"
            chk["safe_frame"] = True
        chk["undangle"] = info
        return checks.mask_forbidden(new, forbid)

    def _fit_card(self, text: str, tier: int, item: int) -> str:
        """상황 카드는 200자 이내(IV-12). 넘으면 같은 경로 모델로 1회 줄이고, 그래도 넘으면 문장 끝에서 자른다."""
        lim = self.cfg["card_max_chars"]
        s = checks.strip_doc_ids(text).strip()
        if len(s) > lim:
            short = self._shortener(tier, item)(s, lim)
            if short:
                s = checks.strip_doc_ids(short).strip()
        if len(s) > lim:
            cut = s[:lim]
            ends = [m.end() for m in re.finditer(r"[.다요]\s", cut + " ")]
            s = cut[:ends[-1]].strip() if ends else cut
        return s

    # ------------------------------------------------------------------ 주제 한 바퀴와 겹침 검사 (계정주 11-16)
    OVERVIEW = ["이 주제와 관련해 가장 어려웠던 기술 문제와 해결 과정을 말씀해 주세요.",
                "이 주제에서 설계 선택을 하나 고른다면 어떤 기준으로 결정하셨는지 사례와 함께 말씀해 주세요.",
                "이 주제와 관련해 장애나 오류를 겪었다면 원인을 어떻게 좁혔는지 설명해 주세요.",
                "이 주제에서 성능이나 안정성을 개선해 본 경험이 있다면 무엇을 측정하고 바꾸셨는지 말씀해 주세요."]

    def _roll_if_exhausted(self) -> bool:
        """주제를 한 바퀴 다 썼으면 다음 바퀴를 연다. 같은 주제를 다시 쓰되 이미 쓴 사건(문서)은 피한다(used_events 유지).
        IV-10 의 '같은 주제를 두 번 쓰지 않는다'는 계정주 결정(11-16)으로 '질문이 겹치지만 않으면 된다'로 바뀌었다."""
        r = self.run
        if r.topic_order and all(t in r.used_topics or t in r.closed_topics for t in r.topic_order):
            r.used_topics, r.closed_topics, r.retried_topics = [], [], []
            r.round_no += 1
            return True
        return False

    def roll_round(self) -> bool:
        return self._roll_if_exhausted()

    def _overlap_prev(self, q: str, skip_item: int | None = None) -> float:
        """앞서 낸 기술 질문과의 3글자 겹침(작은 쪽 기준 포함 비율)의 최댓값."""
        g = lambda x: {x[i:i + 3] for i in range(max(len(x) - 2, 0))}  # noqa: E731
        A = g(re.sub(r"\s+", "", q))
        best = 0.0
        for t in self.run.turns:
            if t.track != "tech" or t.kind == "supp" or t.item == skip_item or not t.question:
                continue
            B = g(re.sub(r"\s+", "", t.question))
            if A and B:
                best = max(best, len(A & B) / min(len(A), len(B)))
        return best

    def _dedupe_check(self, cand: str, forbid: list[str], tail: dict | None) -> tuple[str | None, dict]:
        """겹침 때문에 새로 쓴 글도 원래 질문이 지난 점검을 똑같이 지난다(IV-42, FR-53, R4).
        본 질문: 문서 ID 지움 → 금지어 가림 → 글자 수(finalize_basic 과 같다).
        꼬리: 여기에 코드 점검(출처 표현·정답 암시·자리표시·한자·예/아니오·사내 수치)을 더한다(finalize_tail ⑤와 같다).
        걸리면 None: 그 후보는 버리고 이미 점검을 통과한 질문을 그대로 쓴다."""
        out: dict = {}
        c = checks.strip_doc_ids(cand).strip()
        if find_forbidden(c, forbid):
            c = checks.mask_forbidden(c, forbid)
            out["forbid_masked"] = True
        if len(c) > self.cfg["q_max_chars"]:
            out["too_long"] = True
            return None, out
        if tail is not None:
            bad = checks.code_checks(c, answer=tail["ans"], based_on=None, hidden_numbers=tail["hid"])
            if bad:
                out["code_flags"] = bad
                return None, out
        return c, out

    def _dedupe(self, q: str, tier: int, item: int, regen=None, *, forbid: list[str] | None = None,
                tail: dict | None = None, rewrite_used: bool = False) -> tuple[str, dict]:
        """앞 질문과 겹치면 '새 각도로' 1회 다시 만들고, 그래도 겹치면 고쳐 써서 내보낸다(IV-41, 계정주 11-16).
        새로 쓴 글은 _dedupe_check 를 지나야 쓴다. 점검에 걸리면 버리고 앞 질문(이미 점검 통과)을 그대로 둔다.
        rewrite_used: 이 질문이 점검에서 이미 한 번 고쳐 쓰였으면(FR-53 수정 최대 1회) 겹침 때문에 다시 고쳐 쓰지 않는다.
        고쳐 쓰기를 부르면 info['rewrote'] = True 로 알린다(부른 쪽이 그 뒤 또 고쳐 쓰지 않게)."""
        thr = self.cfg["dup_overlap"]
        forbid = forbid or []
        info = {"overlap": round(self._overlap_prev(q, item), 2), "attempts": 0, "resolved": None}
        if info["overlap"] < thr:
            return q, info
        for step in ("regen", "rewrite"):
            cand = None
            if step == "rewrite" and rewrite_used:
                info["rewrite_skipped"] = "fr53_already_fixed"
                continue
            try:
                if step == "regen" and regen:
                    cand = regen()
                elif step == "rewrite":
                    cand = self._rewrite(q, ["이미 한 질문과 겹침. 같은 상황이라도 다른 각도로"], tier, item)
            except router.AuthError:
                raise
            except Exception:  # noqa: BLE001
                cand = None
            if step == "regen" and not regen:
                continue
            if step == "rewrite":
                info["rewrote"] = True
            info["attempts"] += 1
            if cand:
                cand, cc = self._dedupe_check(cand, forbid, tail)
                if cc:
                    info.setdefault("checks", {})[step] = cc
                if cand:
                    q = cand
                    if self._overlap_prev(cand, item) < thr:
                        info["resolved"] = step
                        info["overlap_after"] = round(self._overlap_prev(cand, item), 2)
                        return q, info
        info["resolved"] = False
        info["overlap_after"] = round(self._overlap_prev(q, item), 2)
        return q, info

    def _overview_question(self) -> str:
        """주제 개요 기본 질문(FR-80). 앞 질문과 겹치지 않는 변형을 고른다."""
        thr = self.cfg["dup_overlap"]
        for v in self.OVERVIEW:
            if self._overlap_prev(v) < thr:
                return v
        return self.OVERVIEW[-1]

    def _asked(self) -> str:
        qs = [t.question for t in self.run.turns if t.track == "tech" and t.kind != "supp"]
        return "\n".join(f"- {q}" for q in qs) or "(없음)"

    def _alloc(self) -> int:
        n = self.run.next_item
        self.run.next_item += 1
        return n

    def _ev_rows(self, doc_ids: list[str], role: str) -> list[dict]:
        rows = []
        for d in doc_ids:
            info = self.run.cands.get(d, {})
            for cid in info.get("chunk_ids", []):
                rows.append({"chunk_id": cid, "role": role, "rrf_rank": info.get("rank"), "filter_ok": True})
        return rows

    def _shortener(self, tier: int, item: int):
        def fn(q: str, limit: int) -> str | None:
            try:
                return self._llm("q_shorten", P.render(P.SHORTEN, question=q, limit=str(limit)), tier, item)["question"].strip()
            except router.AuthError:
                raise
            except Exception:  # noqa: BLE001
                return None
        return fn

    # --- 재질문
    def _make_retry(self, last: Turn, doc_ids: list[str] | None, difficulty: str | None) -> dict:
        r = self.run
        exp = r.expected
        item = self._alloc()
        low = last.score is not None and last.score < self.cfg["fail_score"]
        t = Turn(item=item, kind="retry", track="tech", qid=uuid.uuid4().hex[:12], topic=last.topic, depth=0,
                 band=exp["band"], min_tier=3, retry_of=last.item, jdc_id=last.jdc_id)
        if low:   # 같은 주제의 새 문서
            hits = search(self.c, r.application_id, self.ctx["main_query"](r),
                          Filters(tiers=[3], stage="2차", dept=self.ctx["dept"], topic=last.topic, exclude_prefixes=["PUB-"],
                                  exclude_doc_ids=[d for e in r.used_events for d in (e, e + "-P")]), self.cfg["search_k"]["retry"])
            t.doc_ids = [h.doc_id for h in hits] or list(last.doc_ids)
            for h in hits:                            # 11-24: 같은 문서는 먼저 나온(순위가 높은) 것을 남긴다
                if h.doc_id in r.cands and r.cands[h.doc_id].get("rank", 10 ** 9) <= h.rrf_rank:
                    continue
                r.cands[h.doc_id] = {"topic": h.topic, "rank": h.rrf_rank, "chunk_ids": [h.chunk_id]}
            reason, method = "답변 점수가 낮음", "앞 질문과 다른 각도의 문서 상황으로, 더 쉽게 한 가지만 묻는 질문을 쓰세요."
        else:     # 관련성 낮음: 같은 문서, 범위를 좁혀
            t.doc_ids = list(last.doc_ids)
            reason, method = "답변이 질문과 어긋남", "같은 상황에서 묻는 범위를 한 가지로 좁혀 다시 묻는 질문을 쓰세요."
        t.evidence = self._ev_rows(t.doc_ids, "primary") or last.evidence
        chunks = self._chunks(t.doc_ids)
        ev = "\n\n".join(f"[{c['heading']}]\n{c['text']}" for c in chunks[:self.cfg["evidence_chunks"]["main"]])
        try:
            out = self._llm("q_retry", P.render(P.RETRY, reason=reason, question=last.question,
                                                answer=P.data("answer", self._masked(last.answer or "")[:self.cfg["answer_chars"]["chain"]]),
                                                evidence=P.data("evidence", ev), method=method), 3, item,
                            meta={"doc_ids": t.doc_ids, "n": item})
            sit = checks.strip_doc_ids(out.get("situation") or "")[:self.cfg["card_max_chars"]] or None
            sit_masked = bool(sit and find_forbidden(sit, self._basic_forbid()))             # 11-23: 재질문 상황 카드도 금지어를 가린다
            t.situation = checks.mask_forbidden(sit, self._basic_forbid()) if sit_masked else sit
            t.question, t.checks = checks.finalize_basic(out["question"].strip(), limit=self.cfg["q_max_chars"], forbid=self._basic_forbid(),
                                                         shorten=self._shortener(3, item))
            if sit_masked:
                t.checks["card_forbid_masked"] = True
        except router.AuthError:
            raise
        except Exception as e:  # noqa: BLE001
            t.fallback, t.checks = True, {"fallback": "retry_frame", "error": f"{type(e).__name__}: {str(e)[:200]}"}
            t.question = "방금 답변에서 핵심 한 가지를 골라 그 근거를 구체적으로 설명해 주세요."
        t.meta["retry_reason"] = "low_score" if low else "low_relevance"
        r.turns.append(t)
        self._save(t)
        r.retried_topics.append(last.topic or "")
        r.expected = None
        for d in t.doc_ids:
            r.used_events.append(event_key(d))
        return self._qview(t)

    # --- 꼬리 (tier 2·1, 사내 모델만. R4)
    def _make_tail(self, last: Turn, kind: str, doc_ids: list[str] | None) -> dict:
        r = self.run
        depth = 1 if kind == "tail1" else 2
        sel = doc_ids or [d for d in r.cands][:self.cfg["search_k"]["tail"]]
        if not sel:
            return self._tail_fallback(last, kind, depth)
        if doc_ids and any(d not in r.cands for d in doc_ids):
            return rej("doc_not_candidate", r)
        item = self._alloc()
        tier = TIER_OF[kind]
        top = sel[0]
        sit = self._chunks([top], visibility=["situation"])                 # 생성 근거: 1위 문서의 상황 섹션만(IV-40)
        forbid = self._forbid_for([c["chunk_id"] for c in self._chunks(sel)])
        t = Turn(item=item, kind=kind, track="tech", qid=uuid.uuid4().hex[:12], topic=r.cur_topic, depth=depth,
                 band=(r.expected or {}).get("band") or r.band_now, min_tier=tier, doc_ids=sel, jdc_id=last.jdc_id,
                 evidence=self._ev_rows(sel, "primary"))
        ev = "\n\n".join(f"[{c['heading']}]\n{c['text']}" for c in sit[:self.cfg["evidence_chunks"]["tail_situation"]]) or "(상황 섹션 없음)"
        prompt = P.render(P.TAIL, depth_desc=f"꼬리 {depth}", chain=P.data("chain", self._masked(self._chain(r.cur_topic))),
                          evidence=P.data("evidence", ev), card_limit=str(self.cfg["card_max_chars"]))
        hid = checks.hidden_numbers([c["text"] for c in self._chunks(sel, ["hidden"])])
        ans = last.answer or ""
        try:
            out = self._llm("q_tail", prompt, tier, item, meta={"doc_ids": sel, "n": item})
            card, cchk = self._tail_card(out.get("situation") or "", forbid, hid, tier, item)   # 꼬리 상황 카드(계정주 11-19)
            q, chk = checks.finalize_tail(
                out["question"].strip(), answer=ans, based_on=out.get("based_on"), premise=out.get("premise"),
                forbid=forbid, hid_nums=hid, shorten=self._shortener(tier, item),
                rewrite=lambda q0, bad: self._rewrite(q0, bad, tier, item), card=card)
            q, dd = self._dedupe(q, tier, item, None, forbid=forbid, tail={"ans": ans, "hid": hid},
                                 rewrite_used=bool(chk.get("fixed")))                 # FR-53: 이미 고쳐 쓴 질문은 겹침 때문에 다시 고쳐 쓰지 않는다
            chk["dedup"] = dd
            if dd.get("rewrote"):
                chk["fixed"] = True                                         # 겹침 고쳐 쓰기도 수정 1회로 센다(뒤의 _undangle 이 또 고쳐 쓰지 않게)
            if chk.get("safe_frame") and card:                              # 안전 틀은 답변만 묻는다: 카드를 붙이지 않는다
                cchk["card"] = {"dropped": ["safe_frame"]}
                card = None
            if not card:                                                    # 카드 없이도 질문이 읽히게(계정주 11-19)
                q = self._undangle(q, chk, ans, forbid, hid, tier, item)
            chk.update(cchk)
            t.question, t.checks, t.situation = q, chk, card
        except router.AuthError:
            raise
        except Exception as e:  # noqa: BLE001
            return self._tail_fallback(last, kind, depth, err=f"{type(e).__name__}: {str(e)[:200]}")
        t.meta["forbid_n"] = len(forbid)
        fz = (r.cands.get(sel[0]) or {}).get("fusion")
        if fz is not None:                                                  # RAG-Fusion 기록(RAG-20: 개념 수). 꺼져 있으면 키가 없다
            t.meta["fusion"] = {k: v for k, v in fz.items() if k != "sources"}
            t.meta["fusion"]["sources"] = {d: (r.cands.get(d) or {}).get("fusion", {}).get("sources") for d in sel}
        r.turns.append(t)
        self._save(t)
        r.expected = None
        r.cands = {}
        return self._qview(t)

    def _rewrite(self, q: str, bad: list[str], tier: int, item: int) -> str | None:
        try:
            return self._llm("q_rewrite", P.render(P.REWRITE, question=q, reasons=checks.explain(bad),
                                                   limit=str(self.cfg["q_max_chars"])), tier, item,
                             meta={"n": item + len(q)})["question"].strip()
        except router.AuthError:
            raise
        except Exception:  # noqa: BLE001
            return None

    def _tail_fallback(self, last: Turn, kind: str, depth: int, err: str | None = None) -> dict:
        """질문 생성 실패: 답변 인용 안전 틀 질문(판단 근거와 확인 방법만 묻는다)."""
        r = self.run
        item = self._alloc()
        t = Turn(item=item, kind=kind, track="tech", qid=uuid.uuid4().hex[:12], topic=r.cur_topic, depth=depth,
                 band=(r.expected or {}).get("band") or r.band_now, min_tier=TIER_OF[kind], doc_ids=list(r.cands)[:1],
                 jdc_id=last.jdc_id, fallback=True, checks={"path": "tail", "safe_frame": True, "error": err})
        t.question = checks.safe_frame(last.answer or "", self.cfg["q_max_chars"])
        t.evidence = self._ev_rows(t.doc_ids, "primary")
        r.turns.append(t)
        self._save(t)
        r.expected = None
        return self._qview(t)

    # --- 보충 질문(IV-56 ②): 10문항에 세지 않고 B·D 를 이어받는다
    def _make_supp(self, orig: Turn) -> dict:
        r = self.run
        item = self._alloc()
        t = Turn(item=item, kind="supp", track="tech", qid=uuid.uuid4().hex[:12], topic=orig.topic, depth=orig.depth,
                 band=orig.band, min_tier=orig.min_tier, supp_of=orig.item, doc_ids=list(orig.doc_ids), jdc_id=orig.jdc_id)
        try:
            out = self._llm("q_supp", P.render(P.SUPP, question=orig.question,
                                              answer=P.data("answer", self._masked(orig.answer or "")[:self.cfg["answer_chars"]["chain"]])),
                            orig.min_tier, item)
            t.question = checks.strip_doc_ids(out["question"].strip())[:self.cfg["q_max_chars"]]
        except router.AuthError:
            raise
        except Exception:  # noqa: BLE001
            t.question = checks.safe_frame(orig.answer or "", self.cfg["q_max_chars"])
            t.fallback = True
        t.checks = {"path": "supp"}
        if not t.fallback and find_forbidden(t.question, self._basic_forbid()):         # 11-23: 보충 질문도 금지어를 가린다(IV-42)
            t.question = checks.mask_forbidden(t.question, self._basic_forbid())
            t.checks["forbid_masked"] = True
        r.turns.append(t)
        self._save(t)
        return self._qview(t)

    def _qview(self, t: Turn) -> dict:
        """에이전트·화면이 받는 값. 근거 문서 본문은 없다. 문서 ID·주제는 에이전트에게만 허용(지원자 화면은 별도 뷰)."""
        return {"ok": True, "question_id": t.qid, "kind": t.kind, "topic": t.topic, "depth": t.depth,
                "question": t.question, "situation": t.situation, "doc_ids": t.doc_ids, "fallback": t.fallback}

    # ------------------------------------------------------------------ 도구 3
    def ask_candidate(self, question_id: str) -> dict:
        r = self.run
        t = r.by_qid(question_id)
        if t is None or t.scored or t.asked:
            return rej("not_askable", r)
        pend = [x for x in r.turns if not x.asked and not x.scored]
        if pend and pend[0].qid != question_id:
            return rej("not_askable", r)
        t.asked = True
        res = self.answer_fn({"item": t.item, "kind": t.kind, "track": t.track, "question": t.question,
                              "situation": t.situation,
                              # 표시 번호: 이 문항까지의 순번(1·2번은 준비 때 미리 만들어 두므로 만든 수가 아니다). 보충 질문은 번호를 올리지 않는다
                              "counted": len([x for x in r.counted() if x.item <= t.item]) if t.kind != "supp" else None,
                              "tech": t.track == "tech"})
        t.status = res["status"]
        t.answer = res.get("text") or ""
        t.meta.update({"answer_source": res.get("source", "voice"), "answer_input_ms": res.get("input_ms"),
                       "answer_raw": res.get("raw"), "answer_edit_ratio": res.get("edit_ratio")})
        self._save(t)
        return {"ok": True, "status": t.status,
                "answer": self._masked(t.answer)[:self.ctx["answer_chars"]], "question_id": question_id}

    # ------------------------------------------------------------------ 도구 4
    def score_answer(self, question_id: str) -> dict:
        res = self._score_answer(question_id)
        if res.get("ok"):
            res["next"] = self.allowed_next()       # 다음에 허용되는 종류(코드가 정한 것)
        return res

    def _score_answer(self, question_id: str) -> dict:
        r = self.run
        t = r.by_qid(question_id)
        if t is None or not t.asked or t.scored:
            return rej("not_scorable", r)
        if t.kind == "supp":
            return self._score_supp(t)
        if t.track == "nontech":
            return self._score_nontech(t)
        return self._score_tech(t)

    def _no_answer(self, t: Turn) -> bool:
        return t.status in ("silent", "no_stt") or not (t.answer or "").strip()

    def _rubric_text(self) -> tuple[str, str]:
        rb = "\n".join(f"- {k} {n} ({m}점): {d}" for k, n, m, d in RUBRIC_TECH)
        ex = "{" + ", ".join(f'"{k}": <0~{m}>' for k, _, m, _ in RUBRIC_TECH) + "}"
        return rb, ex

    def _eval_evidence(self, t: Turn) -> str:
        docs = t.doc_ids[:self.cfg["eval_docs"]]
        ch = self._chunks(docs)                       # 평가 근거: 1·2위 문서 전체(숨김 포함, IV-40)
        return "\n\n".join(f"[{c['heading']}]\n{c['text']}" for c in ch[:self.cfg["evidence_chunks"]["eval"]]) or "(없음)"

    def _card(self, t: Turn) -> str:
        if not t.jdc_id:
            return "카드 없음"
        row = self.c.execute("""SELECT c.doc_id, c.chunk_text FROM doc_chunks c WHERE c.doc_id LIKE 'CRT-CARD-%%'
                                AND %s = ANY(c.related) LIMIT 1""", (t.jdc_id,)).fetchone()
        t.meta["card_doc"] = row[0] if row else None
        return row[1] if row else "카드 없음"

    def _overlap(self, a: str, prev: str | None) -> float:
        if not prev:
            return 0.0
        g = lambda s: {s[i:i + 3] for i in range(max(len(s) - 2, 0))}  # noqa: E731
        A, B = g(re.sub(r"\s+", "", a)), g(re.sub(r"\s+", "", prev))
        return len(A & B) / len(A) if A else 0.0

    def _score_tech(self, t: Turn) -> dict:
        r, s = self.run, self.cfg
        if self._no_answer(t):
            t.scored, t.evaluated, t.score, t.ce = True, True, 0.0, None   # 무응답은 0점(FR-76)
            t.meta["no_answer"] = True
            self._after_score(t)
            self._save(t)
            return {"ok": True, "score": 0.0, "ce": None, "no_answer": True, "need_supp": False, "near_line": False}
        ans = (t.answer or "")
        prev = next((x.answer for x in reversed(r.turns) if x is not t and x.track == "tech" and x.answer and x.item < t.item
                     and x.topic == t.topic), None)
        # FR-81: (질문, 답변) 순서. 점수에 더하지 않는다. IV-13: 질문은 상황 카드와 합쳐 넘긴다(질문만 넣으면 "이 상황에서"가 비어 관련성이 0.06으로 눌린다)
        t.ce = self.ce_fn((f"{t.situation} " if t.situation else "") + t.question, ans)
        ov = self._overlap(ans, prev)                  # IV-55: 코드가 잰 참고 신호
        full_ans = ans
        if t.meta.get("supp_answer"):
            full_ans = ans + "\n[보충 답변] " + t.meta["supp_answer"]
        rb, ex = self._rubric_text()
        signals = f"질문 관련성 {t.ce if t.ce is not None else '없음'} / 직전 답변과 겹침 {ov:.2f}"
        prompt = P.render(P.EVAL, question=(f"{t.situation} " if t.situation else "") + t.question,
                          chain=P.data("chain", self._masked(self._chain(t.topic, t.item)) if t.min_tier in (1, 2) else "(없음)"),
                          answer=P.data("answer", self._masked(full_ans)[:self.cfg["answer_chars"]["eval"]]), signals=signals,
                          evidence=P.data("evidence", self._eval_evidence(t)), card=self._card(t), rubric=rb, scores_example=ex)
        res, parse_err = None, False
        for attempt, (purpose, tpl) in enumerate([("eval", prompt), ("eval_short", P.render(
                P.EVAL_SHORT, question=t.question, answer=P.data("answer", self._masked(full_ans)[:self.cfg["answer_chars"]["eval"]]), rubric=rb,
                scores_example=ex))]):
            try:
                res = self._validate_eval(self._llm(purpose, tpl, t.min_tier, t.item, meta={"fail": t.meta.get("force_eval_fail")}))
                parse_err = attempt == 1 and False
                t.meta["eval_attempt"] = attempt + 1
                break
            except router.AuthError:
                raise
            except Exception:  # noqa: BLE001
                parse_err = True
                continue
        if res is None:
            if not t.meta.get("supp_done") and not t.meta.get("supp_answer"):
                t.meta["need_supp"] = True                       # IV-56 ②: 보충 질문
                t.scored = True
                t.evaluated = False
                self._save(t, parse_error=True)
                return {"ok": True, "score": None, "ce": t.ce, "need_supp": True, "near_line": False}
            t.scored, t.evaluated, t.score = True, False, 0.0    # IV-56 ③: 미평가(0으로 셈)
            t.meta["unevaluated"] = True
            self._after_score(t)
            self._save(t, parse_error=True)
            return {"ok": True, "score": 0.0, "ce": t.ce, "unevaluated": True, "need_supp": False, "near_line": False}
        scores = res["scores"]
        if ov >= s["repeat_overlap"]:                            # IV-54: 반복 답변은 깊이 항목을 절반으로 상한
            cap = next(m for k, _, m, _ in RUBRIC_TECH if k == "depth") / 2
            if scores["depth"] > cap:
                scores["depth"] = cap
                t.meta["depth_capped"] = True
        total = sum(scores.values())
        t.score, t.scored, t.evaluated = float(total), True, True
        t.meta.update({"eval": res, "overlap": ov})
        t.meta.pop("need_supp", None) if t.meta.get("supp_answer") else None
        self._card_hit(t, res, ans)
        self._after_score(t)
        self._save(t)
        return {"ok": True, "score": t.score, "ce": t.ce, "items": scores, "need_supp": False,
                "near_line": scoring.near_line(t.score)}

    def _validate_eval(self, out: dict) -> dict:
        sc = out["scores"]
        fixed = {}
        for k, _, m, _ in RUBRIC_TECH:
            v = int(round(float(sc[k])))
            fixed[k] = max(0, min(m, v))
        out["scores"] = fixed
        return out

    def _card_hit(self, t: Turn, res: dict, ans: str) -> None:
        """카드 신호는 기록만 한다(N51). 점수·judge 입력에 넣지 않는다."""
        q = (res.get("card_signal_quote") or "").strip()
        if res.get("card_signal_met") and len(q) >= self.cfg["card_quote_min_chars"] and q in ans and t.meta.get("card_doc"):
            t.meta["card_hit"] = {"card_doc": t.meta["card_doc"], "quote": q}

    def _after_score(self, t: Turn) -> None:
        """다음 행동을 코드가 정한다(IV-20). 에이전트는 이 표를 바꿀 수 없다."""
        r, s = self.run, self.cfg
        if t.meta.get("need_supp"):
            return
        items_left = s["total_items"] - len(r.counted())
        base = scoring.next_action(kind=t.kind, depth=t.depth, score=t.score or 0.0,
                                   ce=t.ce if not t.meta.get("no_answer") else None, band=t.band,
                                   topic_retried=(t.topic in r.retried_topics), items_left=items_left)
        if t.meta.get("no_answer") or t.meta.get("unevaluated"):   # 직전 무응답·미평가: 깊이 불가, 다음 주제
            base = {"action": "new_topic", "band": t.band, "reason": "no_answer"}
        can_tail = t.depth < s["max_tail_depth"]
        ok_score = (t.score or 0) >= s["pass_score"] and t.ce is not None and t.ce >= s["ce_min"]
        act = scoring.apply_last_item_rule(base, items_left=items_left, can_tail=can_tail, tail_allowed_by_score=ok_score)
        r.expected = act
        r.band_now = act["band"]
        if act["action"] == "new_topic" and t.topic and t.topic not in r.closed_topics:
            r.closed_topics.append(t.topic)

    def _score_nontech(self, t: Turn) -> dict:
        if self._no_answer(t):
            t.scored, t.evaluated, t.meta["opinion"] = True, True, None
            self._save(t)
            return {"ok": True, "score": None, "opinion": None, "no_answer": True}
        try:
            out = self._llm("nontech_eval", P.render(P.NONTECH_EVAL, question=t.question,
                                                     answer=P.data("answer", self._masked(t.answer or "")[:self.cfg["answer_chars"]["eval"]])), 0, t.item)
            t.meta["opinion"] = out.get("opinion")
        except router.AuthError:
            raise
        except Exception:  # noqa: BLE001
            t.meta["opinion"] = None
        t.scored, t.evaluated = True, True
        self._save(t)
        return {"ok": True, "score": None, "opinion": t.meta["opinion"]}   # FR-75: 점수 NULL, 의견만

    def _score_supp(self, t: Turn) -> dict:
        r = self.run
        orig = next(x for x in r.turns if x.item == t.supp_of)
        t.scored, t.evaluated = True, True
        t.meta["supp_for"] = orig.item
        orig.meta["supp_done"] = True
        orig.meta["supp_answer"] = t.answer or ""
        orig.meta.pop("need_supp", None)
        orig.scored = False                    # 처음 답 + 보충 답으로 원래 문항을 다시 평가한다(IV-56 ②)
        self._save(t)
        return self._score_tech(orig) | {"supp_for": orig.item}

    # ------------------------------------------------------------------ 도구 5·6
    def end_topic(self, reason: str) -> dict:
        r = self.run
        if any(not t.scored for t in r.turns):
            return rej("unanswered_question", r)
        if r.cur_topic and r.cur_topic not in r.closed_topics:
            r.closed_topics.append(r.cur_topic)
        r.expected = {"action": "new_topic", "band": r.band_now, "reason": f"end_topic:{reason}"}
        return {"ok": True, "closed": r.cur_topic}

    def end_interview(self, reason: str) -> dict:
        r, s = self.run, self.cfg
        if any(not t.scored for t in r.turns):
            return rej("unanswered_question", r)
        last = r.last_scored()
        if last is not None and last.meta.get("need_supp") and not last.meta.get("supp_done"):
            return rej("supp_required", r)
        if len(r.counted()) < s["total_items"]:
            return rej("items_remaining", r)
        return {"ok": True, "ended": True, "reason": reason}

    def topics_available(self) -> list[str]:
        r = self.run
        free = [t for t in r.topic_order if t not in r.used_topics and t not in r.closed_topics]
        return free or list(r.topic_order)          # 다 썼으면 다음 바퀴(계정주 11-16)

    def allowed_next(self) -> dict:
        """score_answer 결과에 붙는 안내: 지금 허용되는 질문 종류. 기준 판단은 도구 안의 코드가 이미 했다(IV-A03)."""
        r, s = self.run, self.cfg
        last = r.last_scored()
        if last is not None and last.meta.get("need_supp") and not last.meta.get("supp_done"):
            return {"allowed": ["supp"]}
        if len(r.counted()) >= s["total_items"]:
            return {"allowed": ["end_interview"], "items_left": 0}
        left = {"items_left": s["total_items"] - len(r.counted()), "tech_left": s["tech_items"] - r.tech_count()}
        exp = r.expected
        if not exp or last is None:
            return {"allowed": ["main"], "topics": self.topics_available(), "band": r.band_now, **left}
        if exp["action"] == "tail":
            return {"allowed": ["tail1" if last.depth < 1 else "tail2"], "band": exp["band"], **left}
        if exp["action"] == "retry":
            return {"allowed": ["retry"], "band": exp["band"], **left}
        return {"allowed": ["main"], "topics": self.topics_available(), "band": exp["band"], **left}

    # ------------------------------------------------------------------ 저장 (같은 키로 덮어쓴다, LG-14·IV-A09)
    def _save(self, t: Turn, parse_error: bool = False) -> None:
        r = self.run
        meta = {k: v for k, v in t.meta.items() if k not in ("eval", "answer_raw", "answer_source", "answer_input_ms", "answer_edit_ratio")}
        meta.update({"situation": t.situation, "qid": t.qid, "doc_ids": t.doc_ids, "asked": t.asked, "scored": t.scored,
                     "evaluated": t.evaluated, "score": t.score, "ce": t.ce,
                     "near_line": scoring.near_line(t.score) if t.score is not None else False})
        self.c.execute(
            """INSERT INTO interview_turn(session_id,item,kind,track,topic,band,depth,retry_of,question,answer,answer_status,
                 min_tier,jdc_id,fallback,checks,meta,supp_of,answer_source,answer_raw,answer_input_ms,answer_edit_ratio)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT(session_id,item) DO UPDATE SET question=EXCLUDED.question,answer=EXCLUDED.answer,
                 answer_status=EXCLUDED.answer_status,checks=EXCLUDED.checks,meta=EXCLUDED.meta,fallback=EXCLUDED.fallback,
                 answer_source=EXCLUDED.answer_source,answer_raw=EXCLUDED.answer_raw,answer_input_ms=EXCLUDED.answer_input_ms,
                 answer_edit_ratio=EXCLUDED.answer_edit_ratio""",
            (r.session_id, t.item, t.kind, t.track, t.topic, t.band if t.track == "tech" else None, t.depth if t.track == "tech" else None,
             t.retry_of, t.question, t.answer, t.status, t.min_tier, t.jdc_id, t.fallback, json.dumps(t.checks, ensure_ascii=False),
             json.dumps(meta, ensure_ascii=False, default=str), t.supp_of, t.meta.get("answer_source"), t.meta.get("answer_raw"),
             t.meta.get("answer_input_ms"), t.meta.get("answer_edit_ratio")))
        for ev in t.evidence:
            cid = ev["chunk_id"]
            self.c.execute(
                """INSERT INTO interview_evidence(session_id,item,role,corpus_version,chunk_id,ord,rrf_rank,filter_ok)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (r.session_id, t.item, ev["role"], self.ctx["corpus_version"], cid, 1, ev.get("rrf_rank"), ev.get("filter_ok", True)))
        if t.track == "tech" and t.kind != "supp" and t.scored:
            res = t.meta.get("eval") or {}
            self.c.execute(
                """INSERT INTO interview_eval(session_id,item,scores,total,parse_error,strength,weakness,comment,ce_answer_relevance,
                     card_signal_met,eval_model,eval_prompt_version)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT(session_id,item) DO UPDATE SET scores=EXCLUDED.scores,total=EXCLUDED.total,
                     parse_error=EXCLUDED.parse_error,strength=EXCLUDED.strength,weakness=EXCLUDED.weakness,comment=EXCLUDED.comment,
                     ce_answer_relevance=EXCLUDED.ce_answer_relevance,card_signal_met=EXCLUDED.card_signal_met""",
                (r.session_id, t.item, json.dumps(res.get("scores")) if res else None, t.score if t.evaluated else None, parse_error,
                 json.dumps(res.get("strengths"), ensure_ascii=False) if res else None,
                 json.dumps(res.get("weaknesses"), ensure_ascii=False) if res else None, res.get("comment"), t.ce,
                 bool(res.get("card_signal_met")) if res else None, "eval", P.VERSION))
            hit = t.meta.get("card_hit")
            if hit:
                self.c.execute("""INSERT INTO interview_card_hits(session_id,item,card_doc,quote) VALUES(%s,%s,%s,%s)
                                  ON CONFLICT DO NOTHING""", (r.session_id, t.item, hit["card_doc"], hit["quote"]))
        elif t.track == "nontech":
            pass

    # ------------------------------------------------------------------ 1·2번 (두 판 모두 코드가 진행, FR-71·72)
    def make_nontech(self, n: int) -> Turn:
        r = self.run
        item = self._alloc()
        t = Turn(item=item, kind=f"q{n}", track="nontech", qid=uuid.uuid4().hex[:12], min_tier=0)
        if n == 1:
            ex = self.ctx["check_in_text"]()
            prompt = P.render(P.Q1, job=self.ctx["job"], level=self.ctx["level"], resume=P.data("resume", ex))
            purpose, fb = "q1", "이력서에 적으신 경험 가운데 직접 맡아 결정하신 부분과 그 이유를 말씀해 주세요."
            t.meta["q1_source"] = self.ctx["q1_source"]
        else:
            val = self.ctx["weak_value"]
            prompt = P.render(P.Q2, value=val["value"], indicators=val["indicators"], reason=val["reason"])
            purpose, fb = "q2", "팀에서 맡은 일이 막혔을 때 어떻게 움직이셨는지 구체적인 경험을 들려주세요."
        try:
            out = self._llm(purpose, prompt, 0, item)
            t.question, t.checks = checks.finalize_basic(out["question"].strip(), limit=self.cfg["q_max_chars"], forbid=self._basic_forbid(),
                                                         shorten=self._shortener(0, item))
        except router.AuthError:
            raise
        except Exception:  # noqa: BLE001
            t.question, t.fallback, t.checks = fb, True, {"fallback": "default_question"}
        r.turns.append(t)
        self._save(t)
        return t

    def run_nontech(self, n: int) -> Turn:
        t = self.make_nontech(n)
        self.ask_candidate(t.qid)
        self.score_answer(t.qid)
        return t

"""S1 3번 준비 도구(7-2단계, CT-A01~A05). 규칙판은 이 도구를 정해진 순서로 부르고, 에이전트판은 같은 도구를 에이전트가 고른다. 같은 표·같은 칸에 기록한다(CT-A05).
순서와 상한은 도구와 카운터가 지킨다(R7, 프롬프트로 막지 않는다). 순서가 틀린 호출은 Rejected 로 거절한다(CT-A03):
  HyDE 없이 검색 · 검색 없이 출제 · 검증 없이 배정(검증이 통과해야만 문제가 만들어진다) · critic 2회 · 에디터 2회 · (필수인 critic 을 건너뛴 출제) · 허용표 밖 유형 · 시간(600초)이 지난 뒤의 호출.
에이전트는 알고리즘 이름·약점 태그·품질 수준·문서 ID·검증 오류 코드만 본다. 지원자 코드, 문서 본문, 출제 원문은 보지 못한다."""
from __future__ import annotations

import time

import psycopg

from app.d import vocab as V
from app.s1 import choose, generate as GEN, retrieve as RT, review as RV, session as S
from app.settings import settings


def cfg() -> dict:
    return settings()["coding"]


class Rejected(Exception):
    def __init__(self, code: str, msg: str = ""):
        super().__init__(code)
        self.code, self.msg = code, msg or code


class S1Tools:
    def __init__(self, conn: psycopg.Connection, aid: int, session_id: int, decision: dict, started: float | None = None):
        self.conn, self.aid, self.sid, self.decision = conn, aid, session_id, decision
        self.t0 = started if started is not None else time.time()
        self.budget = RV.LlmBudget(cfg()["s1_llm_cap"])
        self.flags: list[str] = []
        self.trace: dict = {"grade": {k: decision[k] for k in ("avg", "base", "grade", "upgraded")}, "steps": []}
        attempts = conn.execute("SELECT attempt_id, slot FROM coding_attempt WHERE session_id=%s AND slot IN (1,2) ORDER BY slot", (session_id,)).fetchall()
        self.attempt_of = {slot: att for att, slot in attempts}
        self.facts = {slot: RV.attempt_facts(conn, att) for att, slot in attempts}
        self.infos = [{"slot": s, "partial": f.get("partial", 0.0), "type": f["type"]} for s, f in self.facts.items()]
        self.signal_slots = {x["slot"] for x in (decision.get("reason") or {}).get("signals", [])}
        self.summaries: dict[int, dict] = {}
        self.hyde: str | None = None
        self.search_n = 0
        self.sr: dict | None = None
        self.critic_ran = False
        self.critic_waived = False                                                   # 규칙판에서 필수 critic 호출이 실패해 건너뛴 경우
        self.fixes = 0
        self.draft: dict | None = None
        self.ver = None
        self.pick: dict | None = None
        self.docs: list[dict] = []
        self.source_docs: list[str] = []
        self.done: dict | None = None                                                # {problem_id, fallback}

    # ------------------------------------------------------------------ 공통
    def left(self) -> float:
        return cfg()["slot3_wait_seconds"] - (time.time() - self.t0)

    def _log(self, name: str, **kw) -> None:
        self.trace["steps"].append({"step": name, "at": round(time.time() - self.t0, 1), **kw})

    def _guard(self, name: str) -> None:
        if self.done:
            raise Rejected("ALREADY_DONE", "이미 문제가 정해졌습니다")
        if self.left() <= 0 and name != "use_fallback":
            raise Rejected("TIMEOUT_600", "3번 준비 시간(600초)이 지났습니다. use_fallback 만 부를 수 있습니다")

    def _wrong_needed(self) -> list[str]:
        return sorted({x["type"] for x in self.infos if x["partial"] < 100.0 and x["slot"] not in self.signal_slots})

    def critic_state(self) -> tuple[bool, str]:
        top = self.sr["top_types"] if self.sr else []
        return choose.critic_needed(self.infos, self.signal_slots, top)

    # ------------------------------------------------------------------ 도구
    def review_code(self, slot: int) -> dict:
        self._guard("review_code")
        if slot not in self.attempt_of:
            raise Rejected("NO_SLOT", "1 또는 2 만 리뷰할 수 있습니다")
        if slot in self.summaries:
            raise Rejected("ALREADY_REVIEWED")
        try:
            s = RV.review_attempt(self.conn, self.aid, self.attempt_of[slot], self.budget)
        except RV.BudgetExceeded:
            raise Rejected("LLM_CAP", "작업 LLM 호출 상한(6회)에 닿았습니다")
        self.summaries[slot] = s
        self._log("review", slot=slot)
        return {"slot": slot, "algorithms": [V.ALGO_NAME_OF[a] for a in s.get("algorithms", [])], "weak_tags": s.get("weak_tags", []), "quality": s.get("quality"), "failed_groups": s.get("failed_groups", []), "partial": s.get("partial")}

    def make_hyde(self) -> dict:
        self._guard("make_hyde")
        if len(self.summaries) < len(self.attempt_of):
            raise Rejected("REVIEW_FIRST", "1·2번 리뷰를 먼저 하세요")
        if self.hyde is not None:
            raise Rejected("ALREADY_HYDE")
        try:
            self.hyde = RT.make_hyde(self.conn, self.aid, [self.summaries[k] | {"type": self.facts[k]["type"], "slot": k} for k in sorted(self.summaries)], self.budget)
        except RV.BudgetExceeded:
            raise Rejected("LLM_CAP")
        self.trace["hyde_variant"] = "no_product"
        self._log("hyde", chars=len(self.hyde))
        return {"chars": len(self.hyde)}                                             # 가상 설명서 글 자체는 에이전트에게도 보이지 않는다

    def search_units(self, extra: str = "") -> dict:
        self._guard("search_units")
        if self.hyde is None:
            raise Rejected("HYDE_REQUIRED", "검색 전에 make_hyde 를 먼저 불러야 합니다(N38)")
        if self.search_n >= cfg()["search_max"]:
            raise Rejected("SEARCH_CAP", f"검색은 최대 {cfg()['search_max']}번입니다")
        self.search_n += 1
        sums = [self.summaries[k] | {"type": self.facts[k]["type"], "slot": k} for k in sorted(self.summaries)]
        self.sr = RT.search_units(self.conn, self.aid, self.hyde, sums, self._wrong_needed(), extra=(extra or "")[:cfg()["search_extra_max_chars"]])   # 덧붙일 말일 뿐, 질의의 중심은 코드가 정한다
        self.trace["retrieval"] = {"n": self.search_n, "hits": [{"doc_id": h["doc_id"], "chunk_id": h["chunk_id"], "types": h["types"]} for h in self.sr["hits"]], "top_types": self.sr["top_types"], "needed": self._wrong_needed(),
                                   "top10": self.sr["top10"], "queries": self.sr["queries"]}
        self.trace["hyde_text"] = self.hyde
        self._log("search", n=self.search_n, hits=len(self.sr["hits"]))
        need, why = self.critic_state()
        return {"doc_ids": [h["doc_id"] for h in self.sr["hits"]], "types": [V.ALGO_NAME_OF[t] for t in self.sr["top_types"]], "critic_required": need and not self.critic_ran, "critic_reason": why}

    def run_critic(self) -> dict:
        self._guard("run_critic")
        if self.sr is None:
            raise Rejected("SEARCH_REQUIRED")
        if self.critic_ran:
            raise Rejected("CRITIC_TWICE", "critic 은 1회만 실행합니다")
        need, why = self.critic_state()
        if not need:
            raise Rejected("CRITIC_NOT_NEEDED", why)                                  # 규칙이 필요하다고 할 때만 돈다
        wrong = [self.attempt_of[x["slot"]] for x in self.infos if x["partial"] < 100.0 and x["slot"] not in self.signal_slots]
        try:
            self.trace["critic"] = RV.run_critic(self.conn, self.aid, wrong[0], self.budget)
        except RV.BudgetExceeded:
            raise Rejected("LLM_CAP")
        self.critic_ran = True
        self.trace["critic_ran"], self.trace["critic_reason"] = True, why
        self._log("critic")
        return {"kept": self.trace["critic"]["kept"]}

    def allowed_for_write(self) -> list[str]:
        """에이전트가 출제할 수 있는 유형(코드가 고른 후보 집합)."""
        p = choose.pick_type(self.conn, self.aid, self.decision["grade"], self.infos, self.signal_slots, self.sr["top_types"] if self.sr else [], self.critic_ran)
        allowed = S.allowed_types(self.conn, self.decision["grade"])
        used = {x["type"] for x in self.infos}
        if p["docs_used_for_type"]:
            return sorted((set(self.sr["top_types"]) & allowed) - used)
        return sorted(allowed - used) or sorted(allowed)

    def write_problem(self, type_key: str | None = None) -> dict:
        self._guard("write_problem")
        if self.sr is None:
            raise Rejected("SEARCH_REQUIRED", "검색 없이 출제할 수 없습니다")
        need, why = self.critic_state()
        if need and not (self.critic_ran or self.critic_waived):
            raise Rejected("CRITIC_REQUIRED", "규칙상 critic 이 필요합니다(" + why + ")")
        if self.draft is not None:
            raise Rejected("ALREADY_WRITTEN", "출제는 1번입니다. 고치려면 fix_problem")
        options = self.allowed_for_write()
        pick = choose.pick_type(self.conn, self.aid, self.decision["grade"], self.infos, self.signal_slots, self.sr["top_types"], self.critic_ran)
        if type_key is None:
            type_key = pick["type"]
        if type_key not in options:
            raise Rejected("TYPE_NOT_ALLOWED", f"허용표 밖이거나 1·2번과 같은 유형입니다. 고를 수 있는 유형: {options}")
        pick["type"] = type_key
        self.pick = pick
        self.trace["type_choice"] = pick
        if pick.get("unit_code_gap_types"):
            self.flags.append("unit_code_gap:" + ",".join(pick["unit_code_gap_types"]))
        sums = [self.summaries[k] | {"type": self.facts[k]["type"], "slot": k} for k in sorted(self.summaries)]
        self.docs = RT.follow_related(self.conn, self.aid, self.sr, sums, self.hyde or "")
        self.trace["docs_in_prompt"] = [{"doc_id": d["doc_id"], "chunk_id": d["chunk_id"]} for d in self.docs]
        self.source_docs = sorted({d["doc_id"] for d in self.docs} | {h["doc_id"] for h in self.sr["hits"]})
        try:
            self.draft = GEN.write_problem(self.conn, self.aid, self.decision["grade"], type_key, pick["weak_types"], self.docs, self.budget, critic_path=self.critic_ran)
        except RV.BudgetExceeded:
            raise Rejected("LLM_CAP")
        self._log("write", type=type_key, docs=len(self.docs))
        return {"type": V.ALGO_NAME_OF[type_key], "doc_ids": self.source_docs}

    def verify_problem(self) -> dict:
        """검증 통과 = 문제가 만들어져 배정 가능해진다. 통과하지 못하면 문제는 만들어지지 않는다(검증 없이 배정 0건)."""
        self._guard("verify_problem")
        if self.draft is None:
            raise Rejected("WRITE_REQUIRED", "출제 없이 검증할 수 없습니다")
        self.ver = GEN.verify_problem(self.draft)
        self._log("verify", ok=self.ver["ok"], errors=self.ver["errors"][:6], after_fix=self.fixes)
        if self.ver["ok"]:
            pid = GEN.persist(self.conn, self.aid, self.draft, self.ver, self.decision["grade"], self.pick["type"], self.source_docs, self.fixes)
            self.done = {"problem_id": pid, "fallback": False}
            self._log("persist", problem_id=pid)
            return {"ok": True}
        return {"ok": False, "errors": [e.split(":")[0] for e in self.ver["errors"]][:8], "can_fix": self.fixes < 1}

    def fix_problem(self) -> dict:
        self._guard("fix_problem")
        if self.ver is None or self.ver["ok"]:
            raise Rejected("NOTHING_TO_FIX", "검증에 실패한 초안이 있을 때만 고칠 수 있습니다")
        if self.fixes >= 1:
            raise Rejected("EDITOR_TWICE", "에디터는 1회만 실행합니다")
        try:
            self.draft = GEN.fix_problem(self.conn, self.aid, self.draft, self.ver["errors"], self.budget)
        except RV.BudgetExceeded:
            raise Rejected("LLM_CAP")
        self.fixes += 1
        self.ver = None
        self._log("fix")
        return {"fixed": True}

    def use_fallback(self, reason: str = "agent") -> dict:
        if self.done:
            raise Rejected("ALREADY_DONE")
        self.flags.append(f"fallback:{reason}")
        used = {r[0] for r in self.conn.execute("SELECT problem_id FROM coding_attempt WHERE session_id=%s", (self.sid,)).fetchall()}
        pid = GEN.use_fallback(self.conn, self.decision["grade"], used)
        self.done = {"problem_id": pid, "fallback": True}
        self._log("fallback", reason=reason, problem_id=pid)
        return {"problem_id_set": pid is not None}

    # ------------------------------------------------------------------ 결과
    def result(self, path: str) -> dict:
        d = self.done or {"problem_id": None, "fallback": True}
        self.trace.update(path=path, llm_calls=self.budget.used, llm_by_node=self.budget.by_node, elapsed_s=round(time.time() - self.t0, 1))
        self.trace.update(related_doc_ids=self.source_docs, no_doc_evidence=bool(self.sr is not None and not self.sr["hits"]), rewrites=self.fixes,
                          critic_ran=self.critic_ran, summaries=[{k: v for k, v in s.items() if k != "review_id"} for s in self.summaries.values()])
        return {"problem_id": d["problem_id"], "fallback": d["fallback"], "flags": self.flags, "trace": self.trace, "llm_calls": self.budget.used}

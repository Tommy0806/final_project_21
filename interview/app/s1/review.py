"""S1.review_12 · 3번 리뷰 · critic(CT-11·12·18). LLM 은 의견만 쓰고, 줄 번호·어휘·실패 그룹은 코드가 검사하거나 채점 결과에서 정한다.
리뷰·품질 평가는 관리자 화면과 S3 judge 에만 쓰고 환산 점수·등급에는 넣지 않는다(CT-11)."""
from __future__ import annotations

import psycopg
from psycopg.types.json import Jsonb

from app.d import vocab as V
from app.llm import router
from app.prompts import s1 as P
from app.s1 import sanitize as Z

DEFAULT_TAG = V.DEFAULT_WEAK


class LlmBudget:
    """3번 준비의 작업 LLM 호출 상한(코드 리뷰 2 + HyDE 1 + critic 1 + 출제 최대 2 = 6, R7). 상한을 넘는 호출은 도구가 거절한다."""

    def __init__(self, cap: int):
        self.cap, self.used = cap, 0
        self.by_node: dict[str, int] = {}

    def take(self, node: str) -> None:
        if self.used >= self.cap:
            raise BudgetExceeded(node)
        self.used += 1
        self.by_node[node] = self.by_node.get(node, 0) + 1


class BudgetExceeded(RuntimeError):
    pass


def pii_of(conn: psycopg.Connection, aid: int) -> list[str]:
    r = conn.execute("SELECT p.name, p.email, p.phone FROM candidate_pii p JOIN applications a USING(candidate_id) WHERE a.application_id=%s", (aid,)).fetchone()
    return [x for x in (r or ()) if x]


def attempt_facts(conn: psycopg.Connection, attempt_id: int) -> dict:
    """리뷰·판정 입력: 마지막 제출의 코드·언어·부분 점수·그룹별 통과, 문제 유형, 코드 설명."""
    a = conn.execute("""SELECT a.slot, a.problem_id, a.version, p.type FROM coding_attempt a JOIN coding_problem p USING(problem_id, version) WHERE a.attempt_id=%s""", (attempt_id,)).fetchone()
    s = conn.execute("""SELECT language, code, note, group_scores, partial_score, case_verdicts, note_suspect FROM coding_submission WHERE attempt_id=%s ORDER BY submission_id DESC LIMIT 1""", (attempt_id,)).fetchone()
    out = {"slot": a[0], "problem_id": a[1], "version": a[2], "type": a[3], "submitted": s is not None}
    if s:
        gs = s[3] or []
        out.update(language=s[0], code=s[1], note=s[2], note_suspect=bool(s[6]), groups=gs, partial=float(s[4] or 0), verdicts=s[5] or [],
                   failed_groups=[g["group"] for g in gs if g["passed"] < g["total"]], timeout=any(v["verdict"] == "timeout" for v in (s[5] or [])))
    return out


def _clean_output(raw: dict, facts: dict, code_lines: int) -> dict:
    """LLM 출력을 검사한다: 루브릭 항목·줄 번호·어휘는 코드가 맞춘다. 약점 태그는 채점 결과가 있을 때만 남는다."""
    rub = []
    by = {str(x.get("item")): x for x in raw.get("rubric") or [] if isinstance(x, dict)}
    for item in P.RUBRIC:
        x = by.get(item) or {}
        lines = [int(n) for n in (x.get("lines") or []) if isinstance(n, int) and 1 <= n <= code_lines]
        rub.append({"item": item, "opinion": str(x.get("opinion") or "의견 없음")[:300], "lines": lines})
    q = raw.get("quality") or {}
    level = q.get("level") if q.get("level") in ("상", "중", "하") else "중"
    sm = raw.get("summary") or {}
    algos = [a for a in sm.get("algorithms") or [] if a in V.ALGO_KEYS]
    tags = [t for t in sm.get("weak_tags") or [] if t in V.WEAK_TAGS]
    if facts.get("partial", 0) >= 100.0:
        tags = []                                                                  # 약점 태그는 코드와 채점 결과로만 고른다: 만점이면 약점이 없다
    elif facts.get("failed_groups") and not tags:
        tags = [V.ALGO_DEFAULT_TAG.get(facts["type"], DEFAULT_TAG)]               # 실패가 있는데 태그가 비면 유형의 기본 태그
    return {"rubric": rub, "quality": {"level": level, "reason": str(q.get("reason") or "")[:200]},
            "summary": {"algorithms": algos, "weak_tags": tags, "failed_groups": facts.get("failed_groups", []), "partial": facts.get("partial", 0), "timeout": facts.get("timeout", False)},
            "explain_opinion": str(raw.get("explain_opinion") or "")[:300]}


NOTE_EXCLUDED = "(평가 지시로 보이는 문장이 있어 설명을 넣지 않음)"


def explain_for_llm(f: dict) -> str:
    """리뷰·난이도 판정 프롬프트에 넣을 코드 설명. 경고가 붙은 설명은 넣지 않는다(관리자 화면 "판정에서 무시합니다"와 같은 동작, 12-02)."""
    if not f.get("note"):
        return "(작성 안 함)"
    if f.get("note_suspect"):
        return NOTE_EXCLUDED
    return Z.escape_tags(f["note"])


def review_attempt(conn: psycopg.Connection, aid: int, attempt_id: int, budget: LlmBudget) -> dict:
    """한 문항 리뷰(LLM 1회). 제출이 없으면 호출하지 않고 빈 요약을 돌려준다. 돌려주는 값: 요약 dict(+ review_id, warnings)."""
    f = attempt_facts(conn, attempt_id)
    if not f["submitted"]:
        summary = {"algorithms": [], "weak_tags": [], "failed_groups": [1, 2, 3, 4, 5], "partial": 0.0, "timeout": False, "no_submission": True}
        rid = conn.execute("INSERT INTO coding_review(attempt_id,rubric_opinions,summary,quality_eval,explain_opinion,q3_status,prompt_version) VALUES(%s,'[]',%s,%s,NULL,'no_submission',%s) RETURNING review_id",
                           (attempt_id, Jsonb(summary), Jsonb({"level": "하", "reason": "제출 없음"}), P.REVIEW_VERSION)).fetchone()[0]
        return {**summary, "review_id": rid, "quality": "하", "warnings": [], "slot": f["slot"], "type": f["type"]}
    clean, found = Z.clean_code(f["code"], f["language"])
    warnings = Z.suspect_phrases(found + [f.get("note") or ""])
    prompt = P.REVIEW.format(algos=P.ALGO_LIST, tags=P.TAG_LIST, ptype=V.ALGO_NAME_OF.get(f["type"], f["type"]), lang=f["language"], score=f["partial"],
                             groups=", ".join(f"그룹{g['group']} {g['passed']}/{g['total']}" for g in f["groups"]),
                             code=Z.numbered(clean), explain=explain_for_llm(f))
    budget.take("review")
    raw = router.call(conn, 0, None, "s1_review", prompt, 3, pii=pii_of(conn, aid), max_tokens=1500, meta={"slot": f["slot"], "partial": f["partial"], "type": f["type"]}, coding_app=aid, node="review")
    out = _clean_output(raw, f, len(clean.split("\n")))
    rid = conn.execute("INSERT INTO coding_review(attempt_id,rubric_opinions,summary,quality_eval,explain_opinion,q3_status,llm_model,prompt_version) VALUES(%s,%s,%s,%s,%s,'reviewed',%s,%s) RETURNING review_id",
                       (attempt_id, Jsonb(out["rubric"]), Jsonb({**out["summary"], "warnings": warnings}), Jsonb(out["quality"]), out["explain_opinion"], "llm", P.REVIEW_VERSION)).fetchone()[0]
    return {**out["summary"], "review_id": rid, "quality": out["quality"]["level"], "warnings": warnings, "slot": f["slot"], "type": f["type"]}


def run_critic(conn: psycopg.Connection, aid: int, attempt_id: int, budget: LlmBudget) -> dict:
    """critic(CT-18): 코드·채점 결과·기존 리뷰를 다시 검토해 리뷰를 보완한다. 1회만. 인용한 줄 번호와 주장은 코드가 대조하고, 없는 것은 버린다. 문서 근거 없음으로 표시한다."""
    f = attempt_facts(conn, attempt_id)
    prev = conn.execute("SELECT rubric_opinions, summary FROM coding_review WHERE attempt_id=%s ORDER BY review_id DESC LIMIT 1", (attempt_id,)).fetchone()
    clean, _ = Z.clean_code(f["code"], f["language"])
    n_lines = len(clean.split("\n"))
    grading = f"부분 점수 {f['partial']} · " + ", ".join(f"그룹{g['group']} {g['passed']}/{g['total']}" for g in f["groups"]) + (" · 시간 초과 있음" if f["timeout"] else " · 시간 초과 없음")
    prompt = P.CRITIC.format(code=Z.numbered(clean), grading=grading, review=Z.escape_tags(str(prev[0] if prev else "")))
    budget.take("critic")
    raw = router.call(conn, 0, None, "s1_critic", prompt, 3, pii=pii_of(conn, aid), max_tokens=1000, meta={"slot": f["slot"]}, coding_app=aid, node="critic")
    kept, dropped = [], 0
    for x in raw.get("supplement") or []:
        lines = [n for n in (x.get("lines") or []) if isinstance(n, int)]
        claim = str(x.get("claim") or "")
        ref = str(x.get("grading_ref") or "")
        bad_line = any(not 1 <= n <= n_lines for n in lines)                       # 없는 줄 번호 인용 0건
        bad_claim = ("시간 초과" in claim + ref) and not f["timeout"]              # 채점 결과에 없는 주장
        if bad_line or bad_claim or not claim:
            dropped += 1
            continue
        kept.append({"claim": claim[:300], "lines": lines, "grading_ref": ref[:100]})
    conn.execute("INSERT INTO coding_review(attempt_id,rubric_opinions,summary,q3_status,llm_model,prompt_version) VALUES(%s,%s,%s,'critic',%s,%s)",
                 (attempt_id, Jsonb(kept), Jsonb({"critic": True, "no_doc_evidence": True, "dropped": dropped}), "llm", P.CRITIC_VERSION))
    return {"kept": len(kept), "dropped": dropped, "no_doc_evidence": True}

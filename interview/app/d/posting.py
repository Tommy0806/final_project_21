"""D 공고 본문(2.9절): 생성 LLM → 코드 검사 → 검토 LLM. 하나라도 실패하면 게시할 수 없고 사유가 보인다(DOC-94). 담당자가 본문을 고치면 같은 검사를 다시 통과해야 게시된다(DOC-99).
- 차별 표현·금지어·내부 ID·인원·레벨 일치·제품명 가림·길이 500~1800자를 코드가 검사한다. 요건 ID와 내부 문서 ID 는 본문에 나가지 않는다(DOC-96). 공개 전환 전의 새 제품은 '신규 프로젝트'로 가린다(DOC-97).
- 게시할 때 코퍼스 판을 공고에 고정한다(R11, DOC-101). 게시 뒤에는 나누기·묶기·레벨·인원을 바꾸지 못한다(DOC-103)."""
from __future__ import annotations

import re

import psycopg
from psycopg.types.json import Jsonb

from app.d import vocab as V
from app.d.docgen import ID_PREFIX
from app.llm import router
from app.prompts.s0 import data
from app.settings import settings

DISCRIM = re.compile(r"(나이|연령|만\s*\d+\s*세|\d{2}\s*년생|성별|남성|여성|결혼|기혼|미혼|출신|학벌|명문대|국적|외모|용모|사진|종교|군필|병역|미필|젊은|체력|혈액형|가족\s*관계|신장|체중)")
REQ_ID = re.compile(r"HRQ-[A-Z]+-[A-Z0-9]+(-R\d+)?")
MASK = "신규 프로젝트"


class PublishBlocked(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _ctx(conn: psycopg.Connection, code: str) -> dict:
    r = conn.execute("""SELECT p.posting_code,p.job_family,p.topic,p.career_levels,p.run_id,p.status,p.public_title,p.hrq_doc,p.headcount,pr.is_public,pr.name,p.body,p.body_edited
                        FROM job_postings p JOIN products pr ON pr.code=p.topic WHERE p.posting_code=%s""", (code,)).fetchone()
    if not r:
        raise LookupError("공고를 찾을 수 없습니다")
    lv = {l: n for l, n in conn.execute("SELECT level, headcount FROM posting_levels WHERE posting_code=%s", (code,)).fetchall()}
    forbid = sorted({w for (f,) in conn.execute("SELECT forbid FROM doc_chunks c JOIN company_docs d USING(doc_id) WHERE d.run_id=%s", (r[4],)).fetchall() for w in f})
    return {"code": r[0], "dept": r[1], "topic": r[2], "levels": list(r[3]), "run_id": r[4], "status": r[5], "title": r[6], "hrq": r[7], "headcount": r[8], "public": r[9], "product": r[10],
            "body": r[11], "edited": r[12], "level_hc": lv, "forbid": forbid}


def check(ctx: dict, body: str) -> list[str]:
    """코드 검사(DOC-94~97). 이슈 문구 목록(빈 목록 = 통과)."""
    issues: list[str] = []
    cfg = settings()["doc_agent"]["body_chars"]
    n = len(body or "")
    if not cfg["min"] <= n <= cfg["max"]:
        issues.append(f"길이 {n}자가 {cfg['min']}~{cfg['max']}자 밖입니다")
    m = DISCRIM.search(body or "")
    if m:
        issues.append(f"차별 표현이 있습니다: '{m.group(0)}'")
    for w in ctx["forbid"]:
        if w and w in body and not (ctx["public"] and w == ctx["product"]):          # 공개로 전환한 제품의 이름은 금지어에서 뺀다(DOC-97)
            issues.append("금지 낱말이 있습니다")
            break
    if ID_PREFIX.search(body) or REQ_ID.search(body):
        issues.append("내부 ID(요건 ID·문서 ID)가 본문에 나갑니다")
    if not ctx["public"] and ctx["product"] and ctx["product"] in body:
        issues.append("공개 전환 전 제품의 이름이 본문에 있습니다(신규 프로젝트로 가려야 합니다)")
    others = [l for l in V.LEVELS if l not in ctx["levels"] and l in body]
    if others:
        issues.append(f"공고에 없는 레벨이 본문에 있습니다: {', '.join(others)}")
    total = sum(ctx["level_hc"].values()) if ctx["level_hc"] else ctx["headcount"]
    allowed = {total, *ctx["level_hc"].values()}
    for num in re.findall(r"(\d+)\s*명", body or ""):
        if int(num) not in allowed:
            issues.append(f"인원 {num}명이 공고의 인원과 다릅니다")
            break
    return issues


def _generate(conn: psycopg.Connection, ctx: dict, run_id: int) -> str:
    reqs = [r[0] for r in conn.execute("SELECT left(chunk_text, 300) FROM doc_chunks WHERE doc_id=%s AND sec ~ '^s[5-9]' ORDER BY ord", (ctx["hrq"],)).fetchall()]
    prompt = f"""정돌테크 채용 공고 본문을 쓰세요. 지원자에게 보이는 글이므로 존댓말로, 500~1800자로 씁니다.
금지: 나이·성별·학벌·출신·결혼·외모·사진·종교·병역·체력 등 차별 표현, 요건 ID(HRQ-…)와 문서 ID, 고객 이름. 제품이 공개 전이면 '{MASK}'라고만 부르세요.
공고: 직무 {ctx['dept']}, 레벨 {'·'.join(ctx['levels'])}, 인원 {ctx['headcount']}명. 제품: {ctx['product'] if ctx['public'] else MASK}
{data("requirements", chr(10).join(reqs))}
JSON만: {{"body": "..."}}"""
    out = router.call(conn, 0, None, "d_posting", prompt, 3 if settings()["doc_agent"]["llm"] == "external" else 1, max_tokens=3000, meta={}, doc_run=run_id, node="posting")
    return str(out.get("body", "")).strip()


def _review(conn: psycopg.Connection, ctx: dict, body: str, run_id: int) -> dict:
    out = router.call(conn, 0, None, "d_posting_review", f"공고 본문을 검토하세요(모호한 표현·사실과 다른 표현). JSON만: {{\"ok\": true, \"issues\": []}}\n{data('body', body)}", 3 if settings()["doc_agent"]["llm"] == "external" else 1,
                      max_tokens=600, meta={}, doc_run=run_id, node="posting_review")
    return {"ok": bool(out.get("ok")), "issues": [str(i) for i in out.get("issues") or []]}


def verdict(conn: psycopg.Connection, ctx: dict, body: str, run_id: int) -> dict:
    """코드 검사 → 검토 LLM. 코드 검사에서 막히면 검토 LLM 은 부르지 않는다.
    게시를 막는 것은 코드 검사뿐이다. 검토 LLM 의 지적은 참고 의견(review_notes)으로 담당자에게 보이고, 게시는 담당자가 정한다(R1, 계정주 결정 2026-11-18).
    실제 모델의 검토자는 열린 질문에 거의 항상 새 지적을 내고, 비공개 제품을 가리는 표현('신규 프로젝트', DOC-97)도 모호하다고 지적해 게시가 불가능했다."""
    issues = check(ctx, body)
    review = {"ok": None, "issues": []}
    notes: list[str] = []
    if not issues:
        review = _review(conn, ctx, body, run_id)
        if not review["ok"]:
            notes = [f"검토: {i}" for i in review["issues"]] or ["검토 LLM 이 문제를 지적했습니다"]
    return {"status": "ok" if not issues else "blocked", "issues": issues, "review": review["ok"], "review_notes": notes}


def draft(conn: psycopg.Connection, code: str, *, regenerate: bool = False) -> dict:
    """공고 초안(생성 → 검사 → 검토). AI 가 쓴 본문(body_ai)과 현재 본문(body)을 따로 둔다."""
    ctx = _ctx(conn, code)
    if ctx["status"] != "pending_publish":
        raise PublishBlocked("POSTING_PUBLISHED", "게시한 공고의 본문은 다시 만들 수 없습니다")
    body = _generate(conn, ctx, ctx["run_id"])
    v = verdict(conn, ctx, body, ctx["run_id"])
    conn.execute("UPDATE job_postings SET body=%s, body_ai=%s, body_edited=false, body_check=%s WHERE posting_code=%s", (body, body, Jsonb(v), code))
    if v["status"] == "blocked":
        conn.execute("INSERT INTO admin_notifications(kind,body) VALUES('posting_blocked',%s)", (f"공고 본문이 검사에서 막혔습니다({code}): {v['issues'][0]}",))
    else:
        extra = f" 검토 의견 {len(v['review_notes'])}건을 확인해 주세요" if v.get("review_notes") else ""
        conn.execute("INSERT INTO admin_notifications(kind,body) VALUES('posting_draft',%s)", (f"공고 초안이 만들어졌습니다({code}). 확인하고 게시해 주세요.{extra}",))
    return {"posting_code": code, **v, "body": body}


def edit(conn: psycopg.Connection, code: str, body: str, title: str | None = None) -> dict:
    """담당자가 본문을 고친다: 고친 칸을 표시하고 같은 코드 검사와 검토 LLM 을 다시 통과해야 게시된다(DOC-99)."""
    ctx = _ctx(conn, code)
    if ctx["status"] != "pending_publish":
        raise PublishBlocked("POSTING_PUBLISHED", "게시한 공고는 고칠 수 없습니다")
    v = verdict(conn, ctx, body, ctx["run_id"])
    ai = conn.execute("SELECT body_ai FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0]
    conn.execute("UPDATE job_postings SET body=%s, body_edited=%s, body_check=%s, public_title=coalesce(%s, public_title) WHERE posting_code=%s", (body, body != ai, Jsonb(v), title, code))
    return {"posting_code": code, **v}


def publish(conn: psycopg.Connection, code: str, admin_id: int) -> dict:
    """게시. 검사를 통과한 현재 본문만 게시된다(검사 없이 게시되는 경로 0개). 이때 코퍼스 판이 공고에 고정된다(R11)."""
    ctx = _ctx(conn, code)
    if ctx["status"] != "pending_publish":
        raise PublishBlocked("POSTING_PUBLISHED", "이미 게시한 공고입니다")
    chk = conn.execute("SELECT body_check, body FROM job_postings WHERE posting_code=%s", (code,)).fetchone()
    check_ = chk[0] if isinstance(chk[0], dict) else (chk[0] and __import__("json").loads(chk[0]))
    if not chk[1] or not check_ or check_.get("status") != "ok":
        raise PublishBlocked("POSTING_BODY_BLOCKED", "본문 검사를 통과해야 게시할 수 있습니다: " + "; ".join((check_ or {}).get("issues", ["검사 전"])[:2]))
    # 게시 시점에 본문을 한 번 더 검사한다(저장 뒤 코퍼스·제품 공개 상태가 바뀌었을 수 있다). 검토 LLM 호출 없이 코드 검사만.
    issues = check(ctx, chk[1])
    if issues:
        raise PublishBlocked("POSTING_BODY_BLOCKED", "본문 검사를 통과해야 게시할 수 있습니다: " + issues[0])
    ver = conn.execute("SELECT corpus_version FROM corpus_versions WHERE is_active ORDER BY seq DESC LIMIT 1").fetchone()[0]
    try:
        conn.execute("UPDATE job_postings SET status='open', corpus_version=%s, published_at=now(), decided_by=%s WHERE posting_code=%s", (ver, admin_id, code))
    except psycopg.errors.RaiseException as e:
        raise PublishBlocked(str(e).split("\n")[0].strip(), "날짜 순서가 올바르지 않습니다")
    conn.execute("INSERT INTO admin_notifications(kind,body) VALUES('posting_opened',%s)", (f"공고를 게시했습니다({code})",))
    return {"posting_code": code, "corpus_version": ver, "status": "open"}


def change_levels(conn: psycopg.Connection, code: str, levels: dict[str, int]) -> None:
    """게시 전에만 레벨·인원을 바꾼다. 게시 뒤에는 거절한다(DOC-103)."""
    st = conn.execute("SELECT status FROM job_postings WHERE posting_code=%s", (code,)).fetchone()
    if not st or st[0] != "pending_publish":
        raise PublishBlocked("POSTING_PUBLISHED", "게시한 공고는 나누기·레벨·인원을 바꿀 수 없습니다")
    conn.execute("DELETE FROM posting_levels WHERE posting_code=%s", (code,))
    for l, n in levels.items():
        conn.execute("INSERT INTO posting_levels(posting_code,level,headcount) VALUES(%s,%s,%s)", (code, l, n))
    conn.execute("UPDATE job_postings SET career_levels=%s, headcount=%s WHERE posting_code=%s", (list(levels), sum(levels.values()), code))

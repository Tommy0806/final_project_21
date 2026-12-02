"""D 문서 한 건(doc_runs)의 서비스 함수: 올리기, 에이전트 뒤처리, 문서 확인(ADM-022), 인력 요청 저장·검토·거부(ADM-021), 목록 단계(DOC-63).
- 문서 확인 전에는 검색에 실리지 않는다(DOC-56). 확인은 사람이 한다(R1): 자동으로 넘기지 않는다.
- 같은 파일 재투입은 새 실행으로 받되 표시하고, 번역은 다시 쓴다(DOC-24)."""
from __future__ import annotations

import hashlib
import json

import psycopg
from psycopg.types.json import Jsonb

from app.d import corpus_write as CW
from app.d import staffing as ST
from app.d import verify as DV
from app.rag import corpus_parse as cp
from app.skills import service as skill_svc


class RunError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def upload(conn: psycopg.Connection, admin_id: int, file_name: str, raw: bytes) -> dict:
    if not raw or not raw[:5].startswith(b"%PDF"):
        raise RunError("NOT_PDF", "PDF 파일을 올려 주세요")
    sha = hashlib.sha256(raw).hexdigest()
    dup = conn.execute("SELECT run_id, status FROM doc_runs WHERE file_sha256=%s AND status NOT IN('rejected','failed') ORDER BY run_id DESC LIMIT 1", (sha,)).fetchone()
    rid = conn.execute("INSERT INTO doc_runs(file_name,file_sha256,uploaded_by,file_bytes,proposals) VALUES(%s,%s,%s,%s,%s) RETURNING run_id",
                       (file_name, sha, admin_id, raw, Jsonb({"state": {}, "duplicate_of": dup[0] if dup else None}))).fetchone()[0]
    return {"run_id": rid, "duplicate_of": dup[0] if dup else None}


def _state(conn, run_id: int) -> tuple[dict, dict]:
    r = conn.execute("SELECT proposals, status, label, confirm_status, hold_reason, reject_reason FROM doc_runs WHERE run_id=%s", (run_id,)).fetchone()
    return (r[0] if isinstance(r[0], dict) else json.loads(r[0])), {"status": r[1], "label": r[2], "confirm": r[3], "hold": r[4], "reject": r[5]}


def after_agent(conn: psycopg.Connection, run_id: int) -> dict:
    """에이전트가 끝난 뒤: 상태를 '확인 대기'로 올리고 담당자에게 알린다. 인력 요청은 문서 확인 뒤에 저장한다(5번)."""
    p, s = _state(conn, run_id)
    if s["status"] in ("rejected", "held", "failed"):
        return s
    if s["label"] == "tech" and p.get("state", {}).get("apply_to_corpus"):
        conn.execute("UPDATE doc_runs SET status='awaiting_confirm' WHERE run_id=%s", (run_id,))
        conn.execute("INSERT INTO admin_notifications(kind,body) VALUES('doc_review',%s)", (f"문서 편입 {run_id}: 확인 대기입니다. 등급·섹션 구분·금지어를 확인해 주세요",))
    elif s["label"] == "tech":
        conn.execute("UPDATE doc_runs SET status='held', hold_reason=%s WHERE run_id=%s", (p.get("apply_error", {}).get("stage", "반영하지 못했습니다"), run_id))
    elif s["label"] == "non_tech":
        conn.execute("UPDATE doc_runs SET status='non_tech_pending' WHERE run_id=%s", (run_id,))
        conn.execute("INSERT INTO admin_notifications(kind,body) VALUES('doc_review',%s)", (f"문서 편입 {run_id}: 인재상·서류 가이드 후보의 승인을 기다립니다",))
    return _state(conn, run_id)[1]


def docs_of(conn: psycopg.Connection, run_id: int) -> list[dict]:
    rows = conn.execute("SELECT doc_id,doc_type,title,tier,forbid_status,disclosure FROM company_docs WHERE run_id=%s ORDER BY doc_id", (run_id,)).fetchall()
    out = []
    for did, dt_, title, tier, fs, disc in rows:
        secs = conn.execute("SELECT sec,heading,section_visibility,forbid FROM doc_chunks WHERE doc_id=%s ORDER BY ord", (did,)).fetchall()
        out.append({"doc_id": did, "doc_type": dt_, "title": title, "tier": tier, "forbid_status": fs, "disclosure": disc,
                    "sections": [{"sec": s[0], "heading": s[1], "visibility": s[2], "forbid": s[3]} for s in secs]})
    return out


def edit_doc(conn: psycopg.Connection, admin_id: int, doc_id: str, *, tier: int | None = None, visibility: dict | None = None, forbid: list[str] | None = None) -> dict:
    """담당자가 등급·섹션 공개 구분·금지어를 고친다(DOC-60). 누가 언제 바꿨는지 남는다. 등급을 낮추는 수정은 금지어·고유 이름 검사를 다시 통과해야 한다(DOC-62)."""
    d = conn.execute("SELECT tier, run_id FROM company_docs WHERE doc_id=%s", (doc_id,)).fetchone()
    if not d:
        raise RunError("DOC_NOT_FOUND", "문서를 찾을 수 없습니다")
    old_tier, run_id = d
    if run_id is not None and conn.execute("SELECT confirm_status FROM doc_runs WHERE run_id=%s", (run_id,)).fetchone()[0] == "confirmed":
        raise RunError("DOC_CONFIRMED", "확인한 문서는 고칠 수 없습니다")
    texts = [r[0] for r in conn.execute("SELECT chunk_text FROM doc_chunks WHERE doc_id=%s", (doc_id,)).fetchall()]
    allf = [w for (f,) in conn.execute("SELECT forbid FROM doc_chunks WHERE doc_id=%s", (doc_id,)).fetchall() for w in f]
    if tier is not None and tier != old_tier:
        if tier == 3 and old_tier in (1, 2):                                      # 기밀 → 공개: 금지어와 고유 이름 검사를 다시 통과해야 한다
            from app.d.docgen import DAY, ID_PREFIX, TOKEN
            bad = [t for t in texts if any(w and w in t for w in allf) or ID_PREFIX.search(t) or DAY.search(t) or TOKEN.search(t)]
            if bad:
                raise RunError("TIER_DOWNGRADE_BLOCKED", "금지어·고유 이름·내부 ID·일 단위 날짜가 있는 문서는 공개 등급(3)으로 바꿀 수 없습니다")
        conn.execute("UPDATE company_docs SET tier=%s, disclosure=%s WHERE doc_id=%s", (tier, "public" if tier in (0, 3) else "abstract", doc_id))
        conn.execute("INSERT INTO doc_edits(doc_id,field,old_value,new_value,edited_by) VALUES(%s,'tier',%s,%s,%s)", (doc_id, str(old_tier), str(tier), admin_id))
    for sec, vis in (visibility or {}).items():
        if vis not in ("situation", "hidden", "excluded"):
            raise RunError("VISIBILITY_INVALID", "공개 구분은 상황·숨김·제외 중 하나입니다")
        old = conn.execute("SELECT section_visibility FROM doc_chunks WHERE doc_id=%s AND sec=%s", (doc_id, sec)).fetchone()
        conn.execute("UPDATE doc_chunks SET section_visibility=%s, visibility_source='human' WHERE doc_id=%s AND sec=%s", (vis, doc_id, sec))
        conn.execute("INSERT INTO doc_edits(doc_id,field,old_value,new_value,edited_by) VALUES(%s,%s,%s,%s,%s)", (doc_id, f"visibility:{sec}", old[0] if old else None, vis, admin_id))
    if forbid is not None:
        conn.execute("UPDATE doc_chunks SET forbid=%s WHERE doc_id=%s", (forbid, doc_id))
        conn.execute("UPDATE company_docs SET forbid_status='proposed' WHERE doc_id=%s", (doc_id,))
        conn.execute("INSERT INTO doc_edits(doc_id,field,old_value,new_value,edited_by) VALUES(%s,'forbid',%s,%s,%s)", (doc_id, "|".join(sorted(set(allf))), "|".join(forbid), admin_id))
    return {"doc_id": doc_id}


def confirm_docs(conn: psycopg.Connection, run_id: int, admin_id: int) -> dict:
    """문서 확인(DOC-61): 같은 검사를 다시 통과해야 하고, 통과하면 그 문서가 검색 대상이 된다. 인력 요청은 이때 저장한다(5번, DOC-71)."""
    r = conn.execute("SELECT status, confirm_status, proposals FROM doc_runs WHERE run_id=%s", (run_id,)).fetchone()
    if not r:
        raise RunError("RUN_NOT_FOUND", "실행을 찾을 수 없습니다")
    if r[1] == "confirmed":
        raise RunError("ALREADY_CONFIRMED", "이미 확인한 문서입니다")
    if r[0] != "awaiting_confirm":
        raise RunError("NOT_AWAITING", "확인 대기 단계가 아닙니다")
    docs = cp.parse_dir(CW.runtime_dir())
    mine = [d for d in docs if d.doc_id in {x[0] for x in conn.execute("SELECT doc_id FROM company_docs WHERE run_id=%s", (run_id,)).fetchall()}]
    errs = cp.validate(mine)                                                    # 같은 검사를 다시: 파일·DB 의 현재 값으로
    for did, in conn.execute("SELECT doc_id FROM company_docs WHERE run_id=%s AND tier IN (1,2)", (run_id,)).fetchall():
        if not conn.execute("SELECT 1 FROM doc_chunks WHERE doc_id=%s AND cardinality(forbid)>0 LIMIT 1", (did,)).fetchone():
            errs.append(f"{did}: FORBID_MISSING")
    if errs:
        raise RunError("CONFIRM_REJECTED", "검사를 통과하지 못했습니다: " + "; ".join(errs[:3]))
    p = r[2] if isinstance(r[2], dict) else json.loads(r[2])
    with conn.transaction():
        conn.execute("UPDATE doc_runs SET confirm_status='confirmed', confirmed_by=%s, confirmed_at=now(), status=%s WHERE run_id=%s", (admin_id, "awaiting_staffing" if p.get("staffing") else "applied", run_id))
        conn.execute("UPDATE company_docs SET forbid_status='confirmed', confirmed_by=%s, confirmed_at=now() WHERE run_id=%s AND tier IN (1,2)", (admin_id, run_id))
        conn.execute("UPDATE company_docs SET confirmed_by=%s, confirmed_at=now() WHERE run_id=%s", (admin_id, run_id))
        if p.get("staffing"):
            ST.prefill_skills(conn, p["staffing"])                            # 우대 기술을 사전으로 미리 채운다(DOC-84). LLM 원본(staffing_raw)은 그대로 둔다
            conn.execute("INSERT INTO staffing_requests(run_id,llm_proposal) VALUES(%s,%s)", (run_id, Jsonb(p["staffing"])))
            conn.execute("INSERT INTO admin_notifications(kind,body) VALUES('staffing_pending',%s)", (f"문서 편입 {run_id}: 인력 요청 검토를 기다립니다",))
    return {"run_id": run_id, "staffing": bool(p.get("staffing"))}


def staffing_view(conn: psycopg.Connection, run_id: int) -> dict:
    r = conn.execute("SELECT request_id,status,llm_proposal,final,reject_reason FROM staffing_requests WHERE run_id=%s ORDER BY request_id DESC LIMIT 1", (run_id,)).fetchone()
    if not r:
        raise RunError("NO_STAFFING", "인력 요청이 없습니다")
    run = conn.execute("SELECT topic, product, file_name FROM doc_runs WHERE run_id=%s", (run_id,)).fetchone()
    prop = r[2] if isinstance(r[2], dict) else json.loads(r[2])
    open_ = {d: [c for (c,) in conn.execute("SELECT posting_code FROM job_postings WHERE job_family=%s AND status='open'", (d,)).fetchall()] for d in {x["dept"] for x in prop["requests"]}}
    default_until = conn.execute("SELECT (date_trunc('day', now()) + make_interval(days => %s) + interval '23 hours 59 minutes')", (__import__("app.settings", fromlist=["settings"]).settings()["schedule"]["apply_offset_days"],)).fetchone()[0]
    return {"request_id": r[0], "status": r[1], "llm_proposal": prop, "final": r[3] if isinstance(r[3], dict) or r[3] is None else json.loads(r[3]), "reject_reason": r[4],
            "topic": run[0], "product": run[1], "file_name": run[2], "warnings": {d: v for d, v in open_.items() if v},
            "default_apply_until": default_until.isoformat(), "policy": dict(zip(("coding_langs", "coding_minutes"), conn.execute("SELECT coding_langs, coding_minutes FROM hiring_policy WHERE id=1").fetchone())),
            "skills": skill_svc.catalog(conn)}            # 필수 언어 선택지(is_coding_lang)와 우대 기술 검색 목록은 DB 사전에서(UI-226·APP-36e)


def reject_staffing(conn: psycopg.Connection, run_id: int, admin_id: int, reason: str) -> dict:
    """거부는 사유가 필수이고 코퍼스와 공고에 변화가 없다(DOC-79)."""
    if not (reason or "").strip():
        raise RunError("REASON_REQUIRED", "거부 사유를 적어 주세요")
    n = conn.execute("UPDATE staffing_requests SET status='rejected', reject_reason=%s, decided_by=%s, decided_at=now() WHERE run_id=%s AND status='pending'", (reason, admin_id, run_id)).rowcount
    if not n:
        raise RunError("NOT_PENDING", "대기 중인 인력 요청이 없습니다")
    conn.execute("UPDATE doc_runs SET status='applied' WHERE run_id=%s", (run_id,))
    return {"rejected": True}


def stage_of(row: dict) -> str:
    """목록에 보이는 단계(DOC-63): 읽는 중 → 분류 → 문서 생성 → 확인 대기 → 코퍼스 반영 → 인력 요청 대기 → 공고."""
    s, st = row["status"], row["state"]
    if s == "rejected":
        return "거부"
    if s == "held":
        return "보류"
    if s == "failed":
        return "실패"
    if s in ("posting_draft", "posted"):
        return "공고"
    if s == "awaiting_staffing":
        return "인력 요청 대기"
    if s == "non_tech_pending":
        return "승인 대기"
    if s == "awaiting_confirm":
        return "확인 대기"
    if s == "applied":
        return "코퍼스 반영"
    if st.get("propose_tech_docs") or st.get("translate_and_store"):
        return "문서 생성"
    if st.get("set_label") or st.get("classify"):
        return "분류"
    return "읽는 중"


def list_runs(conn: psycopg.Connection) -> list[dict]:
    rows = conn.execute("""SELECT run_id,file_name,status,label,reject_reason,hold_reason,proposals,created_at,confirm_status,llm_calls,tool_errors,steps
                           FROM doc_runs ORDER BY run_id DESC LIMIT 100""").fetchall()
    out = []
    for r in rows:
        p = r[6] if isinstance(r[6], dict) else json.loads(r[6])
        d = {"run_id": r[0], "file_name": r[1], "status": r[2], "label": r[3], "reject_reason": r[4], "hold_reason": r[5], "state": p.get("state", {}), "created_at": r[7].isoformat(),
             "confirm": r[8], "llm_calls": r[9], "tool_errors": r[10], "steps": r[11], "duplicate_of": p.get("duplicate_of")}
        d["stage"] = stage_of(d)
        d["postings"] = [c for (c,) in conn.execute("SELECT posting_code FROM job_postings WHERE run_id=%s ORDER BY posting_code", (r[0],)).fetchall()]
        out.append(d)
    return out


def approve_candidates(conn: psycopg.Connection, url: str, run_id: int, admin_id: int, *, approve: bool = True) -> dict:
    """비기술 문서에서 나온 인재상(09·16)·서류 가이드(18) 후보: 담당자가 승인해야 코퍼스에 들어간다(DOC-82). 승인 전에는 코퍼스 변화가 없다."""
    r = conn.execute("SELECT status, proposals FROM doc_runs WHERE run_id=%s", (run_id,)).fetchone()
    if not r or r[0] != "non_tech_pending":
        raise RunError("NOT_AWAITING", "승인 대기 단계가 아닙니다")
    p = r[1] if isinstance(r[1], dict) else json.loads(r[1])
    if not approve:
        conn.execute("UPDATE doc_runs SET status='rejected', reject_reason='승인하지 않았습니다' WHERE run_id=%s", (run_id,))
        return {"approved": False}
    n_t = conn.execute("SELECT count(*) FROM company_docs WHERE doc_id LIKE 'TAL-%'").fetchone()[0] + 1
    n_g = conn.execute("SELECT count(*) FROM company_docs WHERE doc_id LIKE 'GDE-%'").fetchone()[0] + 1
    docs = []
    if p.get("talent"):
        did = f"TAL-{n_t:02d}"
        md = [f"# 인재상 후보 {did}", f"<!--meta: doc={did}; doc_type=talent; tier=0; topic=COMMON; disclosure=public; status=done; stages=1차|2차-->", ""]
        for v in p["talent"]:
            code = str(v.get("code", "VAL"))[:6].upper()
            md += [f"## {code} {v.get('name', code)}", f"<!--meta: sec={code}; dept=AI|BE|FE|EMB|DATA; level=신입|주니어|시니어; ct_band=하-->",
                   f"- 정의: {v.get('name', code)}\n- 행동 지표: " + " ".join(f"{i + 1}) {t}" for i, t in enumerate(v.get("indicators") or [])), ""]
        docs.append({"doc_id": did, "markdown": "\n".join(md), "file": f"16_{did}.md"})
    if p.get("guide"):
        did = f"GDE-{n_g:02d}"
        md = [f"# 서류 전형 가이드 추가 {did}", f"<!--meta: doc={did}; doc_type=criteria; tier=0; topic=COMMON; disclosure=public; status=done; stages=1차-->", ""]
        for i, s in enumerate(p["guide"], 1):
            md += [f"## {did} {s.get('title', '추가')}", f"<!--meta: sec=s{i}; dept=AI|BE|FE|EMB|DATA; level=신입|주니어|시니어; ct_band=하-->", str(s.get("body", "")), ""]
        docs.append({"doc_id": did, "markdown": "\n".join(md), "file": f"18_{did}.md"})
    if not docs:
        raise RunError("NO_CANDIDATES", "승인할 후보가 없습니다")
    try:
        res = CW.apply_docs(url, run_id, docs, source=f"approval:{run_id}")
    except CW.CorpusBusy as e:
        raise RunError("CORPUS_BUSY", str(e))
    except CW.CorpusWriteFailed as e:
        raise RunError("APPLY_FAILED", f"{e.stage}: {'; '.join(e.errors[:3])}")
    with psycopg.connect(url, autocommit=True) as c2:                                    # 승인 = 확인: 그 문서가 검색 대상이 된다
        c2.execute("UPDATE doc_runs SET confirm_status='confirmed', confirmed_by=%s, confirmed_at=now(), status='applied', corpus_version=%s WHERE run_id=%s", (admin_id, res["version"], run_id))
    return {"approved": True, "docs": res["docs"], "version": res["version"]}

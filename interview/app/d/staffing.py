"""D 인력 요청(2.8·2.9절): 제안(LLM) → 코드 검사 → 담당자 검토 → 확정(코퍼스에 HRQ 반영 + 제품 + 인력 요청 + 공고 행 + 레벨별 인원 + 날짜 7개).
- LLM 입력은 방금 만든 기술 문서의 공개 섹션(tier 0·3)과 단위 코드 요약뿐이다. 날짜는 LLM 이 쓰지 않는다(DOC-72): 접수 마감만 받고 코드가 나머지를 계산한다.
- LLM 원본(llm_proposal)과 담당자 확정본(final)을 따로 저장한다(DOC-71). 담당자가 바꿀 수 있는 것은 직무·레벨별 인원·공고 나누기·접수 마감·코딩 언어·시간·제품 공개이고 요건 문장은 고치지 못한다(DOC-73).
- 공고 코드는 JP-<직무>-<NN>(직무 안에서 01부터, DOC-91). 확정만으로 지원을 받지 않는다: 공고 행은 '게시 대기'로 만든다(DOC-92)."""
from __future__ import annotations

import datetime as dt
import json
import re

import psycopg
from psycopg.types.json import Jsonb

from app.d import corpus_write as CW
from app.d import vocab as V
from app.d.docgen import ID_PREFIX
from app.prompts.s0 import data
from app.skills import link as skill_link
from app.skills import service as skill_svc
from app.settings import settings

TEAM = {"BE": "백엔드플랫폼팀", "AI": "AI연구팀", "FE": "프론트엔드팀", "EMB": "임베디드팀", "DATA": "데이터플랫폼팀"}
FAMILY_TITLE = {"BE": "백엔드 개발", "AI": "AI 개발", "FE": "프론트엔드 개발", "EMB": "임베디드 개발", "DATA": "데이터 개발"}


class StaffingInvalid(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def _public_sections(x) -> str:
    """LLM 입력: tier 0·3 문서(3급 프로젝트·단위 코드)의 본문뿐이다. 기밀 문서(tier 1·2)는 넣지 않는다."""
    out = []
    for k in ("project3", "unit_code"):
        d = x.p.get("docs", {}).get(k)
        if d:
            out.append(re.sub(r"<!--.*?-->", "", d["markdown"], flags=re.S)[:5000])
    return "\n\n".join(out)


def validate(req: dict, *, forbid: list[str] | None = None, strict_reason: bool = True) -> list[str]:
    """인력 요청 검사(2.8절). 오류 문구 목록(빈 목록 = 통과)."""
    errs: list[str] = []
    cfg = settings()["doc_agent"]["headcount"]
    reqs = req.get("requests") or []
    if not reqs:
        errs.append("직무가 하나도 없습니다")
    seen = set()
    total = 0
    for r in reqs:
        d = r.get("dept")
        if d not in V.DEPTS:
            errs.append(f"직무 코드 {d} 가 BE·AI·FE·EMB·DATA 밖입니다")
            continue
        if d in seen:
            errs.append(f"직무 {d} 가 중복입니다")
        seen.add(d)
        hc = r.get("headcount") or {}
        levels = [l for l, n in hc.items() if n and n > 0]
        if any(l not in V.LEVELS or not isinstance(n, int) or n < 0 for l, n in hc.items()):
            errs.append(f"{d}: 레벨별 인원이 올바르지 않습니다")
        s = sum(int(n) for n in hc.values() if isinstance(n, int))
        total += s
        if s < 1:
            errs.append(f"{d}: 직무 합계가 1 이상이어야 합니다")
        if strict_reason and len(r.get("reason") or "") < 80:
            errs.append(f"{d}: 이유가 80자 미만입니다")
        if forbid and any(f and f in (r.get("reason") or "") for f in forbid):
            errs.append(f"{d}: 이유(reason)에 제품명·고유 이름 같은 금지 낱말이 있습니다. '해당 서비스' 같은 일반 표현으로 바꿔야 합니다")   # 낱말 자체는 적지 않는다(기밀 토큰, DOC-32·R4)
        for lv in levels:                                                       # 요청한 레벨마다 필수 요건 1개 이상
            if not any(q.get("kind") == "필수" and lv in (q.get("levels") or []) for q in r.get("requirements") or []):
                errs.append(f"{d}: {lv} 레벨의 필수 요건이 없습니다")
        for a in r.get("algos") or []:
            if a not in V.ALGO_NAMES:
                errs.append(f"{d}: 알고리즘 유형 {a} 가 18개 밖입니다")
    if reqs and not cfg["min_total"] <= total <= cfg["max_total"]:
        errs.append(f"총인원 {total}명이 {cfg['min_total']}~{cfg['max_total']}명 밖입니다")
    return errs


def propose(x, dept: str | None = None) -> dict:
    """도구 propose_staffing_request. 거절 사유: 직무 코드 밖, 총인원 범위 밖, 레벨별 필수 요건 없음(도구가 거절한다)."""
    from app.d.tools import Rejected
    if dept:
        n = int(x.regen.get(f"staffing:{dept}", 0))
        if n >= 1:
            raise Rejected(f"직무 {dept} 재생성은 1회뿐입니다(DOC-77)")
        x.regen[f"staffing:{dept}"] = n + 1
        if dept not in V.DEPTS:
            raise Rejected(f"직무 코드 {dept} 가 5개 밖입니다")
    prompt = f"""아래 기술 문서의 공개 내용으로 필요한 인력 요청을 제안하세요. 직무 코드는 BE·AI·FE·EMB·DATA 뿐입니다. 날짜는 쓰지 마세요.
각 직무: headcount({{"신입": n, "주니어": n, "시니어": n}}), reason(80자 이상, 이 문서의 기술이 왜 이 직무를 필요로 하는지), requirements(R1.. 구분 필수/우대, levels 목록, text 요건 문장; 요청한 레벨마다 필수 1개 이상),
skills(우대 기술 이름 목록), algos(허용: {", ".join(V.ALGO_NAMES)}), awards(반기는 수상·자격), non_tech(비기술 요구). 문서 전체 총인원은 2~10명입니다.{(' 이번에는 직무 ' + dept + ' 만 다시 만드세요.') if dept else ''}
reason 과 requirements 글에는 제품명·고객명·내부 시스템 이름을 쓰지 마세요. 공고에 그대로 실리므로 '해당 서비스', '이 시스템'처럼 일반 표현으로 씁니다.{(chr(10) + '직전 제안은 도구가 이렇게 거절했습니다(고쳐서 다시 만드세요): ' + x.p['staffing_last_error']) if x.p.get('staffing_last_error') else ''}
{data("docs", _public_sections(x))}
JSON만: {{"requests": [{{"dept": "BE", "headcount": {{"신입": 1, "주니어": 1, "시니어": 0}}, "reason": "...", "requirements": [{{"kind": "필수", "levels": ["신입"], "text": "..."}}], "skills": [], "algos": [], "awards": "...", "non_tech": "..."}}]}}"""
    out = x.llm("d_staffing", prompt, max_tokens=4000)
    reqs = out.get("requests") or []
    if dept:
        old = (x.p.get("staffing") or {}).get("requests", [])
        merged = [r for r in old if r.get("dept") != dept] + [r for r in reqs if r.get("dept") == dept]
        reqs = merged
    proposal = {"requests": reqs}
    forbid = sorted({t for d in x.p.get("docs", {}).values() for t in (d.get("forbid") or [])})
    errs = validate(proposal, forbid=forbid)
    if errs:
        x.p["staffing_last_error"] = "; ".join(errs[:3])                      # 다음 생성에 거절 이유를 넘긴다(같은 프롬프트가 되풀이되지 않게)
        raise Rejected("; ".join(errs[:3]))                                   # 도구가 거절한다(R7)
    x.p.pop("staffing_last_error", None)
    x.p["staffing"] = proposal
    x.p["staffing_raw"] = out                                                 # LLM 원본(DOC-71)
    return {"requests": [{"dept": r["dept"], "headcount": r["headcount"], "requirements": len(r["requirements"])} for r in reqs], "excluded": [], "coverage": {}}


def hrq_preferred_text(text: str | None) -> str:
    """인력 요청서의 '우대 기술' 요건 글에서 기술 목록 부분만: '요건:' 뒤, '우대 기술은 …' 문장 앞, 끝 마침표 없이."""
    t = text or ""
    m = re.search(r"요건:\s*(.+)", t, flags=re.S)
    t = m.group(1) if m else t
    t = re.split(r"\s*우대 기술은", t)[0]
    t = re.sub(r"^\s*우대 기술\s*[:：]\s*", "", t)
    return t.strip().rstrip(".").strip()


def preferred_source(req: dict) -> str:
    """미리 채우기의 원문(DOC-84): 제안의 skills 목록과, 글이 '우대 기술'로 시작하는 우대 요건."""
    parts = [str(s).strip() for s in req.get("skills") or [] if str(s).strip()]
    for q in req.get("requirements") or []:
        if q.get("kind") == "우대" and str(q.get("text") or "").lstrip().startswith("우대 기술"):
            parts.append(hrq_preferred_text(q["text"]))
    return ", ".join(p for p in parts if p)


def prefill_skills(conn: psycopg.Connection, proposal: dict) -> None:
    """에이전트가 우대 기술을 사전에 맞춰 미리 채운다(DOC-84, 맞추기는 app/skills/link.py). 맞지 않은 표현은 '사전에 없음'으로 따로 두고 공고에 넣지 않는다.
    필수 언어는 담당자가 고른다(비워 둔다). LLM 은 맞추기에 쓰지 않는다."""
    d = skill_link.load_dictionary(conn)
    for r in proposal.get("requests") or []:
        m = skill_link.match_preferred(preferred_source(r), d)
        r["preferred_skills"] = m["matched"]
        r["preferred_unmatched"] = m["not_in_dictionary"]
        r.setdefault("required_langs", [])


# ------------------------------------------------------------------ JD 항목·기술 카드
def _next_number(conn: psycopg.Connection, prefix: str) -> int:
    rows = conn.execute("SELECT sec FROM doc_chunks WHERE sec LIKE %s UNION SELECT doc_id FROM company_docs WHERE doc_id LIKE %s", (prefix + "-%", prefix + "-%")).fetchall()
    nums = [int(m.group(1)) for (s,) in rows if (m := re.match(rf"{re.escape(prefix)}-(\d+)", s))]
    return max(nums or [0]) + 1


def _norm_tag(tag: str, algo_key: str | None) -> str:
    """normalize_weak_tags: 표기만 다른 것은 맞추고, 비면 algo 키의 기본 태그로 채운다(DOC-40)."""
    t = (tag or "").strip()
    if t in V.WEAK_TAGS:
        return t
    for w in V.WEAK_TAGS:
        if w.replace(" ", "") == t.replace(" ", ""):
            return w
    return V.ALGO_DEFAULT_TAG.get(algo_key or "", V.DEFAULT_WEAK)


def propose_jd(x) -> dict:
    """직무마다 JD 항목 3~6개, 필드 7개 고정(DOC-41). 어휘 밖 유형·태그는 걸러 기록한다."""
    from app.d.tools import Rejected
    if not x.p.get("staffing"):
        raise Rejected("인력 요청 전입니다")
    depts = [r["dept"] for r in x.p["staffing"]["requests"]]
    out = x.llm("d_jd", f"""직무 {', '.join(depts)} 마다 JD 요구역량 체크리스트 항목을 3~6개 만드세요. 항목 필드 7개: kind(구분: 코딩/실무), jd_text, keywords, coding_evidence, weak_tag, algo(알고리즘 유형 한글 이름, 허용: {', '.join(V.ALGO_NAMES)}), interview_direction.
실무 항목은 coding_evidence 를 '해당 없음 (화상 면접에서 확인)'으로, algo 는 비웁니다.
{data("docs", _public_sections(x))}
JSON만: {{"items": [{{"dept": "BE", "title": "제목", "kind": "코딩", "jd_text": "", "keywords": "", "coding_evidence": "", "weak_tag": "구현 정확성", "algo": "해시", "interview_direction": ""}}]}}""", max_tokens=5000)
    skipped, items = [], []
    for it in out.get("items") or []:
        if it.get("dept") not in depts or not it.get("title"):
            skipped.append({"title": it.get("title"), "why": "dept"})
            continue
        algo = it.get("algo")
        if it.get("kind") == "코딩" and algo not in V.ALGO_NAMES:
            skipped.append({"title": it["title"], "why": f"algo:{algo}"})
            continue
        if any(not str(it.get(k) or "").strip() for k in ("jd_text", "keywords", "coding_evidence", "weak_tag", "interview_direction")) and it.get("kind") == "코딩":
            skipped.append({"title": it["title"], "why": "필드 누락"})
            continue
        key = next((k for k, n in V.ALGO_NAME_OF.items() if n == algo), None)
        it["weak_tag"] = _norm_tag(it.get("weak_tag", ""), key)
        items.append(it)
    docs, summary = [], []
    for d in depts:
        mine = [i for i in items if i["dept"] == d]
        titles = set()
        mine = [i for i in mine if not (i["title"] in titles or titles.add(i["title"]))]    # 같은 직무 안 제목 중복 0건
        if len(mine) < 3:
            skipped.append({"dept": d, "why": f"항목 {len(mine)}개(3~6개 필요)"})
            continue
        mine = mine[:6]
        n0 = _next_number(x.c, f"JDC-{d}")
        for n, i in enumerate(mine):
            i["id"] = f"JDC-{d}-{n0 + n:02d}"
        did = f"CRT-JDC-{d}-{x.topic or 'NEW'}"
        md = [f"# {d} JD 요구역량 체크리스트 ({x.topic})", f"<!--meta: doc={did}; doc_type=criteria; tier=0; topic=COMMON; disclosure=public; status=done; stages=1차|2차-->", ""]
        for i in mine:
            md += [f"## {i['id']} {i['title']}", f"<!--meta: sec={i['id']}; dept={d}; level=신입|주니어|시니어; ct_band=하-->",
                   f"- 구분: {i['kind']}\n- JD 문구: {i['jd_text']}\n- 역량 키워드: {i['keywords']}\n- 코딩 테스트 증거: {i['coding_evidence']}\n- 약점 태그: {i['weak_tag']}\n- 연결 알고리즘 유형: {i.get('algo') or '없음'}\n- 화상 면접 질문 방향: {i['interview_direction']}", ""]
        docs.append({"doc_id": did, "markdown": "\n".join(md), "file": f"13_{did}.md", "kind": "jd"})
        summary.append({"dept": d, "items": [{"id": i["id"], "title": i["title"], "kind": i["kind"]} for i in mine]})
        x.p.setdefault("jd_items", {})[d] = mine
    x.p["jd_docs"] = docs
    return {"items": summary, "skipped": skipped}


def propose_cards(x) -> dict:
    """실무 JD 항목마다 기술 카드 1장(DOC-43). 필드 7개. related = JDC ID. JD 항목이 빠지면 카드도 빠진다."""
    from app.d.tools import Rejected
    practical = [(d, i) for d, its in (x.p.get("jd_items") or {}).items() for i in its if i["kind"] == "실무"]
    if not practical:
        raise Rejected("실무 역량 JD 항목이 없습니다")
    out = x.llm("d_cards", f"""실무 JD 항목마다 기술 카드를 1장씩 만드세요. 필드 7개: keywords, role, alternatives, tradeoffs, misconceptions, probe, good_signal.
항목: {json.dumps([{'id': i['id'], 'title': i['title']} for _, i in practical], ensure_ascii=False)}
JSON만: {{"cards": [{{"related": "JDC-BE-05", "title": "", "keywords": "", "role": "", "alternatives": "", "tradeoffs": "", "misconceptions": "", "probe": "", "good_signal": ""}}]}}""", max_tokens=5000)
    ids = {i["id"]: d for d, i in practical}
    cards, docs = [], []
    for c in out.get("cards") or []:
        if c.get("related") not in ids or any(not str(c.get(k) or "").strip() for k in ("keywords", "role", "alternatives", "tradeoffs", "misconceptions", "probe", "good_signal")):
            continue
        cards.append(c)
    for d in sorted({ids[c["related"]] for c in cards}):
        n0 = _next_number(x.c, f"CRT-CARD-{d}")
        for n, c in enumerate([c for c in cards if ids[c["related"]] == d]):
            did = f"CRT-CARD-{d}-{n0 + n:02d}"
            md = [f"# 기술 카드 {did}", f"<!--meta: doc={did}; doc_type=criteria; tier=0; topic=COMMON; disclosure=public; status=done; stages=2차-->", "",
                  f"## {did} {c.get('title') or c['related']}", f"<!--meta: sec={did}; dept={d}; level=신입|주니어|시니어; ct_band=중; related={c['related']}-->",
                  f"- 키워드: {c['keywords']}\n- 역할: {c['role']}\n- 대안: {c['alternatives']}\n- 트레이드오프: {c['tradeoffs']}\n- 자주 하는 오해: {c['misconceptions']}\n- 파고들 지점: {c['probe']}\n- 좋은 답변의 신호: {c['good_signal']}", ""]
            docs.append({"doc_id": did, "markdown": "\n".join(md), "file": f"15_{did}.md", "kind": "card"})
    x.p["card_docs"] = docs
    return {"cards": [{"id": d["doc_id"], "title": d["doc_id"]} for d in docs]}


# ------------------------------------------------------------------ HRQ 문서와 확정
def hrq_markdown(topic: str, req: dict) -> tuple[str, str]:
    """코퍼스의 HRQ-<직무>-<제품> 문서(s1 배경·인원, s3 비기술, s4 수상, s5부터 요건, s2 는 비운다, DOC-70)."""
    d = req["dept"]
    did = f"HRQ-{d}-{topic}"
    hc = req["headcount"]
    levels_txt = ", ".join(f"{l} {hc.get(l, 0)}명" for l in V.LEVELS if hc.get(l))
    reqs = req["requirements"]
    md = [f"# {did} {TEAM[d]} 인력 요청", f"<!--meta: doc={did}; doc_type=criteria; tier=0; topic={topic}; disclosure=public; status=done; stages=1차-->", ""]
    levels = "|".join(l for l in V.LEVELS if hc.get(l)) or "신입"
    def sec(n: str, title: str, body: str) -> list[str]:
        return [f"## {title}", f"<!--meta: sec={n}; dept={d}; level={levels}; ct_band=하-->", body, ""]
    md += sec("s1", f"{did} {TEAM[d]} 인력 요청 — 요청 배경과 인원·레벨", f"{TEAM[d]}은 {levels_txt}을 요청한다. {req['reason']}")
    md += sec("s3", f"{did} {TEAM[d]} 인력 요청 — 비기술 요구", str(req.get("non_tech") or "주인의식과 협업을 중요하게 본다."))
    md += sec("s4", f"{did} {TEAM[d]} 인력 요청 — 반기는 수상·자격", str(req.get("awards") or "해당 직무의 기술을 직접 다룬 수상을 반긴다."))
    for n, q in enumerate(reqs, 1):
        md += sec(f"s{4 + n}", f"{did}-R{n} {str(q['text'])[:24]}", f"- 구분: {q['kind']}\n- 레벨: {'·'.join(q.get('levels') or V.LEVELS)}\n- 요건: {q['text']}")
    return did, "\n".join(md)


def next_posting_code(conn: psycopg.Connection, dept: str) -> str:
    rows = conn.execute("SELECT posting_code FROM job_postings WHERE posting_code LIKE %s", (f"JP-{dept}-%",)).fetchall()
    nums = [int(m.group(1)) for (c,) in rows if (m := re.match(rf"JP-{dept}-(\d+)$", c))]
    return f"JP-{dept}-{max(nums or [0]) + 1:02d}"


def dates_from(apply_until: dt.datetime) -> dict:
    s = settings()["schedule"]
    t = apply_until
    d = lambda n: t + dt.timedelta(days=n)  # noqa: E731
    return {"apply_until": t, "edit_until": d(s["edit_until"]), "screen_start_at": d(s["screen_start"]), "screen_due_at": d(s["screen_due"]), "exam_from": d(s["exam_from"]),
            "close_at": d(s["close"]), "announce_at": d(s["announce"])}


def public_title(dept: str, levels: list[str]) -> str:
    """지원자용 제목: '○○ 개발 신입 모집', 레벨이 여럿이면 '○○ 개발 신입·주니어 모집'(DOC-98)."""
    return f"{FAMILY_TITLE[dept]} {'·'.join(l for l in V.LEVELS if l in levels)} 모집"


def posting_skill_choice(conn: psycopg.Connection, final: dict) -> dict[str, tuple[list[str], list[int]]]:
    """직무마다 (필수 언어 표준 이름, 우대 기술 skill_id). 필수 언어는 is_coding_lang 인 것만, 우대 기술은 사전에 있는 것만(SKILL_NOT_IN_DICTIONARY).
    필수 언어로 고른 기술은 우대 기술에서 뺀다(한 공고에 한 기술은 한 종류)."""
    out, errs = {}, []
    for r in final.get("requests") or []:
        try:
            req = [n for _, n in skill_svc.resolve_names(conn, r.get("required_langs"), coding_only=True)]
            req_ids = {sid for sid, _ in skill_svc.resolve_names(conn, req)}
            pref = [sid for sid, _ in skill_svc.resolve_names(conn, r.get("preferred_skills")) if sid not in req_ids]
            out[r["dept"]] = (req, pref)
        except skill_svc.SkillNotInDictionary as e:
            errs.append(f"{r.get('dept')}: {e} (SKILL_NOT_IN_DICTIONARY)")
    if errs:
        raise StaffingInvalid(errs)
    return out


def confirm(url: str, run_id: int, final: dict, decided_by: int, *, fail_at: str | None = None) -> dict:
    """확정(DOC-90): 코퍼스에 HRQ 반영·판 올림 → products(없으면) → staffing_requests 확정 → 공고 행 + 레벨별 인원. DB 에서 실패하면 코퍼스도 되돌린다.
    final = {requests: [{dept, headcount, ..., split: 'split'|'bundle'}], apply_until: iso, coding_langs, coding_minutes, product_public}"""
    errs = validate(final, strict_reason=False)
    if errs:
        raise StaffingInvalid(errs)
    for r in final["requests"]:
        lv = [l for l, n in r["headcount"].items() if n]
        if len(set(lv)) != len(lv):
            raise StaffingInvalid([f"{r['dept']}: 같은 레벨을 두 번 고를 수 없습니다"])
    with psycopg.connect(url) as c0:
        skills = posting_skill_choice(c0, final)                                # 사전 밖의 이름은 저장하지 않는다(DOC-83·UI-226): 확정 전에 거절한다
        run = c0.execute("SELECT topic, product, status FROM doc_runs WHERE run_id=%s", (run_id,)).fetchone()
        sr = c0.execute("SELECT request_id, status FROM staffing_requests WHERE run_id=%s ORDER BY request_id DESC LIMIT 1", (run_id,)).fetchone()
    if not sr or sr[1] != "pending":
        raise StaffingInvalid(["확정할 인력 요청이 없습니다"])
    topic, product = run[0], run[1] or run[0]
    docs = []
    for r in final["requests"]:
        did, md = hrq_markdown(topic, r)
        docs.append({"doc_id": did, "markdown": md, "file": f"17_{did}.md"})
    apply_until = dt.datetime.fromisoformat(final["apply_until"])
    ds = dates_from(apply_until)
    res = CW.apply_docs(url, run_id, docs, source=f"staffing:{run_id}", fail_at=fail_at if fail_at in ("verify", "write") else None)   # 두 번째 트랜잭션(DOC-57)
    created: list[dict] = []
    try:
        with psycopg.connect(url) as c:
            if final.get("product_public") is not None:
                c.execute("UPDATE products SET is_public=%s WHERE code=%s", (bool(final["product_public"]), topic))
            c.execute("UPDATE products SET name=%s WHERE code=%s AND name=code", (product, topic))
            for r in final["requests"]:
                lv = [l for l in V.LEVELS if r["headcount"].get(l)]
                split = r.get("split", "split") if len(lv) > 1 else "split"
                groups = [[l] for l in lv] if split == "split" else [lv]
                for g in groups:
                    code = next_posting_code(c, r["dept"])
                    c.execute(
                        """INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,hrq_doc,status,career_levels,headcount,staffing_request_id,run_id,level_mode,coding_langs,
                             coding_minutes,created_by,decided_by,apply_until,edit_until,screen_start_at,screen_due_at,exam_from,close_at,announce_at)
                           VALUES(%s,%s,%s,%s,%s,%s,'pending_publish',%s,%s,%s,%s,%s,%s,%s,'system:doc_agent',%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (code, f"{TEAM[r['dept']]} {product}", public_title(r["dept"], g), r["dept"], topic, f"HRQ-{r['dept']}-{topic}", g, sum(r["headcount"][l] for l in g),
                         sr[0], run_id, split, final.get("coding_langs"), final.get("coding_minutes"), decided_by, ds["apply_until"], ds["edit_until"], ds["screen_start_at"], ds["screen_due_at"],
                         ds["exam_from"], ds["close_at"], ds["announce_at"]))
                    for l in g:
                        c.execute("INSERT INTO posting_levels(posting_code,level,headcount) VALUES(%s,%s,%s)", (code, l, r["headcount"][l]))
                    req_names, pref = skills[r["dept"]]
                    if req_names:                                                # required 행은 트리거가 required_langs 에서 만든다(DOC-85)
                        c.execute("UPDATE job_postings SET required_langs=%s WHERE posting_code=%s", (req_names, code))
                    for sid in pref:                                             # 우대 기술: 점수에 쓰지 않는다(DOC-83)
                        c.execute("INSERT INTO posting_skills(posting_code,skill_id,kind) VALUES(%s,%s,'preferred') ON CONFLICT DO NOTHING", (code, sid))
                    created.append({"posting_code": code, "dept": r["dept"], "levels": g})
            if fail_at == "db":
                raise RuntimeError("injected db failure")
            c.execute("UPDATE staffing_requests SET status='confirmed', final=%s, product_code=%s, decided_by=%s, decided_at=now() WHERE request_id=%s", (Jsonb(final), topic, decided_by, sr[0]))
            c.execute("UPDATE doc_runs SET status='posting_draft' WHERE run_id=%s", (run_id,))
            c.commit()
    except Exception:
        from app.d.corpus_write import ensure_runtime, runtime_dir
        for d in docs:                                                          # DB 에서 실패하면 코퍼스도 되돌린다: HRQ 파일을 지우고 DB 의 HRQ 행도 지운다(DOC-90)
            (runtime_dir() / d["file"]).unlink(missing_ok=True)
        with psycopg.connect(url) as c2:                                             # 되돌리기는 한 트랜잭션: 판 보관 표는 이 경우에만 지울 수 있다
            c2.execute("SELECT set_config('app.corpus_rollback','on',true)")
            for d in docs:
                c2.execute("DELETE FROM chunk_versions WHERE doc_id=%s", (d["doc_id"],))
                c2.execute("DELETE FROM doc_chunks WHERE doc_id=%s", (d["doc_id"],))
                c2.execute("DELETE FROM company_docs WHERE doc_id=%s", (d["doc_id"],))
            c2.execute("DELETE FROM chunk_versions WHERE corpus_version=%s", (res["version"],))                  # 새 판의 스냅샷(이전 판에서 온 청크 포함)도 함께 지운다
            c2.execute("DELETE FROM corpus_versions WHERE corpus_version=%s", (res["version"],))
            c2.execute("UPDATE corpus_write_log SET status='rolled_back', detail=%s WHERE corpus_version=%s AND status='applied'", (Jsonb({"reason": "staffing_confirm_failed"}), res["version"]))   # applied → rolled_back 만 된다(0012 트리거)
            c2.commit()
        raise
    return {"postings": created, "version": res["version"]}

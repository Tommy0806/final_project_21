"""AI 문제 작성기(CT-09, 7-1단계 할 일 2~5). 시험 전에 명령으로 돌린다. 응시 중에는 돌리지 않는다.
  python -m app.grading.author --slot 1 --type shortest --count 3          유형으로 새로 쓴다(ai_written)
  python -m app.grading.author --slot 2 --from-file 원문지문.txt            원문 지문을 정돌테크 상황으로 고친다(ai_revised)
  python -m app.grading.author --fill                                      문제 풀 목표(coding.pool_target)까지 모자란 수를 채운다
만든 문제는 씨앗과 같은 검증(3번 즉석 출제의 검증기: 입력 1000개 검사기 통과, Python·Java 출력 일치, size 1~2 완전탐색 일치, 제한 시간, 오답 2개 이상이 각각 한 그룹 이상에서 틀림, 채점 표본 100개 고정)을
통과해야만 풀에 들어간다(approved_by = system:auto). 실패하면 이유를 돌려주고 최대 2회 다시 쓴 뒤 버린다. 무엇을 만들었고 무엇이 왜 버려졌는지 data/author_log.jsonl 에 쌓는다.
시험 판 한계: 작성기는 입출력형(stdin) 문제만 만든다. 목표 수에 못 미치면 억지로 채우지 않고 만든 수·버린 수와 이유를 보고한다.
외부 LLM 은 Anthropic. 지원자·코드·이력서는 들어가지 않는다(씨앗 문제의 공개 지문만 본보기로 준다)."""
from __future__ import annotations

import argparse
import json
import pathlib
import time

import psycopg

from app.d import vocab as V
from app.llm import router
from app.prompts import s1 as P
from app.s1 import generate as GEN, session as S
from app.s1.review import LlmBudget
from app.settings import ROOT, database_url, settings

LOG = ROOT / "data" / "author_log.jsonl"
MAX_TYPE_PER_SLOT = 3                                               # 제안: 한 슬롯에서 같은 유형 3개 이하(한 유형에 몰리지 않게)
GRADE_OF_SLOT = lambda slot, grade=None: grade or settings()["coding"]["fixed_grade_slots_12"]  # noqa: E731


def cfg() -> dict:
    return settings()["coding"]


def log(rec: dict) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), **rec}, ensure_ascii=False) + "\n")


def seed_example(conn: psycopg.Connection, slot: int, type_key: str) -> str:
    """본보기: 같은 슬롯·유형의 씨앗 문제 지문과 입출력 설명(공개 내용만). 없으면 같은 슬롯의 아무 씨앗."""
    r = conn.execute("""SELECT title, statement, meta FROM coding_problem WHERE approved_by='seed' AND slot=%s AND type=%s ORDER BY problem_id LIMIT 1""", (slot, type_key)).fetchone() or \
        conn.execute("""SELECT title, statement, meta FROM coding_problem WHERE approved_by='seed' AND slot=%s ORDER BY problem_id LIMIT 1""", (slot,)).fetchone()
    if not r:
        return "(본보기 없음)"
    m = r[2] or {}
    sm = (m.get("samples") or [{}])[0]
    return f"[본보기 문제 — 지문 길이·케이스 구성·오답 종류를 참고하세요. 같은 문제를 쓰지 마세요]\n제목: {r[0]}\n지문: {r[1][:600]}\n입력: {str(m.get('input'))[:300]}\n출력: {str(m.get('output'))[:200]}\n예제: {json.dumps(sm, ensure_ascii=False)[:300]}"


def _gist(statement: str) -> str:
    paras = [x.strip() for x in statement.split("\n") if x.strip()]
    return (paras[-1] if paras else "")[:100]


def existing_list(conn: psycopg.Connection) -> list[tuple[str, str, str]]:
    """이미 풀에 있는 문제(씨앗 포함, 지원 건 전용 제외)의 (ID, 제목, 한 줄 요지). 중복 출제를 막는 데 쓴다."""
    return [(r[0], r[1], _gist(r[2])) for r in conn.execute(
        "SELECT problem_id, title, statement FROM coding_problem WHERE status='approved' AND NOT (meta ? 'generated_for') ORDER BY problem_id").fetchall()]


def existing_text(items: list[tuple[str, str, str]]) -> str:
    return "\n".join(f"{i} | {t} | {g}" for i, t, g in items)


def duplicate_of(conn: psycopg.Connection, draft: dict, items: list[tuple[str, str, str]]) -> list[str]:
    """새 문제가 기존 문제와 같은 문제인지 LLM 이 판정한다(글자 유사도는 이름만 바꾼 같은 문제를 못 잡는다). 돌려주는 값: 같은 문제의 ID 목록."""
    raw = router.call(conn, 0, None, "s1_dupcheck", P.DUP_JUDGE.format(existing=existing_text(items), title=str(draft.get("title"))[:200], statement=str(draft.get("statement"))[:2500]),
                      3, max_tokens=500, meta={}, no_log=True, node="author_dup")
    known = {i for i, _, _ in items}
    return [x for x in (raw.get("duplicate_of") or []) if x in known]


def next_id(conn: psycopg.Connection, slot: int, type_key: str, grade: str) -> str:
    """ID 는 폐기(retired)한 문제까지 센다. 접두사는 ID 를 만드는 규칙과 같아야 한다(3번은 ai-q3-등급-유형)."""
    prefix = f"ai-s{slot}-{type_key}-" if slot != 3 else f"ai-q3-{grade}-{type_key}-"
    n = conn.execute("SELECT count(DISTINCT problem_id) FROM coding_problem WHERE problem_id LIKE %s", (prefix + "%",)).fetchone()[0] + 1
    return f"{prefix}{n:02d}"


def author_one(conn: psycopg.Connection, slot: int, type_key: str, grade: str, *, revise_text: str | None = None) -> dict:
    """문제 한 개. 돌려주는 값: {ok, problem_id, errors, attempts}. 실패하면 문제 표에 아무것도 남기지 않는다."""
    if type_key not in S.allowed_types(conn, grade):
        return {"ok": False, "errors": ["TYPE_NOT_ALLOWED"], "attempts": 0}               # 허용표 밖 유형은 만들지 않는다(CT-01)
    budget = LlmBudget(1 + cfg()["author_rewrites"])
    items = existing_list(conn)
    extra = seed_example(conn, slot, type_key) + "\n[이미 있는 문제 — 아래와 같은 문제이거나, 업무 상황·숫자·구하는 값만 바꾼 변형은 쓰지 마세요. 같은 유형이어도 핵심 아이디어가 다른 문제를 쓰세요]\n" + existing_text(items)
    origin = "ai_written"
    if revise_text:
        origin = "ai_revised"
        extra = "[원문 지문 — 정돌테크 상황(가상 회사의 서비스 맥락)으로 고쳐 쓰세요. 이름·수치·상황을 바꾸고 알고리즘은 같게 둡니다]\n" + revise_text[:2000]
    prompt = P.GENERATE.format(grade=grade, tier=cfg()["grade_labels"][grade], algo_name=V.ALGO_NAME_OF[type_key], algo_key=type_key, weak="없음", extra=extra, docs="(참고 문서 없음)")
    budget.take("generate")
    t0 = time.time()
    draft = router.call(conn, 0, None, "s1_generate", prompt, 3, max_tokens=cfg()["generate_max_tokens"], meta={"type": type_key, "grade": grade}, no_log=True, node="author")
    errors_seen: list[list[str]] = []
    for attempt in range(1 + cfg()["author_rewrites"]):
        ver = GEN.verify_problem(draft)
        if ver["ok"] and not revise_text:
            dups = duplicate_of(conn, draft, items)
            if dups:
                ver = {**ver, "ok": False, "errors": [f"DUPLICATE_CONCEPT: 기존 문제 {', '.join(dups)} 와 같은 문제입니다. 핵심 아이디어가 다른 새 문제로 바꾸세요(같은 유형·등급은 유지)"]}
        if ver["ok"]:
            pid = GEN.persist(conn, None, draft, ver, grade, type_key, [], attempt, problem_id=next_id(conn, slot, type_key, grade), slot=slot, origin=origin)
            return {"ok": True, "problem_id": pid, "attempts": attempt + 1, "errors": errors_seen, "seconds": round(time.time() - t0, 1)}
        errors_seen.append(ver["errors"])
        if attempt >= cfg()["author_rewrites"]:
            break
        budget.take("editor")
        draft = router.call(conn, 0, None, "s1_editor", P.EDITOR.format(errors="; ".join(ver["errors"])[:1500], draft=json.dumps(draft, ensure_ascii=False)[:cfg()["editor_draft_chars"]]),
                            3, max_tokens=cfg()["generate_max_tokens"], meta={"errors": ver["errors"]}, no_log=True, node="author_fix")
    return {"ok": False, "attempts": len(errors_seen), "errors": errors_seen, "seconds": round(time.time() - t0, 1)}


def plan_fill(conn: psycopg.Connection) -> list[tuple[int, str, str]]:
    """목표 수까지 모자란 것을 (슬롯, 유형, 등급)으로 계획한다. 한 슬롯에서 같은 유형이 3개를 넘지 않게 돌아가며 고르고, 1번과 2번의 유형이 겹치지 않는 조합이 충분하도록 두 풀의 유형을 나눈다."""
    tgt = cfg()["pool_target"]
    out: list[tuple[int, str, str]] = []
    l3 = sorted(S.allowed_types(conn, cfg()["fixed_grade_slots_12"]))
    half = len(l3) // 2
    pools = {1: l3[:half], 2: l3[half:]}                                                 # 두 슬롯의 유형을 나눈다(ATTEMPT_SAME_TYPE 조합 확보)
    for slot, key in ((1, "slot1"), (2, "slot2")):
        have = {r[0]: r[1] for r in conn.execute("SELECT type, count(*) FROM coding_problem WHERE slot=%s AND grade=%s AND status='approved' AND NOT (meta ? 'generated_for') GROUP BY type", (slot, cfg()["fixed_grade_slots_12"])).fetchall()}
        need = tgt[key] - sum(have.values())
        cycle = sorted(pools[slot], key=lambda t: have.get(t, 0))
        i = 0
        while need > 0 and cycle:
            t = cycle[i % len(cycle)]
            if have.get(t, 0) < MAX_TYPE_PER_SLOT:
                out.append((slot, t, cfg()["fixed_grade_slots_12"]))
                have[t] = have.get(t, 0) + 1
                need -= 1
            i += 1
            if i > 10 * len(cycle) + 50:
                break
    for grade in ("L1", "L2", "L3", "L4", "L5"):                                         # 3번 대체 문제: 등급마다 있어야 한다
        have3 = {r[0]: r[1] for r in conn.execute("SELECT type, count(*) FROM coding_problem WHERE slot=3 AND grade=%s AND status='approved' AND NOT (meta ? 'generated_for') GROUP BY type", (grade,)).fetchall()}
        need = tgt["slot3_per_grade"] - sum(have3.values())
        cands = sorted(S.allowed_types(conn, grade), key=lambda t: have3.get(t, 0))
        for i in range(max(need, 0)):
            out.append((3, cands[i % len(cands)], grade))
    return out


def run(args: argparse.Namespace) -> dict:
    summary = {"made": 0, "discarded": 0, "items": []}
    with psycopg.connect(database_url(), autocommit=True) as conn:
        if args.fill:
            jobs = plan_fill(conn)
        else:
            grade = args.grade or cfg()["fixed_grade_slots_12"]
            jobs = [(args.slot, args.type, grade)] * args.count
        revise = pathlib.Path(args.from_file).read_text(encoding="utf-8") if args.from_file else None
        for slot, type_key, grade in jobs[: args.limit or None]:
            try:
                r = author_one(conn, slot, type_key, grade, revise_text=revise)
            except router.AuthError:
                raise
            except Exception as e:  # noqa: BLE001  호출·형식 오류도 버린 것으로 기록한다
                r = {"ok": False, "errors": [[f"{type(e).__name__}: {e}"[:200]]], "attempts": 0}
            rec = {"slot": slot, "type": type_key, "grade": grade, **r}
            log(rec)
            summary["made" if r["ok"] else "discarded"] += 1
            summary["items"].append({k: rec[k] for k in ("slot", "type", "grade", "ok", "problem_id", "attempts") if k in rec} | ({"why": [e[:2] for e in r["errors"]]} if not r["ok"] else {}))
            print(json.dumps(summary["items"][-1], ensure_ascii=False), flush=True)
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--slot", type=int, choices=[1, 2, 3])
    ap.add_argument("--type")
    ap.add_argument("--count", type=int, default=1)
    ap.add_argument("--grade")
    ap.add_argument("--from-file")
    ap.add_argument("--fill", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="이 수까지만 만든다(시험·표본 실행용)")
    a = ap.parse_args()
    if not a.fill and not (a.slot and a.type):
        ap.error("--slot 과 --type 을 주거나 --fill 을 쓴다")
    s = run(a)
    print(json.dumps({"made": s["made"], "discarded": s["discarded"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()

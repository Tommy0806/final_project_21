"""코딩 응시 세션(7-1단계, CT-S03~S07·CT-30~34). 서버가 문항 배정과 남은 시간을 관리한다.
- 시작 조건(CT-S04): 지원 건이 코딩 대기이고 지금이 응시 기간(exam_from ~ close_at) 안. 지원 건당 응시 1회.
- 1·2번은 시작할 때 문제 풀에서 뽑는다(골드 4 = L3 고정, 유형은 등급별 허용표 안, 두 문제의 유형은 달라야 한다). 2번 배정은 1번 결과를 받지 않는다(CT-01).
- 제한 시간(정책 coding_minutes)이 끝나면 마지막 저장 코드를 자동 제출하고 입력을 잠근다(CT-31). 3번 준비 대기는 시계에 넣지 않는다.
- 지원자에게 가는 응답에는 지문·예제·상태만 있다. 비공개 케이스의 입력·기대 출력, 정답 코드, 등급, 출제 근거는 없다(CT-34)."""
from __future__ import annotations

import random
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.types.json import Jsonb

from app.grading import runner
from app.s1.sanitize import suspect_phrases
from app.settings import database_url, settings

PUBLIC_FORBIDDEN = ("grade", "level", "answer", "origin", "expected", "ref_", "verify", "generator", "kills", "tier_label")
_POOL: ThreadPoolExecutor | None = None
_POOL_LOCK = threading.Lock()
# 채점 중 진행(11-23 계정주 화면 수정 "코딩테스트 화면수정.pdf": 케이스가 끝날 때마다 네모 칸이 채워지는 게이지).
# 채점은 이 프로세스의 작업 큐 스레드에서 돌므로 진행은 메모리에만 둔다(표·칸 추가 없음). 끝나면 지우고, 결과는 coding_submission 에서 읽는다.
_LIVE: dict[int, dict] = {}
_LIVE_LOCK = threading.Lock()
VERDICT_PUBLIC = {"pass": "pass", "wrong": "wrong", "timeout": "timeout", "error": "error", "compile_error": "error", "skipped": "skipped"}


def _public_cases(verdicts: list | None) -> list[str]:
    """케이스 번호 순 판정 글자만(맞음·틀림·시간 초과·오류·실행하지 않음). 입력·기대 출력·등급은 없다(CT-34·UI-153)."""
    return [VERDICT_PUBLIC.get(v.get("verdict"), "error") for v in sorted(verdicts or [], key=lambda x: x["case_no"])]


class CodingError(Exception):
    def __init__(self, code: str, msg: str = ""):
        super().__init__(code)
        self.code, self.msg = code, msg or code


def cfg() -> dict:
    return settings()["coding"]


def _pool() -> ThreadPoolExecutor:
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = ThreadPoolExecutor(max_workers=cfg().get("grading_queue_workers", 2), thread_name_prefix="grading")
        return _POOL


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ 문제 뽑기
def allowed_types(conn: psycopg.Connection, grade: str) -> set[str]:
    v = conn.execute("SELECT max(version) FROM grade_allowed_type").fetchone()[0]
    return {r[0] for r in conn.execute("SELECT algo_key FROM grade_allowed_type WHERE version=%s AND grade=%s", (v, grade)).fetchall()}


def pick(conn: psycopg.Connection, slot: int, grade: str, exclude_types: set[str] | None = None, exclude_ids: set[str] | None = None, rng: random.Random | None = None) -> dict | None:
    ok = allowed_types(conn, grade) - (exclude_types or set())
    rows = conn.execute("SELECT problem_id, version, type FROM coding_problem WHERE slot=%s AND grade=%s AND status='approved' ORDER BY problem_id", (slot, grade)).fetchall()
    rows = [r for r in rows if r[2] in ok and r[0] not in (exclude_ids or set())]
    if not rows:
        return None
    r = (rng or random).choice(rows)
    return {"problem_id": r[0], "version": r[1], "type": r[2]}


# ------------------------------------------------------------------ 시작·상태
def window(conn: psycopg.Connection, aid: int) -> tuple[str, datetime | None, datetime | None, str | None]:
    r = conn.execute("""SELECT a.status, p.exam_from, p.close_at, p.coding_langs::text FROM applications a JOIN job_postings p USING(posting_code) WHERE a.application_id=%s""", (aid,)).fetchone()
    if not r:
        raise CodingError("NOT_FOUND", "지원 건이 없습니다")
    return r[0], r[1], r[2], r[3]


def start(conn: psycopg.Connection, aid: int, rng: random.Random | None = None) -> dict:
    status, ex_from, close_at, _ = window(conn, aid)
    now = _now()
    if status not in ("coding_waiting",):
        raise CodingError("NOT_ELIGIBLE", "코딩 테스트를 볼 수 있는 상태가 아닙니다")
    if (ex_from and now < ex_from) or (close_at and now >= close_at):
        raise CodingError("OUTSIDE_WINDOW", "응시 기간이 아닙니다")
    if conn.execute("SELECT 1 FROM coding_session WHERE application_id=%s AND deadline_at IS NOT NULL", (aid,)).fetchone():
        raise CodingError("ALREADY_STARTED", "코딩 테스트는 한 번만 볼 수 있습니다")
    grade = cfg()["fixed_grade_slots_12"]
    p1 = pick(conn, 1, grade, rng=rng)
    p2 = pick(conn, 2, grade, exclude_types={p1["type"]} if p1 else None, rng=rng)           # 1번과 2번은 유형이 달라야 한다(ATTEMPT_SAME_TYPE)
    if not p1 or not p2:
        raise CodingError("POOL_EMPTY", "출제할 문제가 부족합니다")
    minutes = conn.execute("SELECT coding_minutes FROM hiring_policy WHERE id=1").fetchone()[0]
    pm = conn.execute("SELECT coding_minutes FROM job_postings WHERE posting_code=(SELECT posting_code FROM applications WHERE application_id=%s)", (aid,)).fetchone()[0]
    minutes = pm or minutes
    with conn.transaction():
        sid = conn.execute("INSERT INTO coding_session(application_id,status,started_at,deadline_at,minutes,graph_thread_id,graph_version) VALUES(%s,'active',%s,%s,%s,%s,'s1-1') RETURNING session_id",
                           (aid, now, now + timedelta(minutes=minutes), minutes, f"s1:{aid}")).fetchone()[0]
        for slot, p in ((1, p1), (2, p2)):
            conn.execute("INSERT INTO coding_attempt(session_id,slot,problem_id,version,assigned_reason) VALUES(%s,%s,%s,%s,'pool_random')", (sid, slot, p["problem_id"], p["version"]))
    return {"session_id": sid}


def _session(conn: psycopg.Connection, aid: int) -> dict | None:
    r = conn.execute("SELECT session_id, status, started_at, deadline_at, minutes, ended_at FROM coding_session WHERE application_id=%s AND deadline_at IS NOT NULL ORDER BY session_id DESC LIMIT 1", (aid,)).fetchone()
    return dict(zip(("session_id", "status", "started_at", "deadline_at", "minutes", "ended_at"), r)) if r else None


def remaining_seconds(s: dict, now: datetime | None = None) -> int:
    if s["status"] != "active":
        return 0
    return max(0, int((s["deadline_at"] - (now or _now())).total_seconds()))


JAVA_SIG = re.compile(r"public\s+([\w\[\]<>]+)\s+solution\s*\(([^)]*)\)")


def templates(mode: str, meta: dict, answer_java: str | None) -> dict:
    """시작 코드(템플릿). 정답이나 풀이 힌트는 없다. 함수형은 정답 코드의 함수 머리글만 따른다."""
    if mode == "stdin":
        return {"python": "import sys\n\n\ndef main():\n    data = sys.stdin.read().split()\n    # 여기에 풀이를 작성하세요\n\n\nmain()\n",
                "java": "import java.io.*;\nimport java.util.*;\n\npublic class Main {\n    public static void main(String[] args) throws IOException {\n        BufferedReader br = new BufferedReader(new InputStreamReader(System.in));\n        // 여기에 풀이를 작성하세요\n    }\n}\n"}
    params = meta.get("params") or []
    m = JAVA_SIG.search(answer_java or "")
    jret, jparams = (m.group(1), m.group(2)) if m else ("int", ", ".join(f"int {x}" for x in params))
    zero = "false" if jret == "boolean" else "0"
    return {"python": f"def solution({', '.join(params)}):\n    # 여기에 풀이를 작성하세요\n    answer = 0\n    return answer\n",
            "java": f"class Solution {{\n    public {jret} solution({jparams}) {{\n        // 여기에 풀이를 작성하세요\n        return {zero};\n    }}\n}}\n"}


def public_problem(conn: psycopg.Connection, pid: str, ver: int) -> dict:
    """지원자에게 가는 문제: 제목·지문·입출력 설명·예제·(함수형은) 매개변수와 제약뿐이다."""
    r = conn.execute("SELECT title, statement, mode, meta, answer_java FROM coding_problem WHERE problem_id=%s AND version=%s", (pid, ver)).fetchone()
    title, statement, mode, meta, ajava = r
    out = {"title": title, "statement": statement, "mode": mode, "samples": meta.get("samples", []), "templates": templates(mode, meta, ajava)}
    if mode == "stdin":
        out.update(input=meta.get("input"), output=meta.get("output"))
    else:
        out.update(params=meta.get("params"), constraints=meta.get("constraints"), explanation=meta.get("explanation"), output=meta.get("output"))
    return out


def state(conn: psycopg.Connection, aid: int) -> dict:
    s = _session(conn, aid)
    if not s:
        st, ex_from, close_at, langs = window(conn, aid)
        return {"started": False, "can_start": st == "coding_waiting" and (not ex_from or _now() >= ex_from) and (not close_at or _now() < close_at),
                "minutes": conn.execute("SELECT coding_minutes FROM hiring_policy WHERE id=1").fetchone()[0], "languages": _langs(conn, aid), "notes": notes()}
    expire_if_needed(conn, aid)
    s = _session(conn, aid)
    atts = conn.execute("SELECT slot, problem_id, version, language, started_at, ended_at, last_code FROM coding_attempt WHERE session_id=%s ORDER BY slot", (s["session_id"],)).fetchall()
    items = []
    for slot, pid, ver, lang, st_at, en_at, last in atts:
        subs = conn.execute("""SELECT s.submission_id, s.submitted_at, s.language, s.partial_score, j.status, s.group_scores, j.cases_skipped, s.case_verdicts
                               FROM coding_submission s LEFT JOIN coding_grading_jobs j USING(submission_id) WHERE s.attempt_id=(SELECT attempt_id FROM coding_attempt WHERE session_id=%s AND slot=%s)
                               ORDER BY s.submission_id""", (s["session_id"], slot)).fetchall()
        items.append({"slot": slot, "problem": public_problem(conn, pid, ver), "language": lang, "finished": en_at is not None, "last_code": last,
                      "submissions": [{"id": x[0], "at": x[1].isoformat(), "language": x[2], "status": x[4], "groups": _with_skipped(x[5], x[7]), "skipped": x[6] or 0,
                                       "cases": _public_cases(x[7]) if x[4] == "done" else []} for x in subs]})
    w = conn.execute("SELECT ended_at FROM coding_attempt WHERE session_id=%s AND slot=2 AND ended_at IS NOT NULL", (s["session_id"],)).fetchone()
    waiting = bool(w) and len(atts) < 3
    return {"started": True, "locked": s["status"] != "active", "remaining_seconds": remaining_seconds(s, w[0] if waiting else None), "prep_stage": prep_stage(conn, aid) if waiting else None,
            "title": conn.execute("SELECT p.public_title FROM job_postings p JOIN applications a USING(posting_code) WHERE a.application_id=%s", (aid,)).fetchone()[0], "minutes": s["minutes"], "slots": items, "preparing_slot3": bool(waiting),
            "languages": _langs(conn, aid), "notes": notes(), "demo_fill": demo_fill_allowed(conn, aid)}


def demo_fill_allowed(conn: psycopg.Connection, aid: int) -> bool:
    """시험 모드 전용 '모범 답안 채우기'(11-24 계정주): 설정 test_mode 가 켜져 있고 시험 지원 건일 때만. 운영에서는 언제나 false."""
    if not settings().get("test_mode"):
        return False
    r = conn.execute("SELECT is_test FROM applications WHERE application_id=%s", (aid,)).fetchone()
    return bool(r and r[0])


def demo_fill_code(conn: psycopg.Connection, aid: int, slot: int, language: str) -> dict:
    """시험 모드 전용: 그 문항의 검증된 정답 코드를 돌려준다(화면이 한 자씩 편집기에 친다). 점수·제출과 무관하다.
    CT-34(지원자에게 정답 코드 0건)는 운영에서 지킨다: 시험 모드가 아니거나 시험 지원 건이 아니면 NOT_FOUND."""
    if not demo_fill_allowed(conn, aid):
        raise CodingError("NOT_FOUND", "없는 기능입니다")
    if language not in ("python", "java"):
        raise CodingError("LANGUAGE", "사용할 수 없는 언어입니다")
    _, a = _attempt(conn, aid, slot, writable=False)
    row = conn.execute(f"SELECT answer_{language} FROM coding_problem WHERE problem_id=%s AND version=%s", (a["problem_id"], a["version"])).fetchone()
    if not row or not row[0]:
        raise CodingError("NO_CODE", "이 언어의 모범 코드가 없습니다")
    return {"language": language, "code": row[0]}


def demo_fill_note(conn: psycopg.Connection, aid: int, slot: int, language: str) -> dict:
    """시험 모드 전용: 정답 코드를 외부 모델이 읽고 코드 설명(접근 방법·복잡도·경계값)을 쓴다. 저장·점수와 무관하고, 화면이 한 자씩 칸에 친다.
    코딩 문제는 0급 단위 코드 문서에서 나오므로 외부로 보내도 R4 에 걸리지 않는다. 개인정보 검사는 라우터가 한다(R5)."""
    from app.llm import router
    from app.prompts import s1 as P
    from app.s1 import review as RV, sanitize as Z
    code = demo_fill_code(conn, aid, slot, language)["code"]          # 같은 조건(시험 모드·시험 지원 건)을 여기서 검사한다
    _, a = _attempt(conn, aid, slot, writable=False)
    title, statement = conn.execute("SELECT title, statement FROM coding_problem WHERE problem_id=%s AND version=%s", (a["problem_id"], a["version"])).fetchone()
    lim = cfg()["note_max_chars"]
    prompt = P.DEMO_NOTE.format(max_chars=lim, title=Z.escape_tags(title or ""), statement=Z.escape_tags(statement or ""), lang=language, code=Z.escape_tags(code))
    note = ""
    for attempt in (1, 2):                                            # 11-25: 응답을 JSON 으로 못 읽으면 한 번 더(그래도 안 되면 설명 없이)
        try:
            out = router.call(conn, 0, None, "s1_demo_note", prompt, 3, pii=RV.pii_of(conn, aid), max_tokens=1500, meta={"slot": slot},
                              coding_app=aid, node="demo_note", attempt=attempt)
        except router.AuthError:
            raise
        except Exception:  # noqa: BLE001
            continue
        note = str(out.get("note") or "").strip()
        if note:
            break
    if not note:
        raise CodingError("NO_NOTE", "코드 설명을 만들지 못했습니다")
    return {"note": note[:lim]}


def _with_skipped(groups: list | None, verdicts: list | None) -> list:
    """그룹별 통과 수에 '실행하지 않음' 수를 더한다(조기 중단으로 건너뛴 케이스, N70). 판정의 개수만 쓴다."""
    skipped: dict[int, int] = {}
    for v in verdicts or []:
        if v.get("verdict") == "skipped":
            skipped[v["group"]] = skipped.get(v["group"], 0) + 1
    return [{"group": g["group"], "label": GROUP_LABELS[g["group"] - 1] if 0 < g["group"] <= len(GROUP_LABELS) else "", "passed": g["passed"], "total": g["total"],
             "not_run": skipped.get(g["group"], 0)} for g in (groups or [])]


def prep_stage(conn: psycopg.Connection, aid: int) -> int:
    """3번 준비 화면의 단계(UI-156): 0 결과 정리 → 1 코드 리뷰 → 2 출제 → 3 검증. 호출 기록에서 읽는다(진행 표시일 뿐이다)."""
    nodes = [r[0] for r in conn.execute("SELECT node FROM coding_llm_call WHERE application_id=%s", (aid,)).fetchall()]
    if "generate" in nodes:
        return 3
    if "hyde" in nodes or nodes.count("review") >= 2:
        return 2
    if "review" in nodes or "agent" in nodes:
        return 1
    return 0


GROUP_LABELS = ["최소·경계", "작음", "중간", "큼", "최대"]


def result_view(conn: psycopg.Connection, aid: int) -> dict:
    """코딩 결과 화면(UI-159): 전체 통과 수, 문항별 표, 문항마다 그룹별 결과, 풀이 시간(3번 준비 시간 제외). 등급·환산 점수·정답·케이스 입력·기대 출력·리뷰·화상 난이도는 없다."""
    s = _session(conn, aid)
    if not s:
        raise CodingError("NOT_STARTED", "코딩 테스트를 시작하지 않았습니다")
    expire_if_needed(conn, aid)
    s = _session(conn, aid)
    atts = conn.execute("SELECT attempt_id, slot, problem_id, version, ended_at FROM coding_attempt WHERE session_id=%s ORDER BY slot", (s["session_id"],)).fetchall()
    done3 = any(a[1] == 3 and a[4] is not None for a in atts)
    if s["status"] == "active" and not done3:
        raise CodingError("NOT_FINISHED", "아직 코딩 테스트가 끝나지 않았습니다")
    rows, passed_all, total_all = [], 0, 0
    for attempt_id, slot, pid, ver, _ in atts:
        title = conn.execute("SELECT title FROM coding_problem WHERE problem_id=%s AND version=%s", (pid, ver)).fetchone()[0]
        subs = conn.execute("""SELECT s.language, s.group_scores, j.cases_skipped, j.status FROM coding_submission s LEFT JOIN coding_grading_jobs j USING(submission_id)
                               WHERE s.attempt_id=%s ORDER BY s.submission_id""", (attempt_id,)).fetchall()
        last = next((x for x in reversed(subs) if x[3] == "done"), None)
        gs = (last[1] if last else []) or []
        p, t = sum(g["passed"] for g in gs), sum(g["total"] for g in gs) or cfg()["groups"] * cfg()["sample_per_group"]
        passed_all, total_all = passed_all + p, total_all + t
        rows.append({"slot": slot, "title": title, "language": last[0] if last else None, "submissions": len(subs), "passed": p, "total": t,
                     "groups": [{"group": g["group"], "label": GROUP_LABELS[g["group"] - 1], "passed": g["passed"], "total": g["total"]} for g in gs], "not_run": int(last[2] or 0) if last else 0})
    end = s["ended_at"] or _now()
    wait = (s["deadline_at"] - (s["started_at"] + timedelta(minutes=s["minutes"]))).total_seconds()          # 3번 준비 대기만큼 마감이 미뤄졌다
    solve_min = max(0, round(((end - s["started_at"]).total_seconds() - max(wait, 0)) / 60))
    return {"passed": passed_all, "total": total_all, "rows": rows, "solve_minutes": solve_min, "finalized": s["status"] == "finished"}


def _langs(conn: psycopg.Connection, aid: int) -> list[str]:
    r = conn.execute("SELECT p.coding_langs FROM job_postings p JOIN applications a USING(posting_code) WHERE a.application_id=%s", (aid,)).fetchone()
    langs = list(r[0]) if r and r[0] else []
    pol = conn.execute("SELECT coding_langs FROM hiring_policy WHERE id=1").fetchone()[0]
    langs = langs or list(pol or [])
    coding = [n.lower() for (n,) in conn.execute("SELECT name FROM skills WHERE is_coding_lang ORDER BY skill_id").fetchall()]   # APP-36e: 언어 선택지는 사전의 is_coding_lang 에서 나온다
    langs = [l for l in coding if l in {x.lower() for x in langs}]
    import shutil
    return [l for l in langs if l != "java" or shutil.which("javac")]          # JDK 가 없으면 Java 버튼을 숨긴다(T-CT-29)


def notes() -> list[str]:
    c = cfg()
    return [f"Python {c['python_version_note']} · Java {c['java_version_note']}", f"Python 재귀 한도 {c['recursion_limit']}, Java 스택 {c['java_stack_mb']}MB",
            "제한 시간은 문제마다 정해져 있습니다(케이스마다 적용).", "부분 점수: 그룹 5개 × (그룹 통과 비율 × 20점)"]


# ------------------------------------------------------------------ 시간·잠금
def expire_if_needed(conn: psycopg.Connection, aid: int) -> bool:
    """시간이 끝났으면 마지막 저장 코드를 자동 제출하고 입력을 잠근다(CT-31, 여러 번 불려도 같다)."""
    s = _session(conn, aid)
    if not s or s["status"] != "active" or _now() < s["deadline_at"]:
        return False
    # 3번 준비 대기 중에는 시계가 서 있으므로 deadline 이 넘어도 만료가 아니다
    if conn.execute("SELECT 1 FROM coding_attempt WHERE session_id=%s AND slot=2 AND ended_at IS NOT NULL", (s["session_id"],)).fetchone() and \
       conn.execute("SELECT count(*) FROM coding_attempt WHERE session_id=%s", (s["session_id"],)).fetchone()[0] < 3:
        return False
    for aid_, slot, lang, last, ended in conn.execute("SELECT attempt_id, slot, language, last_code, ended_at FROM coding_attempt WHERE session_id=%s ORDER BY slot", (s["session_id"],)).fetchall():
        if ended is None:
            if last and lang and not conn.execute("SELECT 1 FROM coding_submission WHERE attempt_id=%s AND code=%s", (aid_, last)).fetchone():
                _enqueue(conn, aid_, lang, last, None, auto=True)
            conn.execute("UPDATE coding_attempt SET ended_at=now() WHERE attempt_id=%s AND ended_at IS NULL", (aid_,))
    conn.execute("UPDATE coding_session SET status='locked', ended_at=now() WHERE session_id=%s AND status='active'", (s["session_id"],))
    return True


def _attempt(conn: psycopg.Connection, aid: int, slot: int, *, writable: bool = True) -> tuple[dict, dict]:
    s = _session(conn, aid)
    if not s:
        raise CodingError("NOT_STARTED", "코딩 테스트를 시작하지 않았습니다")
    expire_if_needed(conn, aid)
    s = _session(conn, aid)
    r = conn.execute("SELECT attempt_id, slot, problem_id, version, language, ended_at FROM coding_attempt WHERE session_id=%s AND slot=%s", (s["session_id"], slot)).fetchone()
    if not r:
        raise CodingError("NO_SLOT", "아직 배정되지 않은 문항입니다")
    a = dict(zip(("attempt_id", "slot", "problem_id", "version", "language", "ended_at"), r))
    if writable and (s["status"] != "active" or a["ended_at"] is not None):
        raise CodingError("LOCKED", "시간이 끝났거나 이미 끝낸 문항입니다")
    return s, a


def save_code(conn: psycopg.Connection, aid: int, slot: int, language: str, code: str) -> None:
    _, a = _attempt(conn, aid, slot)
    if language not in ("python", "java"):
        raise CodingError("LANGUAGE", "지원하지 않는 언어입니다")
    conn.execute("UPDATE coding_attempt SET language=%s, last_code=%s, last_saved_at=now() WHERE attempt_id=%s", (language, code, a["attempt_id"]))


# ------------------------------------------------------------------ 제출·채점
def _enqueue(conn: psycopg.Connection, attempt_id: int, language: str, code: str, note: str | None, auto: bool = False) -> int:
    # 코드 설명 경고(12-02): 낱말 포함이 아니라 리뷰와 같은 문장 꼴 검사로 판단한다. 표시된 설명은 리뷰·난이도 판정에 넣지 않는다(review.py·finalize.py)
    suspect = bool(note) and bool(suspect_phrases([note]))
    sub = conn.execute("INSERT INTO coding_submission(attempt_id,language,code,note,note_suspect,auto) VALUES(%s,%s,%s,%s,%s,%s) RETURNING submission_id",
                       (attempt_id, language, code, (note or None), suspect, auto)).fetchone()[0]
    conn.execute("INSERT INTO coding_grading_jobs(submission_id,status) VALUES(%s,'queued')", (sub,))
    _pool().submit(grade_job, sub)
    return sub


def submit(conn: psycopg.Connection, aid: int, slot: int, language: str, code: str, note: str | None = None) -> dict:
    _, a = _attempt(conn, aid, slot)
    if language not in ("python", "java") or language not in _langs(conn, aid):
        raise CodingError("LANGUAGE", "사용할 수 없는 언어입니다")
    if not code.strip():
        raise CodingError("EMPTY", "코드가 비어 있습니다")
    if len(code) > cfg()["max_code_chars"]:
        raise CodingError("TOO_LONG", "코드가 너무 깁니다")
    if note and len(note) > cfg()["note_max_chars"]:
        raise CodingError("NOTE_TOO_LONG", f"코드 설명은 {cfg()['note_max_chars']}자까지입니다")
    conn.execute("UPDATE coding_attempt SET language=%s, last_code=%s, last_saved_at=now() WHERE attempt_id=%s", (language, code, a["attempt_id"]))
    return {"submission_id": _enqueue(conn, a["attempt_id"], language, code, note)}


def grade_job(submission_id: int) -> None:
    """채점 작업 한 건(작업 큐 스레드에서 돈다). 결과를 coding_submission·coding_grading_jobs 에 쓴다. done 뒤에는 바뀌지 않는다."""
    with psycopg.connect(database_url(), autocommit=True) as c:
        try:
            c.execute("UPDATE coding_grading_jobs SET status='running', started_at=now(), attempts=attempts+1 WHERE submission_id=%s AND status='queued'", (submission_id,))
            r = c.execute("""SELECT s.language, s.code, p.problem_id, p.version, p.mode, p.java_call, p.time_limit_ms FROM coding_submission s JOIN coding_attempt a USING(attempt_id)
                             JOIN coding_problem p ON p.problem_id=a.problem_id AND p.version=a.version WHERE s.submission_id=%s""", (submission_id,)).fetchone()
            lang, code, pid, ver, mode, call, limits = r
            cases = [{"case_no": x[0], "size_group": x[1], "input": x[2], "expected": x[3]} for x in
                     c.execute("SELECT case_no,size_group,input,expected FROM coding_case WHERE problem_id=%s AND version=%s AND in_grading_set ORDER BY case_no", (pid, ver)).fetchall()]
            with _LIVE_LOCK:
                _LIVE[submission_id] = {"total": len(cases), "done": {}}

            def on_case(v: dict) -> None:
                with _LIVE_LOCK:
                    live = _LIVE.get(submission_id)
                    if live is not None:
                        live["done"][v["case_no"]] = v

            res = runner.grade(lang, mode, code, cases, limit_ms=int(limits[lang]), java_call=call, on_case=on_case)
            with c.transaction():
                c.execute("UPDATE coding_submission SET case_verdicts=%s, group_scores=%s, partial_score=%s WHERE submission_id=%s",
                          (Jsonb(res["case_verdicts"]), Jsonb(res["group_scores"]), res["partial_score"], submission_id))
                c.execute("UPDATE coding_grading_jobs SET status='done', finished_at=now(), cases_total=%s, cases_run=%s, cases_skipped=%s, elapsed_ms=%s, error=%s WHERE submission_id=%s",
                          (len(cases), res["cases_run"], res["cases_skipped"], res["elapsed_ms"], res["compile_error"], submission_id))
        except Exception as e:  # noqa: BLE001
            c.execute("UPDATE coding_grading_jobs SET status='failed', finished_at=now(), error=%s WHERE submission_id=%s AND status IN('queued','running')", (f"{type(e).__name__}: {e}"[:300], submission_id))
        finally:
            with _LIVE_LOCK:
                _LIVE.pop(submission_id, None)


def submission_view(conn: psycopg.Connection, aid: int, sid: int) -> dict:
    """지원자에게 가는 제출 결과: 전체·그룹별 통과 수뿐이다(CT-S03·34)."""
    r = conn.execute("""SELECT s.submission_id, j.status, s.partial_score, s.group_scores, j.cases_skipped, j.error, s.language, s.case_verdicts FROM coding_submission s
                        JOIN coding_attempt a USING(attempt_id) JOIN coding_session cs USING(session_id) LEFT JOIN coding_grading_jobs j USING(submission_id)
                        WHERE s.submission_id=%s AND cs.application_id=%s""", (sid, aid)).fetchone()
    if not r:
        raise CodingError("NOT_FOUND", "제출이 없습니다")
    out = {"id": r[0], "status": r[1], "language": r[6]}
    if r[1] == "done":
        gs = r[3] or []
        out.update(passed=sum(g["passed"] for g in gs), total=sum(g["total"] for g in gs), groups=[{"group": g["group"], "passed": g["passed"], "total": g["total"]} for g in gs],
                   not_run=int(r[4] or 0), compile_error=bool(r[5]), cases=_public_cases(r[7]))
    elif r[1] in ("queued", "running"):
        with _LIVE_LOCK:
            live = _LIVE.get(r[0])
            done = list(live["done"].values()) if live else []          # 끝난 순서 그대로(화면은 앞에서부터 한 칸씩 이어 채운다)
            total = live["total"] if live else 0
        out["progress"] = {"done": len(done), "total": total, "cases": [VERDICT_PUBLIC.get(v.get("verdict"), "error") for v in done]}
    elif r[1] in ("failed", "timeout"):
        out["message"] = "채점 중 오류가 났습니다. 다시 제출해 주세요."
    return out


def run_sample(conn: psycopg.Connection, aid: int, slot: int, language: str, code: str) -> dict:
    """예제 실행(점수와 무관). 예제와 그 기대 출력만 쓴다. 시험 판은 서버에서 돌린다(브라우저 실행은 판매용에서)."""
    _, a = _attempt(conn, aid, slot, writable=False)
    mode, call, limits, meta = conn.execute("SELECT mode, java_call, time_limit_ms, meta FROM coding_problem WHERE problem_id=%s AND version=%s", (a["problem_id"], a["version"])).fetchone()
    import json
    cases = []
    for n, sm in enumerate(meta.get("samples", []), 1):
        inp = sm["input"] if mode == "stdin" else json.dumps(sm["args"])
        cases.append({"case_no": n, "size_group": 1, "input": inp, "expected": sm["output"]})
    prep = runner.Prepared(language, mode, code, call)
    try:
        if prep.compile_error:
            return {"compile_error": prep.compile_error, "results": []}
        out = []
        for c in cases:
            v, o, ms = prep.run(c["input"], int(limits[language]) / 1000.0 + (cfg()["java_startup_allowance_seconds"] if language == "java" else 0))
            out.append({"no": c["case_no"], "verdict": ("pass" if runner.same(c["expected"], o, mode) else "wrong") if v == "ok" else v, "output": (o or "")[:500], "expected": c["expected"], "ms": ms})
        return {"compile_error": None, "results": out}
    finally:
        prep.close()


# ------------------------------------------------------------------ 문항 끝내기
def finish_slot(conn: psycopg.Connection, aid: int, slot: int) -> dict:
    """문항을 끝낸다. 마지막 저장 코드가 아직 제출되지 않았으면 그 코드로 자동 제출한다. 돌려주는 값: {slot, session_done}."""
    s, a = _attempt(conn, aid, slot)
    row = conn.execute("SELECT language, last_code FROM coding_attempt WHERE attempt_id=%s", (a["attempt_id"],)).fetchone()
    if row[1] and row[0] and not conn.execute("SELECT 1 FROM coding_submission WHERE attempt_id=%s AND code=%s", (a["attempt_id"], row[1])).fetchone():
        _enqueue(conn, a["attempt_id"], row[0], row[1], None, auto=True)
    conn.execute("UPDATE coding_attempt SET ended_at=now() WHERE attempt_id=%s AND ended_at IS NULL", (a["attempt_id"],))
    return {"slot": slot, "session_id": s["session_id"], "last": slot == 3}


def wait_grading(conn: psycopg.Connection, session_id: int, timeout: float | None = None) -> bool:
    """세션의 제출이 모두 채점될 때까지 기다린다(그래프 노드와 시험용)."""
    import time
    end = time.time() + (timeout or cfg()["grading_target_seconds"] * 3)
    while time.time() < end:
        n = conn.execute("""SELECT count(*) FROM coding_grading_jobs j JOIN coding_submission s USING(submission_id) JOIN coding_attempt a USING(attempt_id)
                            WHERE a.session_id=%s AND j.status IN('queued','running')""", (session_id,)).fetchone()[0]
        if n == 0:
            return True
        time.sleep(0.3)
    return False

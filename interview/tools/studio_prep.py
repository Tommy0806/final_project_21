"""LangGraph Studio 에서 그래프를 하나씩 돌릴 때 필요한 준비를 돕는다(STUDIO-MANUAL.md).
DB 는 환경변수 DATABASE_URL 하나만 쓴다(Studio 와 같은 데모 DB). 쓰기 명령(doc·at·coding)은 그 DB 를 실제로 바꾼다.

    python tools/studio_prep.py ids                       # 지금 쓸 수 있는 번호(문서 작업·공고·지원 건·세션·보고서) 보기   [읽기만]
    python tools/studio_prep.py doc ../2611.24681v1.pdf   # 문서 작업 한 건 만들기 → d_document 입력 출력        [쓰기]
    python tools/studio_prep.py staffing <run_id> [BE]    # 인력 요청 재개 값(JSON) 만들기                         [읽기만]
    python tools/studio_prep.py at <공고 코드> <T+일>      # 공고 날짜를 옮겨 '오늘 = 접수 마감 + N일'로 만들기(test_clock.shift_to, 기록 남음) [쓰기]
    python tools/studio_prep.py coding <application_id>   # 코딩 세션 만들기(지원자가 '시작'을 누른 것) → s1 입력   [쓰기]
"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402

from app.settings import database_url  # noqa: E402

ADMIN_LOGIN = "kim.hr"


def _db() -> psycopg.Connection:
    return psycopg.connect(database_url(), autocommit=True)


def _admin(c) -> int:
    r = c.execute("SELECT account_id FROM admin_accounts WHERE login_id=%s", (ADMIN_LOGIN,)).fetchone()
    if not r:
        sys.exit(f"관리자 계정 {ADMIN_LOGIN} 이 없습니다(tools/seed_demo.py 를 먼저)")
    return r[0]


def _print(title: str, obj) -> None:
    print(f"\n== {title}")
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def ids() -> None:
    with _db() as c:
        print("관리자 account_id =", _admin(c), f"({ADMIN_LOGIN})  ← 재개 값의 admin·decided_by 에 넣는다")
        print("\n[문서 작업 doc_runs]")
        for r in c.execute("SELECT run_id,status,file_name,created_at::timestamp(0) FROM doc_runs ORDER BY run_id DESC LIMIT 8").fetchall():
            print("  run_id=%s  %-18s %s  %s" % r)
        print("\n[공고] T+일 = 오늘이 접수 마감에서 며칠 지났는가(7: 1차 시작, 14: 1차 확정, 35: 전형 마감, 42: 발표)")
        for r in c.execute("""SELECT posting_code, job_family, status, round(extract(epoch FROM now()-apply_until)/86400.0, 1)
                              FROM job_postings ORDER BY posting_code""").fetchall():
            print("  %-10s %-5s %-6s T%+.1f" % (r[0], r[1], r[2], float(r[3]) if r[3] is not None else float("nan")))
        print("\n[지원 건] 상태: submitted(1차 전) → coding_waiting(코딩 대기) → coding(화상 대기) → interview → interview_done …")
        for r in c.execute("""SELECT a.application_id, a.posting_code, a.status,
                                     (SELECT max(session_id) FROM coding_session s WHERE s.application_id=a.application_id),
                                     (SELECT max(session_id) FROM interview_session s WHERE s.application_id=a.application_id),
                                     (SELECT max(report_id) FROM final_report r WHERE r.application_id=a.application_id),
                                     (SELECT coalesce(max(version),0) FROM final_report r WHERE r.application_id=a.application_id)
                              FROM applications a ORDER BY a.application_id""").fetchall():
            print("  application_id=%-4s %-10s %-16s 코딩 session=%s  화상 session=%s  보고서 report_id=%s (마지막 판 %s)" % r)


def doc(path: str) -> None:
    from app.d import runs
    p = pathlib.Path(path)
    raw = p.read_bytes()
    with _db() as c:
        r = runs.upload(c, _admin(c), p.name, raw)
    _print("d_document 입력(Input)", {"run_id": r["run_id"]})
    if r["duplicate_of"]:
        print(f"(같은 파일을 전에 올린 적이 있습니다: run_id={r['duplicate_of']}. 새 실행으로 처리됩니다)")


def staffing(run_id: str, dept: str = "BE") -> None:
    """test_e2e_paper 와 같은 결정: 제안 첫 요청을 고른 직무의 신입 1·주니어 1, 한 공고로 묶기(총인원 2~10명 규칙)."""
    from datetime import datetime, timedelta

    from app.d import runs
    with _db() as c:
        admin = _admin(c)
        sv = runs.staffing_view(c, int(run_id))
    prop = sv["llm_proposal"]
    print("LLM 이 제안한 직무:", [x.get("dept") for x in prop["requests"]])
    req = dict(prop["requests"][0], dept=dept, headcount={"신입": 1, "주니어": 1, "시니어": 0}, split="bundle")
    req["requirements"] = [dict(q) for q in req.get("requirements") or []]
    must = next((q for q in req["requirements"] if q.get("kind") == "필수"), None)
    if must is None:
        must = {"kind": "필수", "levels": [], "text": "요청을 받아 처리하고 결과를 저장해 본 경험이 있다."}
        req["requirements"].append(must)
    for lv in ("신입", "주니어"):
        if not any(q.get("kind") == "필수" and lv in (q.get("levels") or []) for q in req["requirements"]):
            must["levels"] = list(must.get("levels") or []) + [lv]
    final = {**prop, "requests": [req], "coding_langs": ["python", "java"], "coding_minutes": 90,
             "apply_until": (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%S")}
    _print("인력 요청 대기(staffing_review) 재개 값 — Studio 의 Resume 칸에 그대로 붙인다", {"kind": "confirm", "admin": admin, "final": final})


def at(code: str, k: str) -> None:
    """test_e2e.World.at 과 같은 계산: 공고 날짜 7개를 함께 옮겨 '지금 = 접수 마감 + k일'이 되게 한다.
    날짜는 직접 쓰지 않고 app/service/test_clock.shift_to 로 옮긴다(시험 모드 검사·공고 잠금·test_clock_advances 기록이 관리자 화면 버튼과 같다).
    날짜 작업(signals.daily)은 돌리지 않는다: Studio 에서 그래프를 하나씩 손으로 돌린다."""
    from app.service import test_clock
    with _db() as c:
        try:
            r = test_clock.shift_to(c, code, float(k), _admin(c))
        except test_clock.AdvanceRefused as e:
            sys.exit(f"{e.code}: {e}")
        except LookupError:
            sys.exit(f"공고 {code} 가 없습니다")
    print(f"{code}: 지금 = 접수 마감 T{float(k):+.1f}일 (기록 advance_id={r['advance_id']}, 단계 {r['step']})")


def coding(aid: str) -> None:
    from app.s1 import session
    with _db() as c:
        r = session.start(c, int(aid))
    _print("s1_coding 입력(Input)", {"application_id": int(aid), "session_id": r["session_id"]})


if __name__ == "__main__":
    cmds = {"ids": ids, "doc": doc, "staffing": staffing, "at": at, "coding": coding}
    if len(sys.argv) < 2 or sys.argv[1] not in cmds:
        print(__doc__)
        sys.exit(2)
    cmds[sys.argv[1]](*sys.argv[2:])

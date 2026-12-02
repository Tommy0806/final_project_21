"""11단계 E2E: 문서 한 장에서 최종 발표·삭제까지 한 줄로 돈다(가짜 LLM·가짜 음성). 날짜는 기다리지 않고 공고 날짜를 옮겨 지나가게 한다.
사람이 하는 결정(1차·최종)은 시험이 관리자 API 로 대신 누른다. 신호(T+7·T+14·T+35·T+42·보관)는 daily 한 곳을 부른다(R2: 예약 작업은 "날짜가 됐다"만 알린다)."""
import json
import pathlib
import time

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api import auth
from app.graph.runner import S2Runner
from app.jobs import signals
from app.main import create_app
from app.service.orchestrator import Orchestrator
from app.tts import provider as tts
from conftest import DB, _cleanup
from test_accounts_apps import FIX, purge_accounts
from test_d_agent import cleanup as d_cleanup, denv, make_pdf  # noqa: F401
from test_d_api import upload as d_upload, wait_stage

PDFS = [p for p in sorted((FIX / "pdf").glob("JP-BE-*.pdf")) if "강도현" not in p.name][:7]                                # 백엔드 지원자 7명(강도현 PDF 는 일부러 입력 오류를 넣은 자료라 뺀다)
ADMIN = ("e2e.hr", "pw-1234")
PUBLISH_REGEN = 0                                                                                                    # 게시 거절 때 "다시 생성" 횟수(실제 LLM 판만 늘린다)
TO = {"stage": 180, "prep": 240, "grade": 240, "after_coding": 240, "iv": 120, "after_iv": 240, "report": 120}      # 기다리는 시간(초). 실제 LLM E2E 는 더 길게 바꾼다


class World:
    """한 시나리오가 쓰는 것들: 관리자 클라이언트, 지원자 클라이언트들, 공고 코드, 시간 이동."""

    def __init__(self, db, orch, runner):
        self.db, self.orch, self.runner = db, orch, runner
        self.admin = self.client()
        self.people: dict[str, dict] = {}
        self.codes: list[str] = []

    def client(self) -> TestClient:
        c = TestClient(create_app(self.orch, start_watcher=False))
        c.__enter__()
        return c

    # ---- 시간: 공고 날짜 7개를 한꺼번에 옮겨 T+k 에 서게 한다(서버는 DB 시각 now() 와 비교한다)
    k = -3.0                                                                                      # 지금은 T-3일(접수 마감 3일 전)

    def at(self, k: float) -> None:
        delta = (k - self.k) * 86400
        self.db.execute("UPDATE applicant_notice SET sent_at = sent_at - make_interval(secs => %s) WHERE sent_at IS NOT NULL", (delta,))        # 이미 기록된 시각도 같은 만큼 지난 것으로 한다
        self.db.execute("""UPDATE applications SET retain_until = retain_until - make_interval(secs => %s), withdrawn_at = withdrawn_at - make_interval(secs => %s)
                           WHERE posting_code = ANY(%s)""", (delta, delta, self.codes))
        self.k = k
        for code in self.codes:
            self.db.execute("""UPDATE job_postings SET
                 edit_until=edit_until - d.delta, screen_start_at=screen_start_at - d.delta, screen_due_at=screen_due_at - d.delta, exam_from=exam_from - d.delta,
                 close_at=close_at - d.delta, announce_at=announce_at - d.delta, apply_until=apply_until - d.delta
               FROM (SELECT apply_until - (now() - make_interval(secs => %s)) AS delta FROM job_postings WHERE posting_code=%s) d WHERE posting_code=%s""",
                            (k * 86400, code, code))

    def tick(self) -> dict:
        """예약 작업이 날짜를 보고 한 번 돈다."""
        return signals.daily(self.db, self.orch.rd, graphs=self.runner.s3, notice=self.runner.notice_g, s0=self.runner.s0, s1=self.runner.s1,
                             close=self.runner.close_g, s2=self.runner)


def wipe(db, codes) -> None:
    """시험이 만든 것을 모두 지운다. 순서: 개정 사본·초안(지원 건을 가리킨다) → 지원 건과 평가 기록 → 문서·공고 → 계정."""
    ids = [r[0] for r in db.execute("SELECT application_id FROM applications WHERE posting_code = ANY(%s)", (list(codes),)).fetchall()]
    db.execute("ALTER TABLE resume_revisions DISABLE TRIGGER resume_revisions_append")
    db.execute("DELETE FROM resume_revisions WHERE application_id = ANY(%s)", (ids,))
    db.execute("ALTER TABLE resume_revisions ENABLE TRIGGER resume_revisions_append")
    db.execute("ALTER TABLE posting_levels DISABLE TRIGGER posting_levels_lock")
    db.execute("DELETE FROM posting_levels WHERE posting_code = ANY(%s)", (list(codes),))
    db.execute("ALTER TABLE posting_levels ENABLE TRIGGER posting_levels_lock")
    db.execute("DELETE FROM validation_log")
    db.execute("DELETE FROM application_drafts")
    _cleanup(db, tuple(codes))
    d_cleanup(db)
    purge_accounts(db)


@pytest.fixture()
def world(denv, monkeypatch):  # noqa: F811
    db = denv.c
    sent: list = []
    tts.set_backend(lambda text: (sent.append(text), b"ID3-fake-mp3-bytes")[1])
    monkeypatch.setenv("NOTICE_TEST_TO", "inbox@test.local")
    from app.service import notices
    mails: list = []
    notices.set_sender(lambda to, subject, body: mails.append((to, subject, body)))
    runner = S2Runner(DB, ce_fn=lambda q, a: 0.9)
    orch = Orchestrator(runner)
    orch.rd.flushdb()
    purge_accounts(db)
    db.execute("INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES(%s,%s,'E2E담당') ON CONFLICT(login_id) DO UPDATE SET password_hash=excluded.password_hash", (ADMIN[0], auth.hash_password(ADMIN[1])))
    w = World(db, orch, runner)
    w.mails, w.sent, w.corpus_dir = mails, sent, denv.dir
    assert w.admin.post("/api/admin/login", json={"login_id": ADMIN[0], "password": ADMIN[1]}).status_code == 200
    yield w
    try:
        for c in [w.admin] + [p["c"] for p in w.people.values()]:
            c.__exit__(None, None, None)
    finally:
        notices.set_sender(None)
        tts.set_backend(None)
        orch.close()
        runner.close()
        wipe(db, w.codes)                                                                  # 문서 실행 기록이 관리자 계정을 가리킨다: 먼저 지운다
        purge_accounts(db)
        db.execute("DELETE FROM admin_accounts WHERE login_id=%s", (ADMIN[0],))


# ------------------------------------------------------------------------------------------------------------------ 1. 문서 → 공고
def publish_postings(w: World) -> list[str]:
    c = w.admin
    rid = d_upload(c)
    wait_stage(c, rid, "확인 대기", TO["stage"])
    assert c.post(f"/api/admin/doc-runs/{rid}/confirm").status_code == 200
    wait_stage(c, rid, "인력 요청 대기", TO["stage"])
    sv = c.get(f"/api/admin/staffing/{rid}").json()
    be = dict(sv["llm_proposal"]["requests"][0], dept="BE", headcount={"신입": 1, "주니어": 1, "시니어": 0}, split="split")             # 나누기: 레벨마다 공고 하나씩
    fe = dict(be, dept="FE", headcount={"신입": 1, "주니어": 1, "시니어": 0}, split="bundle")                                          # 묶기: 한 공고에 두 레벨
    for r in (be, fe):                                                                                                  # 담당자가 레벨을 바꾸면 필수 요건의 레벨도 함께 고친다(레벨마다 필수 1개 이상, DOC-75)
        r["requirements"] = [dict(q) for q in r.get("requirements") or []]
        must = next((q for q in r["requirements"] if q.get("kind") == "필수"), None)
        if must is None:
            must = {"kind": "필수", "levels": [], "text": "요청을 받아 처리하고 결과를 저장해 본 경험이 있다."}
            r["requirements"].append(must)
        for lv in (l for l, n in r["headcount"].items() if n):
            if not any(q.get("kind") == "필수" and lv in (q.get("levels") or []) for q in r["requirements"]):
                must["levels"] = list(must.get("levels") or []) + [lv]
    final = {**sv["llm_proposal"], "requests": [be, fe], "coding_langs": ["python", "java"], "coding_minutes": 90}
    due = c.get("/api/admin/staffing/%d" % rid).json().get("default_apply_until") or None
    from datetime import datetime, timedelta
    final["apply_until"] = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%S")
    ok = c.post(f"/api/admin/staffing/{rid}/confirm", json={"final": final})
    assert ok.status_code == 201, ok.text
    assert ok.json()["count"] == 3                                                                                                     # 나누기 2 + 묶기 1
    codes = ok.json()["postings"]
    w.publish_log = []
    for code in codes:
        for attempt in range(PUBLISH_REGEN + 1):
            r = c.post(f"/api/admin/job-postings/{code}/publish")
            if r.status_code == 200:
                break
            chk = c.get(f"/api/admin/job-postings/{code}").json().get("check")
            w.publish_log.append({"code": code, "attempt": attempt, "status": r.status_code, "detail": r.json().get("detail"), "check": chk})
            if attempt < PUBLISH_REGEN:                                                                                 # 담당자가 점검 결과를 보고 "다시 생성"을 누른다
                c.post(f"/api/admin/job-postings/{code}/regenerate")
        assert r.status_code == 200, (code, w.publish_log)
    return codes


def test_E2E_step1_document_to_published_postings(world):
    w = world
    w.codes = publish_postings(w)
    rows = w.db.execute("SELECT posting_code, status, career_levels, level_mode FROM job_postings WHERE posting_code = ANY(%s) ORDER BY posting_code", (w.codes,)).fetchall()
    assert [r[1] for r in rows] == ["open"] * 3 and sorted(len(r[2]) for r in rows) == [1, 1, 2]
    assert {r[3] for r in rows} == {"split", "bundle"}
    ver = w.db.execute("SELECT DISTINCT corpus_version FROM job_postings WHERE posting_code = ANY(%s)", (w.codes,)).fetchall()
    assert len(ver) == 1 and ver[0][0].startswith("1110c+d")                                                            # 공고는 게시 시점의 새 판에 고정된다(R11)
    n_all, n_base, n_new = w.db.execute("""SELECT count(*), count(*) FILTER (WHERE doc_id NOT LIKE 'PRJ-SKYL%%' AND doc_id NOT LIKE 'HRQ-%%'),
                                           count(*) FILTER (WHERE doc_id LIKE 'PRJ-SKYL%%') FROM chunk_versions WHERE corpus_version=%s""", (ver[0][0],)).fetchone()
    assert n_base >= 2000 and n_new > 0                                                                                 # 새 판은 스냅샷 전체다: 이전 판의 청크도 있다(DB-21·22)


# ------------------------------------------------------------------------------------------------------------------ 2. 지원
FATES = ["alice", "bob", "cho", "dan", "eve", "fay", "gus"]


def pdf_upload(c, draft_id, p):
    r = c.post("/api/site/applications/pdf", data={"draft_id": draft_id}, files={"file": (p.name, p.read_bytes(), "application/pdf")})
    assert r.status_code == 202, r.text
    for _ in range(300):
        st = c.get(f"/api/site/applications/pdf/{draft_id}").json()
        if st["status"] in ("done", "failed"):
            return st
        time.sleep(0.5)
    raise AssertionError("추출 시간 초과")


def apply_all(w: World, code: str) -> None:
    for i, who in enumerate(FATES):
        c = w.client()
        r = c.post("/api/auth/test-start", json={"kind": "new"})
        assert r.status_code == 201, r.text
        d = c.post("/api/site/applications/drafts", json={"posting_code": code})
        assert d.status_code == 201, d.text
        did = d.json()["draft_id"]
        st = pdf_upload(c, did, PDFS[i])
        assert st["status"] == "done", st
        exp = json.loads((FIX / "pdf_expected" / (PDFS[i].stem + ".json")).read_text(encoding="utf-8"))              # 추출 오차는 TRD 가 인정한 부분: 확인·수정 단계에서 정답 값으로 고친다
        form = {k: exp.get(k) for k in ("pii", "educations", "awards", "careers", "certs", "trainings", "skills", "projects", "essays", "headline")}
        sv = c.put(f"/api/site/applications/drafts/{did}", json={"form": form, "consent_external": True})
        assert sv.status_code == 200, sv.text
        sub = c.post(f"/api/site/applications/drafts/{did}/submit", json={"consent_external": True})
        assert sub.status_code == 201, sub.text
        w.people[who] = {"c": c, "aid": sub.json()["application_id"], "pdf": PDFS[i].name}


def test_E2E_step1_2_publish_then_applicants_apply_and_edit_once(world):
    w = world
    w.codes = publish_postings(w)
    be_new = next(c for c in w.codes if w.db.execute("SELECT career_levels FROM job_postings WHERE posting_code=%s AND job_family='BE'", (c,)).fetchone() == (["신입"],))
    w.target = be_new
    apply_all(w, be_new)
    assert w.db.execute("SELECT count(*), count(DISTINCT candidate_id) FROM applications WHERE posting_code=%s AND status='submitted'", (be_new,)).fetchone() == (7, 7)
    # T+6 전에 한 번 수정
    a = w.people["alice"]
    got = a["c"].get(f"/api/site/applications/{a['aid']}").json()
    assert got["editable"] is True and got["revision"] == 1
    f = got["form"]
    f["essays"]["지원동기"] = (f["essays"].get("지원동기") or "") + " (제출 뒤 한 번 고쳤습니다.)"
    r = a["c"].put(f"/api/site/applications/{a['aid']}", json={"form": f})
    assert r.status_code == 200 and r.json()["revision"] == 2


# ------------------------------------------------------------------------------------------------------------------ 3~5. 1차 평가 · 결정 · 확정
SCORE_WORDS = ("score", "q3_scaled", "tech_score", "ai_label", "recommend", "추천", "JP-", "rank")                      # "점수" 낱말은 안내문("점수와 사유는 보이지 않습니다")에 나온다. 값이 보이는지는 아래 정규식이 본다


def my_apps_text(w, who) -> str:
    r = w.people[who]["c"].get("/api/me/applications")
    assert r.status_code == 200, r.text
    txt = json.dumps(r.json(), ensure_ascii=False)
    import re
    assert not re.search(r"점수\s*[:：]?\s*\d", txt), txt                                                              # 점수 값이 보이지 않는다
    return txt


def phase_screening(w: World) -> None:
    db, code, adm = w.db, w.target, w.admin
    aid = {k: v["aid"] for k, v in w.people.items()}
    # 3. T+7 1차 평가
    w.at(6.5)
    assert w.tick()["screen_start"] == 0                                                                                # 시각 전에는 평가가 시작되지 않는다
    w.at(7.1)
    assert w.tick()["screen_start"] == 7                                                                                # 지원서 7건 평가
    assert db.execute("SELECT count(DISTINCT application_id) FROM screening_evaluations WHERE application_id = ANY(%s)", (list(aid.values()),)).fetchone()[0] == 7
    assert w.tick()["screen_start"] == 0                                                                                # 같은 신호를 또 보내도 같다
    for who in w.people:                                                                                                 # 지원자 화면: 점수·판정·공고 코드 없음, "심사 중"
        txt = my_apps_text(w, who)
        assert not any(x in txt for x in SCORE_WORDS), txt
        assert "서류 심사 중" in txt, txt                                                                                 # 1차 확정(T+14) 전에는 "서류 심사 중"만 보인다(UI-132)
    # 4. 담당자 1차 결정
    def decide(who, d, reason=None):
        r = adm.post(f"/api/admin/postings/{code}/screen", json={"application_id": aid[who], "decision": d, **({"reason": reason} if reason else {})})
        assert r.status_code == 201, r.text
        return r.json()
    for who in ("alice", "bob", "cho", "dan"):
        decide(who, "pass")
    decide("eve", "hold", "더 보고 싶다")
    decide("fay", "pass")
    board = decide("fay", "fail")                                                                                        # 결정을 바꾼다: 마지막 값이 남는다
    assert board["board"]["counts"] == {"pass": 4, "fail": 1, "hold": 1, "undecided": 1}                                # gus 는 미결정
    assert db.execute("SELECT count(*) FROM screening_decisions WHERE application_id=%s", (aid["fay"],)).fetchone()[0] == 2     # 변경도 쌓인다(R10)
    # 기한 전에는 확정되지 않는다
    assert w.tick()["screen_due"] == 0
    assert {r[0] for r in db.execute("SELECT status FROM applications WHERE application_id = ANY(%s)", (list(aid.values()),)).fetchall()} == {"submitted"}
    # 5. T+14 1차 확정
    w.at(14.1)
    r = w.tick()
    assert r["screen_due"] == 7
    st = dict(db.execute("SELECT application_id, status FROM applications WHERE application_id = ANY(%s)", (list(aid.values()),)).fetchall())
    assert [st[aid[x]] for x in ("alice", "bob", "cho", "dan")] == ["coding_waiting"] * 4
    assert [st[aid[x]] for x in ("eve", "fay", "gus")] == ["screen_rejected"] * 3                                        # 보류·불합격·미결정 → 불합격
    kinds = db.execute("SELECT kind, count(DISTINCT application_id) FROM applicant_notice WHERE application_id = ANY(%s) AND status='sent' GROUP BY kind ORDER BY kind", (list(aid.values()),)).fetchall()
    assert kinds == [("exam_invite", 4), ("screen_fail", 3)]                                                              # 합격자에게 응시 안내, 나머지에게 불합격 안내
    assert len(w.mails) == 7 and all(m[0] == "inbox@test.local" for m in w.mails)                                         # 이메일은 시험 주소로만
    assert w.tick()["notices"]["created"] == 0 and len(w.mails) == 7                                                      # 신호를 또 보내도 같은 안내는 한 번


def test_E2E_step3_5_screening_decisions_and_first_round_confirmation(world):
    w = world
    w.codes = publish_postings(w)
    w.target = next(c for c in w.codes if w.db.execute("SELECT career_levels FROM job_postings WHERE posting_code=%s AND job_family='BE'", (c,)).fetchone() == (["신입"],))
    apply_all(w, w.target)
    phase_screening(w)


# ------------------------------------------------------------------------------------------------------------------ 6~7. 코딩 · 화상 · 불참 · 철회
from test_s1_session import answer as ref_answer, slot_problem  # noqa: E402
from test_s2_rule import scripted  # noqa: E402


def wait_for(fn, timeout=180, every=0.5, what=""):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        last = fn()
        if last:
            return last
        time.sleep(every)
    raise AssertionError(f"시간 초과 {what}: {last}")


def take_coding(w: World, who: str, *, wrong_slot1: bool = False) -> None:
    p = w.people[who]
    c, aid, db = p["c"], p["aid"], w.db
    assert c.post(f"/api/coding/{aid}/start").status_code == 200
    for slot in (1, 2, 3):
        if slot == 3:                                                                                                    # 3번은 1·2번 결과로 준비된다(에이전트·규칙 경로)
            wait_for(lambda: any(s["slot"] == 3 and s.get("problem") for s in c.get(f"/api/coding/{aid}/state").json()["slots"]), TO["prep"], what="3번 준비")
        pid = slot_problem(db, aid, slot)
        code = "print(0)\n" if (wrong_slot1 and slot == 1) else ref_answer(db, pid)
        assert c.put(f"/api/coding/{aid}/slots/{slot}/code", json={"language": "python", "code": code}).status_code == 200
        r = c.post(f"/api/coding/{aid}/slots/{slot}/submit", json={"language": "python", "code": code})
        assert r.status_code == 202, r.text
        sid = r.json()["submission_id"]
        wait_for(lambda: c.get(f"/api/coding/{aid}/submissions/{sid}").json().get("status") == "done", TO["grade"], what=f"{slot}번 채점")
        assert c.post(f"/api/coding/{aid}/slots/{slot}/finish").status_code == 200
    wait_for(lambda: db.execute("SELECT status FROM applications WHERE application_id=%s", (aid,)).fetchone()[0] == "coding", TO["after_coding"], what="화상 대기")


def take_interview(w: World, who: str, default: int = 85, answer_fn=None) -> None:
    p = w.people[who]
    c, aid = p["c"], p["aid"]
    last = {}

    def wt(pred, t=None):
        t = t or TO["iv"]
        def probe():
            last.clear()
            last.update(c.get(f"/api/interview/{aid}/state").json())
            return last if pred(last) else None
        try:
            return wait_for(probe, t, 0.4, "화상")
        except AssertionError as e:
            raise AssertionError(f"{e} 마지막 상태: {dict(last)}") from None
    assert "건너뛰기" in c.get(f"/interview/{aid}/ready").text                                                           # 튜토리얼 건너뛰기는 화면 쪽 동작
    c.post(f"/api/interview/{aid}/consent", json={"external_ai": True})
    assert c.post(f"/api/interview/{aid}/prepare").status_code == 202
    wt(lambda s: s["stage"] == "device_check")
    assert c.post(f"/api/interview/{aid}/device", json={"ok": True}).status_code == 202
    wt(lambda s: s["stage"] == "ready")
    c.post(f"/api/interview/{aid}/start")
    answers, seen, replayed = (answer_fn or scripted(default=default)), [], False
    for _ in range(40):
        st = wt(lambda s: s["stage"] in ("live", "done") and not s["busy"])
        if st["stage"] == "done":
            break
        item = st["item"]
        if item in seen:
            time.sleep(0.3)
            continue
        seen.append(item)
        if not replayed:                                                                                                 # 다시 듣기 1회
            wt(lambda s: s.get("tts") == "ready")
            assert c.post(f"/api/interview/{aid}/replay/{item}").status_code == 200
            assert c.post(f"/api/interview/{aid}/replay/{item}").status_code == 403
            replayed = True
        r = answers({"item": item, "question": st.get("question") or "", "n": st.get("n")})
        assert c.post(f"/api/interview/{aid}/answer", json={"item": item, "status": r["status"], "text": r["text"], "source": "voice"}).status_code == 202
    assert len(seen) >= 10
    wait_for(lambda: w.db.execute("SELECT status FROM applications WHERE application_id=%s", (aid,)).fetchone()[0] in ("report_ready", "interview_done", "interviewed", "report_pending"), TO["after_iv"], what="면접 뒤 상태")


def phase_exams(w: World) -> None:
    db = w.db
    aid = {k: v["aid"] for k, v in w.people.items()}
    # 응시 전: 시험 기간(T+14) 이전에는 시작할 수 없다는 점은 단위 시험이 확인한다. 여기서는 T+14 이후 응시한다.
    take_coding(w, "alice")
    take_coding(w, "bob", wrong_slot1=True)
    for who in ("alice", "bob"):
        assert db.execute("SELECT q3_scaled IS NOT NULL, interview_band FROM coding_result WHERE session_id=(SELECT max(session_id) FROM coding_session WHERE application_id=%s AND deadline_at IS NOT NULL)", (aid[who],)).fetchone()[0] is True
    # 코딩 단계에서 철회하는 지원자
    d = w.people["dan"]
    assert d["c"].post(f"/api/coding/{d['aid']}/start").status_code == 200
    r = d["c"].post(f"/api/site/applications/{d['aid']}/withdraw")
    assert r.status_code == 200, r.text
    assert db.execute("SELECT status FROM applications WHERE application_id=%s", (d["aid"],)).fetchone()[0] == "withdrawn"
    take_interview(w, "alice", 90)
    take_interview(w, "bob", 70)


def test_E2E_step6_7_coding_interview_no_show_and_withdraw(world):
    w = world
    w.codes = publish_postings(w)
    w.target = next(c for c in w.codes if w.db.execute("SELECT career_levels FROM job_postings WHERE posting_code=%s AND job_family='BE'", (c,)).fetchone() == (["신입"],))
    apply_all(w, w.target)
    phase_screening(w)
    phase_exams(w)


# ------------------------------------------------------------------------------------------------------------------ 보관 삭제 · 마감 · 최종 결정 · 확정
def purged(db, aid) -> bool:
    return db.execute("SELECT purged_at IS NOT NULL FROM applications WHERE application_id=%s", (aid,)).fetchone()[0]


def pii_rows(db, aid) -> int:
    return db.execute("SELECT count(*) FROM candidate_pii p JOIN applications a USING(candidate_id) WHERE a.application_id=%s", (aid,)).fetchone()[0]


def phase_purge_screen_fails(w: World) -> None:
    db = w.db
    aid = {k: v["aid"] for k, v in w.people.items()}
    for who in ("eve", "fay", "gus"):
        assert db.execute("SELECT retain_until IS NOT NULL FROM applications WHERE application_id=%s", (aid[who],)).fetchone()[0]    # 불합격 안내가 나가면 기한이 정해진다
    w.at(16.8)
    assert w.tick()["retention"]["purged"] == []                                                                      # 기한 전에는 지우지 않는다
    w.at(17.2)                                                                                                         # T+17
    r = w.tick()["retention"]["purged"]
    assert sorted(x["application_id"] for x in r) == sorted(aid[x] for x in ("eve", "fay", "gus"))
    for who in ("eve", "fay", "gus"):
        assert purged(db, aid[who]) and pii_rows(db, aid[who]) == 0                                                    # 개인정보·이력서 삭제, 익명 행만 남는다
        assert db.execute("SELECT count(*) FROM resumes WHERE application_id=%s", (aid[who],)).fetchone()[0] == 0
        assert db.execute("SELECT end_status FROM deletion_log WHERE application_id=%s", (aid[who],)).fetchone()[0] == "screen_fail"
    assert not any(purged(db, aid[x]) for x in ("alice", "bob", "cho", "dan"))                                          # 진행 중인 건은 남는다
    assert w.tick()["retention"]["purged"] == []                                                                       # 같은 신호를 또 보내도 같다


def phase_close(w: World) -> None:
    db, code, adm = w.db, w.target, w.admin
    aid = {k: v["aid"] for k, v in w.people.items()}
    board = adm.get("/api/admin/final", params={"posting": code}).json()["board"]
    assert board["status"]["open"] is False                                                                           # 전형 마감 전: 최종 결정 화면은 닫혀 있다
    w.at(34.5)
    r = w.tick()
    assert r["no_show"] == 0 and r["final_announced"] == 0                                                            # 기한 전 자동 처리 0건
    assert db.execute("SELECT status FROM applications WHERE application_id=%s", (aid["cho"],)).fetchone()[0] == "coding_waiting"
    w.at(35.1)                                                                                                         # 8. T+35 전형 마감
    r = w.tick()
    assert r["no_show"] == 1                                                                                           # 응시하지 않은 cho 는 불참
    assert db.execute("SELECT status, end_status FROM applications WHERE application_id=%s", (aid["cho"],)).fetchone() == ("no_show", "no_show")
    assert w.tick()["no_show"] == 0
    wait_for(lambda: db.execute("SELECT count(*) FROM final_report WHERE application_id = ANY(%s)", ([aid["alice"], aid["bob"]],)).fetchone()[0] >= 2, TO["report"], what="보고서")
    for _ in range(3):
        w.tick()
    ranked = {r[0] for r in db.execute("SELECT application_id FROM v_final_ranking WHERE posting_code=%s", (code,)).fetchall()}
    assert aid["alice"] in ranked and aid["bob"] in ranked                                                              # 면접까지 마친 두 명
    assert aid["cho"] not in ranked and aid["dan"] not in ranked                                                       # 불참자·철회자는 순위에 없다


def phase_final_decision(w: World) -> None:
    db, code, adm = w.db, w.target, w.admin
    aid = {k: v["aid"] for k, v in w.people.items()}
    board = adm.get("/api/admin/final", params={"posting": code}).json()["board"]
    assert board["status"]["open"] is True, board["status"]
    rep = {i["application_id"]: i for i in board["items"]}
    assert set(rep) >= {aid["alice"], aid["bob"]}

    def decide(who, d, reason=None):
        item = rep[aid[who]]
        r = adm.post("/api/admin/final/decide", json={"application_id": aid[who], "report_id": item["report_id"], "decision": d, **({"reason": reason} if reason else {})})
        assert r.status_code == 201, r.text
        return r.json()

    decide("alice", "pass")
    decide("bob", "hold", "더 보고 싶다")                                                                                # 한 건은 보류로 둔다
    assert db.execute("SELECT count(*) FROM final_decisions WHERE application_id=%s AND decided_by IS NOT NULL", (aid["bob"],)).fetchone()[0] == 1
    w.at(41.5)                                                                                                         # 발표일 전에는 확정되지 않는다
    assert w.tick()["final_announced"] == 0
    assert {db.execute("SELECT status FROM applications WHERE application_id=%s", (aid[x],)).fetchone()[0] for x in ("alice", "bob")} == {"report_ready"}
    for who in ("alice", "bob"):                                                                                       # 안내 전에는 결과가 보이지 않는다
        txt = my_apps_text(w, who)
        assert not any(x in txt for x in SCORE_WORDS), txt
        assert "응시 완료 · 결과 대기" in txt and "최종 합격" not in txt and "최종 불합격" not in txt, txt                      # 최종 안내 전에는 결과가 보이지 않는다(화면 정의서: 응시 완료 · 결과 대기)
    w.at(42.1)                                                                                                         # 10. T+42 최종 확정
    r = w.tick()
    assert r["final_announced"] == 2
    assert db.execute("SELECT status FROM applications WHERE application_id=%s", (aid["alice"],)).fetchone()[0] == "final_pass"
    assert db.execute("SELECT status FROM applications WHERE application_id=%s", (aid["bob"],)).fetchone()[0] == "final_fail"        # 보류 → 최종 불합격
    assert db.execute("SELECT count(*) FROM applicant_notice WHERE kind IN('final_pass','final_fail')").fetchone()[0] == 0              # 안내는 T+43
    assert w.tick()["final_announced"] == 0                                                                            # 같은 신호는 한 번만
    before = len(w.mails)
    w.at(43.1)                                                                                                         # T+43 안내
    w.tick()
    kinds = dict(db.execute("SELECT kind, count(DISTINCT application_id) FROM applicant_notice WHERE kind LIKE 'final_%%' AND status='sent' GROUP BY kind").fetchall())
    assert kinds == {"final_pass": 1, "final_fail": 1} and len(w.mails) == before + 2
    w.tick()
    assert len(w.mails) == before + 2                                                                                  # 같은 안내는 한 번만


def phase_purge_rest(w: World) -> None:
    db = w.db
    aid = {k: v["aid"] for k, v in w.people.items()}
    w.at(46.2)                                                                                                         # 11. 최종 불합격 안내 + 3일
    w.tick()
    for who in ("bob", "cho", "dan"):
        assert purged(db, aid[who]) and pii_rows(db, aid[who]) == 0, who
    assert not purged(db, aid["alice"])                                                                                # 최종 합격자는 365일 보관
    assert db.execute("SELECT count(*) FROM deletion_log WHERE application_id = ANY(%s)", (list(aid.values()),)).fetchone()[0] == 6   # 알렉스 외 아님: eve·fay·gus·bob·cho·dan
    assert "hong@example.com" not in str(db.execute("SELECT * FROM deletion_log").fetchall())                              # 삭제 기록에 이름·연락처 0건


def phase_screens(w: World) -> None:
    """지원자 화면 점검: 점수·판정·공고 코드·다른 회사명이 없고 정돌테크가 있다."""
    txt = my_apps_text(w, "alice")
    hit = [x for x in SCORE_WORDS if x in txt]
    assert not hit, (hit, [txt[max(0, txt.find(h) - 120): txt.find(h) + 120] for h in hit])
    for path in ("/", "/login", "/signup"):
        r = w.people["alice"]["c"].get(path)
        assert r.status_code == 200, (path, r.status_code)
        assert "모아테크" not in r.text
    assert "정돌테크" in w.people["alice"]["c"].get("/").text


def phase_check_views(w: World) -> None:
    """DB-80: 전 구간이 끝난 뒤 점검 뷰가 모두 0건(RC-37 v_card_unknown_jdc 포함)."""
    for v in ("v_interview_confidential_external", "v_final_confidential_external", "v_screening_confidential_external", "v_card_unknown_jdc"):
        assert w.db.execute(f"SELECT count(*) FROM {v}").fetchone()[0] == 0, v


def test_E2E_full_journey_from_document_to_final_announcement_and_deletion(world):
    w = world
    w.codes = publish_postings(w)
    w.target = next(c for c in w.codes if w.db.execute("SELECT career_levels FROM job_postings WHERE posting_code=%s AND job_family='BE'", (c,)).fetchone() == (["신입"],))
    apply_all(w, w.target)
    phase_screening(w)
    phase_exams(w)
    phase_purge_screen_fails(w)
    phase_close(w)
    phase_final_decision(w)
    phase_purge_rest(w)
    phase_screens(w)
    phase_check_views(w)


def test_E2E_no_other_company_name_in_any_page():
    """화면에 정돌테크 외의 회사명이 없다(CLAUDE.md: 본보기 사진에 보여도 정돌테크로 만든다)."""
    web = pathlib.Path(__file__).resolve().parent.parent / "app" / "web"
    pages = sorted(web.glob("*.html"))
    assert len(pages) >= 25
    for pg in pages:
        assert "모아테크" not in pg.read_text(encoding="utf-8"), pg.name
    assert "정돌테크" in (web / "home.html").read_text(encoding="utf-8") or "정돌테크" in (web / "index.html").read_text(encoding="utf-8")

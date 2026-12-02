"""웹 오케스트레이터: 그래프 재개를 백그라운드로 돌리고, 지원자 화면용 상태를 만든다.
- 상태는 언제나 체크포인트(+DB)에서 다시 계산한다. 새로고침·재접속해도 같은 문항에서 이어진다(IV-88, UI-176).
- 지원자에게 점수·난이도·근거 문서·문서 ID·RRF 순위·CE를 내보내지 않는다(IV-89).
- 시계는 화면이 돌린다(IV-85). 서버는 화면이 죽었을 때를 대비해 마감 시각을 Redis 에 따로 둔다(만료 시 timeout 재개).
- Redis 는 실시간 전달·마감·음성 캐시에만 쓰고 모든 키에 TTL 을 건다. 상태·재개·체크포인트·기밀 본문은 올리지 않는다(LG-18)."""
from __future__ import annotations

import json
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import psycopg
import redis

from app.llm import router
from app.prompts import s2 as P
from app.graph.runner import NothingToResume, ResumeInvalid, S2Runner, VersionConflict  # noqa: F401
from app.settings import redis_url, settings
from app.tts import provider as tts

KIND_LABEL = {"q1": "경험·가치", "q2": "경험·가치", "main": "기술 질문", "retry": "기술 질문", "tail1": "심화 질문",
              "tail2": "심화 질문", "supp": "보충 질문"}
TTL = 6 * 3600


def edit_ratio(raw: str, text: str) -> float:
    """수정률 0~1 (0 = 그대로). 기록만 하고 점수·judge·순위에는 쓰지 않는다(R6)."""
    import difflib
    return round(1.0 - difflib.SequenceMatcher(None, raw, text).ratio(), 4)


class ReplayDenied(RuntimeError):
    pass


class NotPending(RuntimeError):
    pass


class Orchestrator:
    def __init__(self, runner: S2Runner, url: str | None = None):
        self.runner = runner
        u = url or redis_url()
        self.rd = redis.Redis.from_url(u, decode_responses=True)
        self.rb = redis.Redis.from_url(u)          # 음성 바이트용
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="s2job")
        self._locks: dict[int, threading.Lock] = defaultdict(threading.Lock)
        self.media = None                           # MediaHub(선택): on_question / take_partial
        self.cfg = settings()

    # ------------------------------------------------------------------ DB 도우미
    def _db(self) -> psycopg.Connection:
        return psycopg.connect(self.runner.url, autocommit=True)

    def _live(self, session_id: int) -> tuple[bool, str]:
        with self._db() as c:
            row = c.execute("SELECT coalesce((settings->>'live_started')::boolean,false), coalesce(settings->>'font_scale','normal') "
                            "FROM interview_session WHERE session_id=%s", (session_id,)).fetchone()
        return (row[0], row[1]) if row else (False, "normal")

    # ------------------------------------------------------------------ 지원자 화면 상태
    def state(self, aid: int) -> dict:
        cfg = self.runner._config(aid)
        snap = self.runner.graph.get_state(cfg)
        v = dict(snap.values or {})
        busy = bool(self.rd.exists(f"busy:{aid}"))
        err = self.rd.get(f"err:{aid}")
        base: dict = {"busy": busy, "total": self.cfg["s2"]["total_items"], "error": bool(err and not busy)}
        if not v:
            return {**base, "stage": "not_started"}
        intr = None
        for t in snap.tasks or []:
            if t.interrupts:
                intr = t.interrupts[0].value
                break
        if v.get("rejected") == "NO_SHOW":
            return {**base, "stage": "no_show"}
        if v.get("rejected"):
            return {**base, "stage": "rejected", "code": v["rejected"]}
        if v.get("phase") == "S3" or v.get("result"):
            return {**base, "stage": "done"}
        if intr is None:
            return {**base, "stage": "preparing"}
        if intr["type"] == "device_check":
            return {**base, "stage": "device_check", "try": intr["try"], "max": intr["max"]}
        if intr["type"] == "wait_staff":
            return {**base, "stage": "wait_staff"}
        # ask
        live, font = self._live(v["session_id"])
        s2 = self.cfg["s2"]
        counted = intr.get("counted")
        if counted is None:                          # 보충 질문은 번호를 올리지 않는다(UI-175)
            with self._db() as c:
                counted = c.execute("SELECT count(*) FROM interview_turn WHERE session_id=%s AND supp_of IS NULL",
                                    (v["session_id"],)).fetchone()[0]
        nontech = intr["kind"] in ("q1", "q2")
        out = {**base, "stage": "live" if live else "ready", "item": intr["item"], "n": counted,
               "kind": KIND_LABEL.get(intr["kind"], "기술 질문"), "question": intr["question"], "situation": intr.get("situation"),
               "nontech": nontech, "think_seconds": s2["think_seconds"]["nontech" if nontech else "tech"],
               "answer_seconds": s2["answer_seconds"], "silent_seconds": s2["silent_seconds_nontech"] if nontech else None,
               "font_scale": font, "test_mode": bool(self.cfg["test_mode"])}
        if live:
            qs = self.rd.get(f"qstart:{aid}:{intr['item']}")
            elapsed = max(0.0, time.time() - float(qs)) if qs else 0.0
            out["think_left"] = max(0.0, round(out["think_seconds"] - elapsed, 1))
            out["elapsed"] = round(elapsed, 1)
            cj = self.rd.get(f"confirm:{aid}:{intr['item']}")                 # 새로고침해도 확인 창이 이어진다
            if cj:
                ci = json.loads(cj)
                out["confirm"] = {"text": ci["raw"], "seconds_left": max(0, round(ci["due"] - time.time()))}
            ast = self.rd.get(f"astart:{aid}:{intr['item']}")              # 새로고침해도 답변 시계가 이어진다
            out["answer_elapsed"] = round(max(0.0, time.time() - float(ast)), 1) if ast else 0.0
            tm = self.rd.get(f"ttsmeta:{aid}:{intr['item']}")
            out["tts"] = tm or "pending"
            with self._db() as c:
                used = c.execute("SELECT replay_used FROM interview_turn WHERE session_id=%s AND item=%s",
                                 (v["session_id"], intr["item"])).fetchone()
            out["replay_available"] = bool(tm == "ready" and not (used and used[0]) and out["think_left"] > 0)
        return out

    # ------------------------------------------------------------------ 이벤트·작업
    def publish(self, aid: int, payload: dict) -> None:
        self.rd.publish(f"evt:{aid}", json.dumps(payload, ensure_ascii=False, default=str))

    def _submit(self, aid: int, fn) -> None:
        self.rd.set(f"busy:{aid}", "1", ex=900)
        self.rd.delete(f"err:{aid}")

        def run():
            with self._locks[aid]:
                try:
                    fn()
                except Exception as e:  # noqa: BLE001
                    self.rd.set(f"err:{aid}", f"{type(e).__name__}: {str(e)[:200]}", ex=900)
                finally:
                    self.rd.delete(f"busy:{aid}")
                self._after(aid)

        self.pool.submit(run)

    def _after(self, aid: int) -> None:
        try:
            self._announce(aid)
        finally:
            self.publish(aid, {"type": "state", "state": self.state(aid)})

    def _announce(self, aid: int) -> None:
        """새 질문이 화면에 나갈 때(면접 시작 후)마다 한 번: 시작 시각·마감 기록, 음성 만들기, 미디어에 알림."""
        st = self.state(aid)
        if st.get("stage") != "live":
            return
        item = st["item"]
        if not self.rd.set(f"qstart:{aid}:{item}", f"{time.time():.3f}", nx=True, ex=TTL):
            return
        grace = self.cfg["web"]["deadline_grace_seconds"]
        due = time.time() + st["think_seconds"] + st["answer_seconds"] + grace
        self.rd.zadd("deadlines", {f"{aid}:{item}": due})
        self.rd.expire("deadlines", 86400)
        if self.media is not None:
            self.media.on_question(aid, item, st["nontech"], st["answer_seconds"], st["silent_seconds"])
        snap = self.runner.graph.get_state(self.runner._config(aid))
        sid = snap.values["session_id"]
        self.pool.submit(self._tts_job, aid, sid, item, st["question"])
        if self.cfg["test_mode"]:
            self.pool.submit(self._sample_job, aid, sid, item)

    # ------------------------------------------------------------------ 음성(TTS): 점검을 통과한 최종 질문 글만 보낸다
    def _tts_job(self, aid: int, session_id: int, item: int, question: str) -> None:
        t0 = time.time()
        fail = None
        try:
            with self._db() as c:        # 보내는 글이 DB 의 최종 질문과 같은지 다시 확인한다(IV-80)
                row = c.execute("SELECT question, min_tier FROM interview_turn WHERE session_id=%s AND item=%s", (session_id, item)).fetchone()
            if not row or row[0] != question:
                raise tts.TtsError("질문 글이 기록과 다르다")
            data = tts.speak(question)
            self.rb.set(f"tts:{aid}:{item}", data, ex=self.cfg["tts"]["audio_ttl_seconds"])
            self.rd.set(f"ttsmeta:{aid}:{item}", "ready", ex=TTL)
        except Exception as e:  # noqa: BLE001  음성이 안 돼도 글로 면접은 계속된다(IV-81)
            fail = f"{type(e).__name__}: {str(e)[:120]}"
            self.rd.set(f"ttsmeta:{aid}:{item}", "failed", ex=TTL)
        finally:
            tc = self.cfg["tts"]
            with self._db() as c:
                c.execute(
                    """INSERT INTO interview_llm_call(session_id,item,provider,model,min_tier,route,purpose,input_tokens,latency_ms,fail_reason)
                       VALUES(%s,%s,%s,%s,0,'external','tts',%s,%s,%s)""",
                    (session_id, item, tc["provider"], tc["model_id"], len(question), int((time.time() - t0) * 1000), fail))
            self.publish(aid, {"type": "state", "state": self.state(aid)})

    def tts_audio(self, aid: int, item: int, *, replay: bool) -> bytes:
        st = self.state(aid)
        if st.get("stage") != "live" or st.get("item") != item:
            raise NotPending("지금 묻는 질문이 아니다")
        if replay:
            if not st.get("replay_available"):                         # 두 번째·준비 시간 뒤는 거절(IV-82)
                raise ReplayDenied("다시 듣기를 쓸 수 없다")
            sid = self.runner.snapshot(aid)["session_id"]
            with self._db() as c:
                n = c.execute("UPDATE interview_turn SET replay_used=true WHERE session_id=%s AND item=%s AND replay_used=false",
                              (sid, item)).rowcount
            if n != 1:
                raise ReplayDenied("이미 사용했다")
        data = self.rb.get(f"tts:{aid}:{item}")
        if not data:
            raise NotPending("음성이 없다")
        if replay:
            self.publish(aid, {"type": "state", "state": self.state(aid)})
        return data

    # ------------------------------------------------------------------ 지원자 동작
    def consent(self, aid: int, agreed: dict) -> None:
        with self._db() as c:
            for kind in ("external_ai", "biometric", "affect"):
                if kind in agreed:
                    c.execute("""INSERT INTO applicant_consents(application_id,kind,agreed) VALUES(%s,%s,%s)
                                 ON CONFLICT(application_id,kind) DO UPDATE SET agreed=EXCLUDED.agreed, at=now()""",
                              (aid, kind, bool(agreed[kind])))

    def prepare(self, aid: int) -> None:
        """CAN-011: 시작(게이트 → 장치 점검 멈춤까지). 이미 시작했고 멈춤이 없으면 이어서 진행한다(질문 준비 실패 때 다시 시도)."""
        st = self.state(aid)
        if st["busy"]:
            return
        if st["stage"] == "not_started":
            self._submit(aid, lambda: self.runner.start(aid))
        elif st["stage"] == "preparing":
            self._submit(aid, lambda: self.runner.graph.invoke(None, self.runner._config(aid)))
        else:
            self.publish(aid, {"type": "state", "state": st})

    def device(self, aid: int, ok: bool, error_code: str | None, detail: dict) -> None:
        self._require(aid, "device_check")
        detail = {k: v for k, v in (detail or {}).items() if k != "identity"}     # 화면이 보낸 본인 확인 값은 믿지 않는다
        ident = self.rd.get(f"identity:{aid}")
        if ident:
            detail["identity"] = json.loads(ident)                                 # 서버가 직접 잰 결과만 기록한다
        self._submit(aid, lambda: self.runner.resume(aid, {"phase": "S2", "ok": ok, "error_code": error_code, "detail": detail}))

    def begin_live(self, aid: int) -> None:
        """"AI 화상면접 시작": 준비가 끝난 첫 질문부터 화면에 낸다."""
        st = self.state(aid)
        if st.get("stage") != "ready":
            raise NotPending("아직 시작할 수 없다")
        sid = self.runner.snapshot(aid)["session_id"]
        with self._db() as c:
            c.execute("UPDATE interview_session SET settings = settings || '{\"live_started\": true}'::jsonb WHERE session_id=%s", (sid,))
        self._after(aid)

    # ---- 인식 글 확인(E-07): 음성 답변 뒤 인식된 글을 보여 주고 고칠 수 있게 한다
    def begin_confirm(self, aid: int, item: int, raw: str, input_ms: int | None) -> None:
        a = self.cfg["answer"]
        due = time.time() + a["confirm_seconds"]
        self.rd.set(f"confirm:{aid}:{item}", json.dumps({"raw": raw, "input_ms": input_ms, "due": due}, ensure_ascii=False), ex=a["confirm_seconds"] + 600)
        self.rd.zadd("deadlines", {f"{aid}:{item}": due + self.cfg["web"]["deadline_grace_seconds"]})
        self.publish(aid, {"type": "confirm", "item": item, "text": raw, "seconds": a["confirm_seconds"]})

    def confirm(self, aid: int, item: int, text: str) -> None:
        """확인·수정한 글을 제출한다. 출처는 음성, 수정률과 인식 원본은 기록만(R6)."""
        raw_json = self.rd.get(f"confirm:{aid}:{item}")
        if not raw_json:
            raise NotPending("확인할 답변이 없다")
        if len(text) > self.cfg["answer"]["max_chars"]:
            raise ValueError("TEXT_TOO_LONG")
        info = json.loads(raw_json)
        self.rd.delete(f"confirm:{aid}:{item}")
        self.answer(aid, item, "ok", text, "voice", info.get("input_ms"), raw=info["raw"], edit_ratio=edit_ratio(info["raw"], text))

    def sweep_confirms(self) -> int:
        """확인 시간이 지난 답변은 인식된 글 그대로 제출한다."""
        n = 0
        for k in self.rd.scan_iter("confirm:*"):
            try:
                _, aid, item = k.split(":")
                info = json.loads(self.rd.get(k) or "null")
            except Exception:  # noqa: BLE001
                continue
            if info and time.time() >= info["due"]:
                self.rd.delete(k)
                try:
                    self.answer(int(aid), int(item), "ok", info["raw"], "voice", info.get("input_ms"), raw=info["raw"], edit_ratio=0.0)
                    n += 1
                except NotPending:
                    pass
        return n

    def answer(self, aid: int, item: int, status: str, text: str, source: str = "voice", input_ms: int | None = None, *,
               raw: str | None = None, edit_ratio: float | None = None) -> None:
        st = self.state(aid)
        if st.get("stage") != "live" or st.get("item") != item:
            raise NotPending("지금 기다리는 문항이 아니다")
        self.rd.zrem("deadlines", f"{aid}:{item}")
        if source == "text" and self.media is not None:
            self.media.on_answered(aid, item)
        self.rd.delete(f"confirm:{aid}:{item}")
        self._submit(aid, lambda: self.runner.resume(aid, {"phase": "S2", "item": item, "status": status, "text": text,
                                                              "source": source, "input_ms": input_ms, "raw": raw, "edit_ratio": edit_ratio}))

    def set_font(self, aid: int, scale: str) -> None:
        if scale not in ("normal", "large", "xlarge"):
            raise ValueError("font_scale")
        sid = self.runner.snapshot(aid).get("session_id")
        if sid:
            with self._db() as c:
                c.execute("UPDATE interview_session SET settings = settings || %s::jsonb WHERE session_id=%s",
                          (json.dumps({"font_scale": scale}), sid))

    def _require(self, aid: int, kind: str) -> None:
        if self.runner.pending_interrupt(aid) is None or self.runner.pending_interrupt(aid)["type"] != kind:
            raise NotPending(f"{kind} 를 기다리고 있지 않다")

    # ------------------------------------------------------------------ 서버 마감(화면 시계가 죽었을 때)
    def sweep_deadlines(self) -> int:
        now = time.time()
        self.sweep_confirms()
        due = self.rd.zrangebyscore("deadlines", 0, now)
        n = 0
        for m in due:
            self.rd.zrem("deadlines", m)
            aid, item = (int(x) for x in m.split(":"))
            text = self.media.take_partial(aid) if self.media is not None else ""
            try:
                self.answer(aid, item, "timeout", text or "", "voice")
                n += 1
            except NotPending:
                pass                                # 이미 답했다
        return n

    def recover(self) -> list[int]:
        """서버가 다시 뜰 때 한 번: 죽은 작업이 남긴 '준비 중' 표시를 지우고, 도중에 끊긴 면접을 이어서 진행한다.
        서버를 다시 띄우면 돌고 있던 백그라운드 작업은 사라지지만 체크포인트는 남아 있다(LG-35). 재시작 때 어디서 끊겨도
        같은 문항에서 이어진다(IV-88)."""
        for k in self.rd.scan_iter("busy:*"):          # 지금 막 떴으므로 돌고 있는 작업은 없다
            self.rd.delete(k)
        with self._db() as c:
            try:
                threads = [r[0] for r in c.execute("SELECT DISTINCT thread_id FROM checkpoints").fetchall()]
            except psycopg.errors.UndefinedTable:
                return []
        resumed: list[int] = []
        for t in threads:
            try:
                aid = int(t)
                if self.state(aid).get("stage") == "preparing":          # 멈춘 곳이 인터럽트가 아니면 도중에 끊긴 것이다
                    self._submit(aid, lambda a=aid: self.runner.graph.invoke(None, self.runner._config(a)))
                    resumed.append(aid)
            except Exception:  # noqa: BLE001  한 건의 실패가 다른 건의 복구를 막지 않는다
                continue
        return resumed

    def close(self) -> None:
        self.pool.shutdown(wait=False, cancel_futures=True)


    # ------------------------------------------------------------------ 시험 모드 전용: 모범 답안(읽어서 답하면 꼬리 질문까지 확인할 수 있다)
    def _sample_job(self, aid: int, session_id: int, item: int) -> None:
        """질문에 맞는 모범 답안을 만든다. 점수·판정에 쓰지 않고 DB 에 저장하지 않는다(Redis 에 짧게만).
        11-25 계정주 결정: 평가와 같은 근거로 만들고 3~10번도 외부 모델이 쓴다(꼬리의 tier 1·2 근거 포함 = R4 예외 4번째).
        이 예외는 시험 모드이면서 **시험 지원 건**일 때만이다. 실제 지원 건이면 시험 모드여도 아무것도 하지 않는다(모델도 부르지 않는다)."""
        if not self.cfg["test_mode"]:
            return
        with self._db() as c:
            r = c.execute("SELECT is_test FROM applications WHERE application_id=%s", (aid,)).fetchone()
        if not (r and r[0]):
            return
        if not self.rd.set(f"samplelock:{aid}:{item}", "1", nx=True, ex=600):
            return
        text, failed = "", False
        try:
            with self._db() as c:
                row = c.execute("SELECT question, meta->>'situation', min_tier, kind, track, meta->'doc_ids' FROM interview_turn WHERE session_id=%s AND item=%s",
                                (session_id, item)).fetchone()
                sit = P.data("situation", row[1]) if row[1] else ""
                guide, basis, job = self._sample_basis(c, aid, row[3], row[4], row[5] or [])
                # 11-25 계정주 결정: 시험 모드 모범 답안은 3~10번도 외부 모델(min_tier 3 경로)이 평가 근거를 보고 쓴다.
                # 꼬리(tier 1·2 근거)는 R4 의 시험 모드 전용 예외다(decisions.md). 시험 모드·시험 지원 건이 아니면 이 작업 자체가 없다(sample()).
                out = router.call(c, session_id, item, "sample_answer",
                                  P.render(P.SAMPLE_ANSWER_GROUNDED, job=job, guide=guide, basis=basis, question=row[0], situation=sit),
                                  3, pii=self._sample_pii(c, aid), max_tokens=900)
            text = str(out.get("answer", "")).strip()
        except Exception:  # noqa: BLE001
            failed = True
        self.rd.set(f"sample:{aid}:{item}", text if not failed else "", ex=TTL)
        self.rd.set(f"samplestate:{aid}:{item}", "failed" if failed or not text else "ready", ex=TTL)
        self.publish(aid, {"type": "sample", "item": item, "status": "failed" if failed or not text else "ready", "text": text})

    def _sample_basis(self, c, aid: int, kind: str, track: str, doc_ids: list) -> tuple[str, str, str]:
        """모범 답안의 근거: 1번 = 이력서 확인 목록(가린 글), 2번 = 약한 인재상 가치·행동 지표, 3~10번 = 평가 근거(1·2위 문서 전체, 평가와 같은 수)."""
        from app.s2 import context as CX
        ctx = CX.build_ctx(c, aid)
        job = ctx.get("job") or "개발"
        if kind == "q1":
            return P.SAMPLE_GUIDE["q1"], P.data("resume_checklist", ctx["check_in_text"]()), job
        if kind == "q2":
            v = ctx["weak_value"]
            return P.SAMPLE_GUIDE["q2"], P.data("talent_value", f"가치: {v.get('value')}\n행동 지표: {v.get('indicators')}\n이 가치를 묻는 이유: {v.get('reason')}"), job
        s2 = self.cfg["s2"]
        docs = list(doc_ids)[: s2["eval_docs"]]
        rows = c.execute("SELECT heading, chunk_text FROM doc_chunks WHERE doc_id = ANY(%s) ORDER BY doc_id, ord", (docs,)).fetchall() if docs else []
        ev = "\n\n".join(f"[{h}]\n{t}" for h, t in rows[: s2["evidence_chunks"]["eval"]]) or "(근거 문서 없음)"
        return P.SAMPLE_GUIDE["tech"], P.data("evidence", ev), job

    def _sample_pii(self, c, aid: int) -> list[str]:
        r = c.execute("SELECT p.name, p.email, p.phone FROM candidate_pii p JOIN applications a USING(candidate_id) WHERE a.application_id=%s", (aid,)).fetchone()
        return [x for x in (r or ()) if x]

    def sample(self, aid: int, item: int) -> dict:
        if not self.cfg["test_mode"]:
            raise NotPending("시험 모드가 아니다")
        with self._db() as c:
            ok = c.execute("SELECT 1 FROM applications WHERE application_id=%s AND is_test", (aid,)).fetchone()
        if not ok:
            raise NotPending("시험 지원자만 쓸 수 있다")
        stt_ = self.rd.get(f"samplestate:{aid}:{item}")
        if stt_ is None:
            return {"status": "pending", "text": ""}
        return {"status": stt_, "text": self.rd.get(f"sample:{aid}:{item}") or ""}

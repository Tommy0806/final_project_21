"""꼬리 질문 상황 카드(계정주 11-19 결정: 꼬리에도 상황 카드, TRD IV-12 의 '꼬리 = 질문 110자'를 바꿈).
- 카드 재료는 1위 문서의 상황 섹션만(IV-40 그대로), 숨김 섹션은 넣지 않는다.
- 카드에도 질문과 같은 방어(문서 ID·금지어·출처 표현·정답 암시·사내 수치)를 건다. 걸리면 카드 없이 질문만.
- 안전 틀 질문에는 카드를 붙이지 않는다. 음성으로는 질문만 나간다(IV-80). S3 외부 판정으로 넘길 때 카드도 방어 검사(R4)."""
import json

from app.llm import fake, router
from app.s2 import checks
from app.s3 import judge as jd
from app.s3 import load as loader
from test_s2_rule import full, scripted
from test_summary_and_ops import run_full

REAL = fake.respond


def test_IV12b_card_checks_pass_clean_card_and_strip_doc_ids():
    card, chk = checks.card_checks("SKY-INC-12 요청이 몰린 뒤 같은 작업이 두 번 기록되는 상황입니다.", forbid=[], hidden_numbers=set())
    assert card == "요청이 몰린 뒤 같은 작업이 두 번 기록되는 상황입니다." and chk["card"] == {"len": len(card)}


def test_FR77_doc_ids_followed_by_korean_particles_are_fully_removed():
    """11-22 수정: \\b 경계가 한글을 글자로 쳐서 'UNT-A12을' 은 안 지워지고 'PRJ-MED-2는' 은 '-2' 가 남았다."""
    cases = {"UNT-A12을 보면": "을 보면", "PRJ-MED-2는 어떤가요": "는 어떤가요", "ISS-TKT-03#s1에서 본 것": "에서 본 것",
             "INC-DRN-05-P 의 경우": "의 경우", "CRT-JDC-BE와 비교": "와 비교"}
    for src, want in cases.items():
        assert checks.strip_doc_ids(src) == want, src
    for keep in ("HTTP 요청과 API 응답", "S3 버킷", "B-tree 인덱스", "TCP/IP"):          # 문서 ID 가 아닌 말은 그대로
        assert checks.strip_doc_ids(keep) == keep


def test_IV12b_card_checks_drop_source_phrase_answer_leak_internal_number():
    for bad, flag in [("사내 사례로, 요청이 몰리는 상황입니다.", "source_phrase"),
                      ("실제 원인은 캐시 만료였던 상황입니다.", "answer_leak"),
                      ("하루 37건씩 중복이 생기는 상황입니다.", "internal_number")]:
        card, chk = checks.card_checks(bad, forbid=[], hidden_numbers={"37건"})
        assert card is None and flag in chk["card"]["dropped"], bad


def test_IV12b_card_does_not_say_it_happened_at_the_company():
    """계정주 11-19: 카드에 회사 사례라고 밝히지 않는다(4b 측정에서 카드 11개 중 5개가 '회사에서 발생한 …'으로 시작했다)."""
    for bad in ["회사에서 발생한 지급 실패 후 일부 판매자에게 중복 지급이 발생한 상황입니다.",
                "당사 서비스에서 응답이 느려진 상황입니다.", "저희 공장 라인이 멈춘 상황입니다.",
                "회사의 AI 진단 시스템에서 일부 영상의 병변 위치가 어긋나는 문제가 발생했습니다.",
                "회사가 도입한 AI 시스템은 기흉 검출률 향상에는 효과적이지만, 결절 판독에서는 일부만 개선됐습니다."]:   # 11-20 측정
        card, chk = checks.card_checks(bad, forbid=[], hidden_numbers=set())
        assert card is None and "source_phrase" in chk["card"]["dropped"], bad


def test_IV12b_card_stating_the_cause_is_an_answer_leak():
    """11-20 측정: 카드가 원인을 단정했다("…의존하기 시작했기 때문입니다"). 영향을 말하는 '때문에'는 걸지 않는다."""
    for bad in ["결절 판독은 일부만 개선됐습니다. 이는 모델이 병변 모양에만 의존하기 시작했기 때문입니다.",
                "지연은 캐시 만료 때문이었습니다.", "중복 지급은 재시도 설정 때문으로 보입니다."]:
        card, chk = checks.card_checks(bad, forbid=[], hidden_numbers=set())
        assert card is None and "answer_leak" in chk["card"]["dropped"], bad
    card, _ = checks.card_checks("히트맵 위치 오류 때문에 판독자가 혼란을 겪고 있습니다.", forbid=[], hidden_numbers=set())
    assert card is not None


def test_IV12b_card_checks_mask_forbidden_words():
    card, chk = checks.card_checks("한빛대학병원 영상이 늦게 도착하는 상황입니다.", forbid=["한빛대학병원"], hidden_numbers=set())
    assert card and "한빛대학병원" not in card and chk["card_forbid_masked"] is True


def test_IV12b_tail_turns_carry_situation_card_saved_and_shown(seeded):
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    tails = [t for t in run.turns if t.kind in ("tail1", "tail2") and not t.fallback]
    assert tails, "꼬리 질문이 나와야 시험이 된다"
    for t in tails:
        assert t.situation and len(t.situation) <= 200
        assert (t.checks.get("card") or {}).get("len") == len(t.situation)
        saved = seeded.execute("SELECT meta->>'situation' FROM interview_turn WHERE session_id=%s AND item=%s", (run.session_id, t.item)).fetchone()[0]
        assert saved == t.situation                                                     # IV-13: meta.situation 에 저장
        assert tb._qview(t)["situation"] == t.situation                                 # 지원자 화면에 카드가 간다


def _fake(monkeypatch, *, card=None, card_fix=None, question=None, rewrite=None, no_quote=False):
    """가짜 LLM 의 꼬리 카드·카드 고쳐 쓰기·꼬리 질문·질문 고쳐 쓰기 출력을 바꾼다.
    no_quote=True: based_on 을 빼서 질문이 점검을 그대로 통과하게 한다(가짜 답변과 인용이 안 맞아 먼저 고쳐 쓰이는 것을 막는다)."""
    def respond(p, prompt, m):
        out = REAL(p, prompt, m)
        d = json.loads(out) if out.startswith("{") else None
        if p == "q_tail" and d is not None:
            if card is not None:
                d["situation"] = card
            if question is not None:
                d["question"] = question
            if no_quote:
                d.pop("based_on", None)
        elif p == "q_card_rewrite" and card_fix is not None:
            d = {"situation": card_fix}
        elif p == "q_rewrite" and rewrite is not None:
            d = {"question": rewrite}
        return json.dumps(d, ensure_ascii=False) if d is not None else out
    monkeypatch.setattr(router.fake, "respond", respond)


def _tails(run):
    return [t for t in run.turns if t.kind in ("tail1", "tail2") and not t.fallback]


def test_IV12b_bad_card_is_rewritten_once_and_shown(seeded, monkeypatch):
    """걸린 카드는 바로 빼지 않고, 이유를 알려 1회 고쳐 써서 내보낸다."""
    _fake(monkeypatch, card="회사에서는 요청이 몰린 뒤 같은 작업이 두 번 기록되는 상황이었습니다.")
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    assert _tails(run)
    for t in _tails(run):
        assert t.situation == "요청이 몰린 뒤 일부 작업이 늦게 끝나고 같은 작업이 두 번 기록되는 상황입니다."
        assert t.checks["card_fixed"] == {"first": ["source_phrase"], "ok": True}
    prompts = [r[0] for r in seeded.execute("SELECT prompt FROM interview_llm_call WHERE session_id=%s AND purpose='q_card_rewrite'", (run.session_id,)).fetchall()] \
        if seeded.execute("SELECT 1 FROM information_schema.columns WHERE table_name='interview_llm_call' AND column_name='prompt'").fetchone() else []
    for pr in prompts:
        assert "출처를 밝히는 말" in pr and "source_phrase" not in pr                    # 이유를 말로 넘긴다


def test_IV12b_card_still_bad_after_rewrite_is_dropped_question_still_asked(seeded, monkeypatch):
    """고쳐 써도 걸리면 카드만 빼고 질문은 그대로 나간다(질문을 지우지 않는다)."""
    _fake(monkeypatch, card="회사에서는 요청이 몰린 뒤 같은 작업이 두 번 기록되는 상황이었습니다.",
          card_fix="저희 서비스에서 같은 작업이 두 번 기록되는 상황입니다.")
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    assert _tails(run)
    for t in _tails(run):
        assert t.situation is None and "source_phrase" in t.checks["card"]["dropped"] and t.checks["card_fixed"]["ok"] is False
        assert t.question and not t.checks.get("safe_frame")


def test_IV12b_dangling_this_situation_is_rewritten_when_card_dropped(seeded, monkeypatch):
    """카드가 빠졌는데 질문이 '이 상황에서'라고 가리키면, 고쳐 쓰기(아직 안 썼으면 1회)로 카드 없이 읽히게 한다."""
    _fake(monkeypatch, card="회사에서는 같은 작업이 두 번 기록되는 상황이었습니다.", card_fix="당사에서 같은 작업이 두 번 기록되는 상황입니다.",
          question="이 상황에서 중복 기록의 원인을 어떤 순서로 좁히시겠습니까?",
          rewrite="요청이 몰릴 때 같은 작업이 두 번 기록된다면 원인을 어떤 순서로 좁히시겠습니까?", no_quote=True)
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    assert _tails(run)
    for t in _tails(run):
        assert t.situation is None and not checks.refers_to_card(t.question)                   # 화면에 없는 '이 상황'을 가리키는 질문 0건
    first = _tails(run)[0]
    assert first.checks["undangle"]["how"] == "rewrite" and first.checks["undangle"]["from"].startswith("이 상황에서")
    assert first.question.startswith("요청이 몰릴 때")


def test_IV12b_dangling_after_rewrite_used_is_stripped_by_code(seeded, monkeypatch):
    """질문 고쳐 쓰기를 이미 1회 쓴 경우(FR-53) 두 번째 고쳐 쓰기 없이 맨 앞 '이 상황에서'만 코드로 지운다."""
    _fake(monkeypatch, card="회사에서는 같은 작업이 두 번 기록되는 상황이었습니다.", card_fix="당사에서 같은 작업이 두 번 기록되는 상황입니다.",
          question="이 상황에서 중복 기록의 원인을 어떤 순서로 좁히시겠습니까?",
          rewrite="이 상황에서, 중복 기록의 원인을 어떤 순서로 좁혀 가시겠습니까?")
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    first = _tails(run)[0]
    assert first.checks["fixed"] is True and first.checks["undangle"]["how"] == "strip"
    assert first.question == "중복 기록의 원인을 어떤 순서로 좁혀 가시겠습니까?" and first.situation is None
    n = seeded.execute("SELECT count(*) FROM interview_llm_call WHERE session_id=%s AND item=%s AND purpose='q_rewrite'", (run.session_id, first.item)).fetchone()[0]
    assert n == 1                                                                             # 질문 고쳐 쓰기는 1회뿐


def test_IV12b_dangling_strip_when_rewrite_already_used():
    assert checks.strip_lead_situation("이 상황에서, 중복 기록의 원인을 어떤 순서로 좁히시겠습니까?") == "중복 기록의 원인을 어떤 순서로 좁히시겠습니까?"
    assert checks.refers_to_card("위 상황이라면 무엇을 먼저 보시겠습니까?") and not checks.refers_to_card("그 상황에서 무엇을 먼저 보셨습니까?")
    assert not checks.refers_to_card("범위 상황을 어떻게 보십니까?")


def test_IV12b_card_shown_keeps_this_situation_reference(seeded, monkeypatch):
    """카드가 붙어 있으면 '이 상황에서'는 그대로 둔다."""
    _fake(monkeypatch, question="이 상황에서 중복 기록의 원인을 어떤 순서로 좁히시겠습니까?", no_quote=True)
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    shown = [t for t in _tails(run) if t.situation]
    assert shown and all("undangle" not in t.checks for t in shown)


def test_IV12b_safe_frame_question_gets_no_card(seeded, monkeypatch):
    real = checks.finalize_tail

    def always_safe(question, **kw):
        q, chk = real(question, **kw)
        chk["safe_frame"] = True
        return checks.safe_frame(kw["answer"], 110), chk
    monkeypatch.setattr(checks, "finalize_tail", always_safe)
    tb, ctx, run, _ = full(seeded, scripted(default=85))
    tails = [t for t in run.turns if t.kind in ("tail1", "tail2") and not t.fallback]
    assert tails
    for t in tails:
        assert t.situation is None and t.checks["card"] == {"dropped": ["safe_frame"]}


def test_S3_13_tail_card_with_forbidden_word_is_excluded_from_external_judge(seeded):
    tb, run, ctx = run_full(seeded)
    tail = next(t for t in run.turns if t.min_tier in (1, 2))
    seeded.execute("UPDATE interview_turn SET meta = meta || %s::jsonb WHERE session_id=%s AND item=%s",
                   (json.dumps({"situation": "한빛대학병원 영상이 늦게 도착하는 상황입니다."}, ensure_ascii=False), run.session_id, tail.item))
    ctx2 = loader.load(seeded, seeded.aid)
    t2 = next(t for t in ctx2["turns"] if t["item"] == tail.item)
    assert t2["text_included"] is False and "situation" not in t2                    # 카드에 금지어 → 글 전체를 빼고 점수·종류만
    assert "한빛대학병원" not in jd.build_prompt(ctx2)


def test_S3_13_tail_eval_weakness_or_opinion_with_forbidden_word_is_excluded(seeded):
    """11-22: 약점·의견이 주석에 가려 방어 검사에서 빠졌던 것. 둘 다 검사해야 한다."""
    tb, run, ctx = run_full(seeded)
    tail = next(t for t in run.turns if t.min_tier in (1, 2))
    for col, val in (("weakness", json.dumps([{"point": "한빛대학병원 사례를 놓쳤다"}], ensure_ascii=False)),
                     ("opinion", "한빛대학병원 사례 이해가 부족하다")):
        seeded.execute(f"UPDATE interview_eval SET {col}=%s WHERE session_id=%s AND item=%s", (val, run.session_id, tail.item))
        ctx2 = loader.load(seeded, seeded.aid)
        t2 = next(t for t in ctx2["turns"] if t["item"] == tail.item)
        assert t2["text_included"] is False, col
        assert "한빛대학병원" not in jd.build_prompt(ctx2), col
        seeded.execute("UPDATE interview_eval SET weakness='[]'::jsonb, opinion='' WHERE session_id=%s AND item=%s", (run.session_id, tail.item))

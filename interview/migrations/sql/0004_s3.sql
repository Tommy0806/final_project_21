-- 0004 S3 종합 평가·순위·최종 결정(DB-TRD 묶음 10, 통합 TRD 6장). 계정주 승인: 2026-11-16 "나머지도 다 구현해줘".
-- 종합 점수는 없다(R3). 점수는 보고서에 복사하지 않고 뷰가 원래 표에서 읽는다(S3-23). 기록은 쌓기만 한다(R10).
-- 이 파일에서 DB-TRD 와 달리 한 것: ① coding_result.q3_grade 추가(gate 가 3번 문제 등급을 읽어야 해서; S1 단계 표에 칸이 없었다)
--   ② final_report.version 추가(UNIQUE 를 지원 건·세션·version 으로. "다시 만들면 새 보고서가 생긴다"와 "세션당 UNIQUE"가 부딪쳐서)
--   ③ rank_request 표 추가("보고서 저장 트랜잭션에서 순위 요청을 넣는다", S3-60)

-- ---------------------------------------------------------------- 기준값(R8): 이 두 표와 settings.yaml 에만 둔다
CREATE TABLE hiring_policy(id smallint PRIMARY KEY CHECK(id=1), device_tries smallint NOT NULL, retain_days smallint NOT NULL,
  gate_tech numeric(5,2) NOT NULL, preliminary_top smallint NOT NULL, updated_by text, updated_at timestamptz NOT NULL DEFAULT now(),
  fill_score_min numeric(5,2) NOT NULL, expected_minutes smallint NOT NULL, expected_minutes_note text NOT NULL, pdf_max_pages smallint NOT NULL,
  withdraw_retain_days smallint NOT NULL, pass_retain_days smallint NOT NULL, draft_retain_days smallint, coding_minutes smallint NOT NULL,
  coding_langs text[] NOT NULL);
INSERT INTO hiring_policy VALUES(1,3,3,70,5,'system',now(),75,150,'잠정 150분. 확정되면 값과 이 메모를 바꾼다',50,7,365,NULL,90,'{python,java}');
CREATE TABLE gate_coding_by_grade(grade text PRIMARY KEY, min_q3 numeric(5,2) NOT NULL, note text);
INSERT INTO gate_coding_by_grade VALUES('L1',40,'3번 배정 문제 등급별 기준'),('L2',51,NULL),('L3',60,NULL),('L4',60,NULL),('L5',60,NULL);
ALTER TABLE coding_result ADD COLUMN q3_grade text REFERENCES gate_coding_by_grade(grade);

-- gate: 코딩 3번 점수 ≥ 등급별 기준 그리고 tech_score ≥ gate_tech. 점수나 등급이 없으면 미충족(S3-40). 한 곳에서만 계산한다.
CREATE FUNCTION gate_pass(p_app bigint, p_session bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
  SELECT coalesce((SELECT cr.q3_scaled >= g.min_q3 AND ir.tech_score >= (SELECT gate_tech FROM hiring_policy)
                   FROM interview_result ir,
                        (SELECT c.q3_scaled, c.q3_grade FROM coding_result c JOIN coding_session s USING(session_id)
                          WHERE s.application_id=p_app ORDER BY c.created_at DESC LIMIT 1) cr
                   JOIN gate_coding_by_grade g ON g.grade=cr.q3_grade
                   WHERE ir.session_id=p_session), false) $$;

-- ---------------------------------------------------------------- 보고서(고칠 수 없다)
CREATE TABLE final_report(report_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications,
  interview_session_id bigint NOT NULL REFERENCES interview_session, version smallint NOT NULL DEFAULT 1,
  graph_version text NOT NULL, corpus_version text NOT NULL REFERENCES corpus_versions(corpus_version),
  status text NOT NULL CHECK(status IN('ok','delayed')), checks jsonb NOT NULL DEFAULT '[]', judge jsonb,
  conclusion text CHECK(conclusion IN('recommend','extra_interview','not_recommend','hold')), conclusion_reason text,
  auto_hold boolean NOT NULL DEFAULT false, verify jsonb NOT NULL DEFAULT '{}', flags jsonb NOT NULL DEFAULT '[]',
  llm_provider text, llm_model text, prompt_version text, judge_calls smallint NOT NULL DEFAULT 0 CHECK(judge_calls BETWEEN 0 AND 3),
  created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(application_id, interview_session_id, version),
  CONSTRAINT "REPORT_DELAYED_NO_CONCLUSION" CHECK(status<>'delayed' OR conclusion IS NULL));
-- 고칠 수 없다. 단 보관 기한 삭제 배치만 같은 트랜잭션 안에서 app.purging=on 을 켜고 지울 수 있다(LG-44). 고치기(UPDATE)는 어떤 경우에도 거부한다.
CREATE FUNCTION report_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' AND coalesce(current_setting('app.purging', true),'')='on' THEN RETURN OLD; END IF;
  RAISE EXCEPTION 'REPORT_IMMUTABLE'; END $$;
CREATE TRIGGER final_report_immutable BEFORE UPDATE OR DELETE ON final_report FOR EACH ROW EXECUTE FUNCTION report_immutable();
-- 추천은 gate 를 넘었을 때만 저장된다(V10, S3-41). judge 가 무엇을 내든 DB 가 한 번 더 막는다.
CREATE FUNCTION report_gate_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.conclusion='recommend' AND NOT gate_pass(NEW.application_id, NEW.interview_session_id) THEN RAISE EXCEPTION 'REPORT_RECOMMEND_GATE'; END IF;
  RETURN NEW; END $$;
CREATE TRIGGER final_report_gate BEFORE INSERT ON final_report FOR EACH ROW EXECUTE FUNCTION report_gate_guard();

CREATE TABLE final_report_ref(report_id bigint NOT NULL REFERENCES final_report, section text NOT NULL, ord smallint NOT NULL, n smallint NOT NULL,
  src text NOT NULL CHECK(src IN('turn','resume','coding','handoff','screen')), ref_id text NOT NULL, quote text, talent_id text,
  PRIMARY KEY(report_id, section, ord, n));
-- ref_id 는 그 지원 건의 기록이어야 한다(REPORT_REF_SCOPE). turn = "<세션>:<문항>", resume = resume_id, coding = coding_session_id, handoff = 지원 건 번호
CREATE FUNCTION report_ref_scope() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE app bigint; ok boolean;
BEGIN
  SELECT application_id INTO app FROM final_report WHERE report_id=NEW.report_id;
  IF NEW.src='turn' THEN
    ok := EXISTS(SELECT 1 FROM interview_turn t JOIN interview_session s USING(session_id)
                 WHERE s.application_id=app AND t.session_id||':'||t.item = NEW.ref_id);
  ELSIF NEW.src='resume' THEN ok := EXISTS(SELECT 1 FROM resumes WHERE application_id=app AND resume_id::text=NEW.ref_id);
  ELSIF NEW.src='coding' THEN ok := EXISTS(SELECT 1 FROM coding_session WHERE application_id=app AND session_id::text=NEW.ref_id);
  ELSIF NEW.src='handoff' THEN ok := app::text=NEW.ref_id;
  ELSE ok := app::text=NEW.ref_id; END IF;
  IF NOT ok THEN RAISE EXCEPTION 'REPORT_REF_SCOPE'; END IF;
  RETURN NEW; END $$;
CREATE TRIGGER final_report_ref_scope BEFORE INSERT ON final_report_ref FOR EACH ROW EXECUTE FUNCTION report_ref_scope();
CREATE TRIGGER final_report_ref_immutable BEFORE UPDATE OR DELETE ON final_report_ref FOR EACH ROW EXECUTE FUNCTION report_immutable();

CREATE TABLE final_report_llm_call(call_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications, node text NOT NULL,
  attempt smallint NOT NULL, provider text NOT NULL, model text NOT NULL, min_tier smallint NOT NULL, input_hash text, input_tokens integer,
  output_tokens integer, latency_ms integer, retries smallint NOT NULL DEFAULT 0, fail_reason text, created_at timestamptz NOT NULL DEFAULT now());

-- ---------------------------------------------------------------- 순위 요청·비교·순위표(쌓기만)
CREATE TABLE rank_request(request_id bigserial PRIMARY KEY, posting_code text NOT NULL REFERENCES job_postings,
  application_id bigint NOT NULL REFERENCES applications, report_id bigint NOT NULL REFERENCES final_report,
  status text NOT NULL DEFAULT 'pending' CHECK(status IN('pending','done','failed')), created_at timestamptz NOT NULL DEFAULT now(), done_at timestamptz,
  UNIQUE(report_id));
CREATE TABLE rank_comparison(comparison_id bigserial PRIMARY KEY, posting_code text NOT NULL REFERENCES job_postings,
  app_a bigint NOT NULL REFERENCES applications, app_b bigint NOT NULL REFERENCES applications, asked_order text NOT NULL CHECK(asked_order IN('AB','BA')),
  phase text NOT NULL CHECK(phase IN('insert','final')), winner text CHECK(winner IN('A','B')), reason text, refs jsonb NOT NULL DEFAULT '[]',
  provider text NOT NULL, model text NOT NULL, prompt_version text, attempt smallint NOT NULL DEFAULT 1, fail_reason text, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE llm_ranking_run(posting_code text NOT NULL REFERENCES job_postings, version integer NOT NULL, phase text NOT NULL CHECK(phase IN('insert','final')),
  application_id bigint REFERENCES applications, comparisons smallint NOT NULL DEFAULT 0, model text, created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(posting_code, version));
CREATE TABLE llm_ranking(posting_code text NOT NULL, version integer NOT NULL, application_id bigint NOT NULL REFERENCES applications,
  position smallint NOT NULL, source text NOT NULL CHECK(source IN('llm','score_fallback')),
  PRIMARY KEY(posting_code, version, application_id), FOREIGN KEY(posting_code, version) REFERENCES llm_ranking_run);
CREATE TRIGGER rank_comparison_append BEFORE UPDATE OR DELETE ON rank_comparison FOR EACH ROW EXECUTE FUNCTION report_immutable();
CREATE TRIGGER llm_ranking_run_append BEFORE UPDATE OR DELETE ON llm_ranking_run FOR EACH ROW EXECUTE FUNCTION report_immutable();
CREATE TRIGGER llm_ranking_append BEFORE UPDATE OR DELETE ON llm_ranking FOR EACH ROW EXECUTE FUNCTION report_immutable();

-- ---------------------------------------------------------------- 공고별 평가 상태: 최종 결정이 열리는 조건(S3-70)
CREATE VIEW v_posting_eval_status AS
 SELECT p.posting_code, p.close_at, p.announce_at, (p.close_at IS NOT NULL AND now() >= p.close_at) AS closed,
        (SELECT count(*) FROM applications a WHERE a.posting_code=p.posting_code AND a.status IN('coding_waiting','coding','interview') AND a.purged_at IS NULL) AS active_examinees,
        (SELECT count(*) FROM applications a WHERE a.posting_code=p.posting_code AND a.status IN('report_ready','final_pass','final_fail') AND a.purged_at IS NULL) AS target_count,
        (SELECT count(DISTINCT r.application_id) FROM final_report r JOIN applications a USING(application_id) WHERE a.posting_code=p.posting_code AND a.purged_at IS NULL) AS evaluated_count,
        EXISTS(SELECT 1 FROM llm_ranking_run lr WHERE lr.posting_code=p.posting_code AND lr.phase='final') AS rank_final,
        (SELECT count(*) FROM rank_request q WHERE q.posting_code=p.posting_code AND q.status='pending') AS rank_pending
 FROM job_postings p;

-- ---------------------------------------------------------------- 순위·예비 합격자(저장하지 않고 뷰가 계산, S3-51·52)
CREATE VIEW v_final_ranking AS
WITH latest AS (SELECT DISTINCT ON (application_id) * FROM final_report ORDER BY application_id, created_at DESC, report_id DESC),
 cur AS (SELECT DISTINCT ON (posting_code) posting_code, version FROM llm_ranking_run ORDER BY posting_code, version DESC),
 base AS (
  SELECT a.posting_code, a.application_id, l.report_id, l.created_at AS report_at, l.interview_session_id, a.status,
         CASE WHEN l.conclusion IS NULL THEN NULL WHEN l.auto_hold THEN 'hold' ELSE l.conclusion END AS conclusion,
         (SELECT c.q3_scaled FROM coding_result c JOIN coding_session s USING(session_id) WHERE s.application_id=a.application_id ORDER BY c.created_at DESC LIMIT 1) AS q3_scaled,
         (SELECT c.q3_grade FROM coding_result c JOIN coding_session s USING(session_id) WHERE s.application_id=a.application_id ORDER BY c.created_at DESC LIMIT 1) AS q3_grade,
         ir.tech_score, gate_pass(a.application_id, l.interview_session_id) AS gate_pass,
         k.position AS llm_position
  FROM applications a JOIN latest l USING(application_id)
  LEFT JOIN interview_result ir ON ir.session_id=l.interview_session_id
  LEFT JOIN cur ON cur.posting_code=a.posting_code
  LEFT JOIN llm_ranking k ON k.posting_code=cur.posting_code AND k.version=cur.version AND k.application_id=a.application_id
  WHERE a.status IN('report_ready','final_pass','final_fail') AND a.purged_at IS NULL),
 ord AS (
  SELECT b.*, CASE WHEN b.conclusion='recommend' AND b.llm_position IS NOT NULL THEN 1 WHEN b.conclusion='recommend' THEN 2 ELSE 3 END AS grp,
         CASE WHEN b.conclusion='recommend' AND b.llm_position IS NOT NULL THEN 'llm' WHEN b.conclusion='recommend' THEN 'score_pending' ELSE 'score' END AS rank_source
  FROM base b),
 ranked AS (
  SELECT o.*, row_number() OVER (PARTITION BY posting_code ORDER BY grp, llm_position NULLS LAST, q3_scaled DESC NULLS LAST, tech_score DESC NULLS LAST, report_at) AS position
  FROM ord o),
 pol AS (SELECT preliminary_top, fill_score_min FROM hiring_policy WHERE id=1),
 llm_top AS (SELECT r.posting_code, r.application_id FROM ranked r, pol WHERE r.grp=1 AND r.llm_position <= pol.preliminary_top),
 fill AS (
  SELECT r.posting_code, r.application_id,
         row_number() OVER (PARTITION BY r.posting_code ORDER BY CASE r.conclusion WHEN 'hold' THEN 1 WHEN 'extra_interview' THEN 2 ELSE 3 END,
                            (CASE WHEN r.gate_pass THEN 0 ELSE 1 END), r.q3_scaled DESC NULLS LAST, r.tech_score DESC NULLS LAST, r.report_at) AS fill_no
  FROM ranked r, pol
  WHERE r.conclusion IN('hold','extra_interview','not_recommend') AND (r.q3_scaled > pol.fill_score_min OR r.tech_score > pol.fill_score_min))
SELECT r.posting_code, r.application_id, r.report_id, r.status, r.conclusion, r.q3_scaled, r.q3_grade, r.tech_score, r.gate_pass,
       r.llm_position, r.rank_source, r.position::int AS position,
       (t.application_id IS NOT NULL OR f.application_id IS NOT NULL) AS preliminary,
       CASE WHEN t.application_id IS NOT NULL THEN 'LLM 순위 상위'
            WHEN f.application_id IS NOT NULL THEN '차순위 충원: ' || CASE r.conclusion WHEN 'hold' THEN '자동 보류' WHEN 'extra_interview' THEN '추가 면접' ELSE '비추천' END END AS preliminary_reason,
       r.report_at
FROM ranked r
LEFT JOIN llm_top t USING(posting_code, application_id)
LEFT JOIN fill f ON f.posting_code=r.posting_code AND f.application_id=r.application_id
  AND f.fill_no <= greatest(0, (SELECT preliminary_top FROM hiring_policy WHERE id=1) - (SELECT count(*) FROM llm_top x WHERE x.posting_code=r.posting_code));

-- 화면용 보고서 뷰: 감정 칸이 없다(S3-N02). 점수는 원래 표에서 읽는다.
CREATE VIEW v_final_report_display AS
 SELECT r.report_id, r.application_id, r.status, r.conclusion, r.auto_hold, r.conclusion_reason, r.checks, r.judge, r.flags, r.created_at,
        k.q3_scaled, k.q3_grade, k.tech_score, k.gate_pass, k.position, k.rank_source, k.preliminary, k.preliminary_reason
 FROM final_report r LEFT JOIN v_final_ranking k USING(report_id);

-- ---------------------------------------------------------------- 최종 결정(쌓기만)
CREATE TABLE final_decisions(decision_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications,
  decision text NOT NULL CHECK(decision IN('pass','fail','hold')), decided_by bigint REFERENCES admin_accounts(account_id),
  decided_at timestamptz NOT NULL DEFAULT now(), interview_session_id bigint REFERENCES interview_session, coding_session_id bigint REFERENCES coding_session,
  reason text, report_id bigint REFERENCES final_report, rank_at_decision smallint, preliminary_at_decision boolean,
  preliminary_reason_at_decision jsonb, actor text,
  CONSTRAINT "DECISION_WHO" CHECK((decided_by IS NOT NULL AND actor IS NULL) OR (decided_by IS NULL AND actor='system:final_expired')));
CREATE TRIGGER final_decisions_append BEFORE UPDATE OR DELETE ON final_decisions FOR EACH ROW EXECUTE FUNCTION report_immutable();
-- 사람의 결정: 열린 뒤·발표일 전·최신 보고서로만(S3-70·73·75). 시스템 확정 행은 발표일 뒤에 들어온다.
CREATE FUNCTION decision_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE p record; latest bigint; st record;
BEGIN
  SELECT j.announce_at, j.posting_code INTO p FROM applications a JOIN job_postings j USING(posting_code) WHERE a.application_id=NEW.application_id;
  IF NEW.actor IS NULL THEN
    IF p.announce_at IS NOT NULL AND now() >= p.announce_at THEN RAISE EXCEPTION 'DECISION_WINDOW_CLOSED'; END IF;
    SELECT * INTO st FROM v_posting_eval_status WHERE posting_code=p.posting_code;
    IF NOT st.closed OR st.active_examinees>0 THEN RAISE EXCEPTION 'POSTING_EVAL_INCOMPLETE'; END IF;
    IF NOT st.rank_final THEN RAISE EXCEPTION 'POSTING_RANK_NOT_FINAL'; END IF;
    SELECT report_id INTO latest FROM final_report WHERE application_id=NEW.application_id ORDER BY created_at DESC, report_id DESC LIMIT 1;
    IF NEW.report_id IS DISTINCT FROM latest THEN RAISE EXCEPTION 'DECISION_STALE_REPORT'; END IF;
  END IF;
  RETURN NEW; END $$;
CREATE TRIGGER final_decisions_guard BEFORE INSERT ON final_decisions FOR EACH ROW EXECUTE FUNCTION decision_guard();

-- 전이: 보고서가 있어야 report_ready (DB-TRD 상태 규칙)
CREATE FUNCTION report_ready_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status='report_ready' AND OLD.status<>'report_ready' AND NOT EXISTS(SELECT 1 FROM final_report WHERE application_id=NEW.application_id) THEN
    RAISE EXCEPTION 'REPORT_REQUIRED'; END IF;
  RETURN NEW; END $$;
CREATE TRIGGER applications_report_ready BEFORE UPDATE ON applications FOR EACH ROW EXECUTE FUNCTION report_ready_guard();

-- 발표일 확정 대상(v_final_due): 발표일이 지났고 아직 최종 상태가 아닌 건
CREATE VIEW v_final_due AS
 SELECT a.application_id, a.posting_code, j.announce_at,
        (SELECT d.decision FROM final_decisions d WHERE d.application_id=a.application_id AND d.actor IS NULL ORDER BY d.decided_at DESC, d.decision_id DESC LIMIT 1) AS last_decision
 FROM applications a JOIN job_postings j USING(posting_code)
 WHERE a.status='report_ready' AND a.purged_at IS NULL AND j.announce_at IS NOT NULL AND now() >= j.announce_at;

-- 점검 뷰(S3-N01): tier 1·2 가 든 외부 호출. 항상 0건이어야 한다. affect_agent 는 사내 모델이라 provider 로 가린다.
CREATE VIEW v_final_confidential_external AS SELECT * FROM final_report_llm_call WHERE min_tier IN(1,2) AND provider<>'ollama';

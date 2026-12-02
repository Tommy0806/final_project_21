-- 0006 S0 1차 서류(DB-TRD 묶음 6~8, 통합 TRD 3·7절). 계정주 승인: 2026-11-16 "나머지도 다 구현해줘".
-- DB-TRD 와 달리 한 것: ① rubrics 표가 아직 없어 screening_evaluations 의 rubric_id·rubric_version 을 두지 않았다(수상·자격 루브릭은 CRT-01 문서를 직접 읽는다)
--   ② screening_evaluations 에 corpus_version·revision·status·fallbacks·llm_calls 를 더했다 ③ job_postings.required_langs 를 더했다(하드 필터의 필수 언어)
--   ④ resume_text_units 에 summary_status 를 더했다(original_fallback 표시) ⑤ 이력서는 resumes.extracted(확정값)를 읽는다. resume_* 정규화 표는 지원서 단계(03)에서 더한다.
-- 평가는 점수가 없다(S0-20). 점수 칸은 어디에도 없다. 기록은 쌓기만 한다(R10).

ALTER TABLE job_postings ADD COLUMN required_langs text[] NOT NULL DEFAULT '{}';

CREATE TABLE retrieval_pairs(query_kind text PRIMARY KEY, source_fields text[] NOT NULL, target_doc_types text[] NOT NULL DEFAULT '{}', target_tiers smallint[] NOT NULL,
  target_stage text NOT NULL, target_secs text[], filter_by text[] NOT NULL DEFAULT '{}', method text NOT NULL, top_k smallint NOT NULL, phase text NOT NULL,
  status text NOT NULL CHECK(status IN('active','inactive')), target_doc_ids text[], exclude_secs text[]);
INSERT INTO retrieval_pairs(query_kind,source_fields,target_doc_types,target_tiers,target_stage,filter_by,method,top_k,phase,status,target_doc_ids,exclude_secs) VALUES
 ('strength_vs_jdcheck','{career_duty,skills}','{criteria}','{0}','1차','{dept,level}','hybrid_rrf',5,'S0','active','{CRT-JDC}',NULL),
 ('resume_vs_hrq','{motivation,career_duty,skills,project}','{criteria}','{0}','1차','{hrq_doc}','hybrid_rrf',5,'S0','active','{HRQ}','{s2}'),
 ('tech_vs_hrq_req','{tech_experience,motivation,career_duty,skills,project}','{}','{0}','1차','{application_id}','hybrid_rrf',3,'S0','active',NULL,NULL),
 ('project_vs_project','{project}','{project}','{3}','1차','{dept,level}','hybrid_rrf',3,'S0','active','{PUB,PRJ}',NULL),
 ('tech_vs_project','{tech_experience}','{project}','{3}','1차','{dept,level}','hybrid_rrf',3,'S0','active','{PUB,PRJ}',NULL),
 ('tech_vs_incident','{career_duty,skills,project,tech_experience}','{incident}','{3}','1차','{dept,level}','hybrid_rrf',3,'S0','active','{INC}',NULL),
 ('hyde_talent','{wish,personality}','{talent}','{0}','2차','{}','hyde_hybrid_rrf',3,'handoff','active','{TAL-02}',NULL);

CREATE TABLE resume_text_units(unit_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications, source_field text NOT NULL, source_ord smallint NOT NULL DEFAULT 0,
  phase text NOT NULL CHECK(phase IN('S0','handoff')), original text NOT NULL, char_len integer, summary text, summary_status text CHECK(summary_status IN('ok','original_fallback','short')),
  summary_model text, summary_prompt_ver text, embedding vector(1024), embed_model text, revision integer NOT NULL DEFAULT 1, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(application_id, source_field, source_ord, phase));
-- original 은 가린 글이다(R5). 이름·학교·회사·연락처는 가린 뒤에만 이 표에 들어온다.

CREATE TABLE screening_evaluations(evaluation_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications, corpus_version text NOT NULL REFERENCES corpus_versions(corpus_version),
  revision integer NOT NULL DEFAULT 1, status text NOT NULL CHECK(status IN('ok','failed')), rationale text, evidence_ids bigint[] NOT NULL DEFAULT '{}', llm_model text, prompt_version text NOT NULL,
  verify_status text NOT NULL DEFAULT 'passed', opinion jsonb NOT NULL DEFAULT '{}', issues text[] NOT NULL DEFAULT '{}', dept_opinion text,
  conclusion text CHECK(conclusion IN('recommend','not_recommend','hold')), conclusion_reason text, fallbacks text[] NOT NULL DEFAULT '{}', llm_calls smallint NOT NULL DEFAULT 0 CHECK(llm_calls BETWEEN 0 AND 3),
  created_at timestamptz NOT NULL DEFAULT now(), CONSTRAINT "EVAL_FAILED_NO_CONCLUSION" CHECK(status<>'failed' OR conclusion IS NULL));
CREATE TABLE screening_labels(evaluation_id bigint NOT NULL REFERENCES screening_evaluations, requirement_id text NOT NULL, kind text NOT NULL CHECK(kind IN('required','preferred')),
  requirement text NOT NULL, label text NOT NULL CHECK(label IN('충족','부분','부족','근거 없음')), candidate_quote text, source_field text, chunk_id text, reason text NOT NULL, corpus_version text,
  PRIMARY KEY(evaluation_id, requirement_id));
CREATE TABLE resume_evidence(evidence_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications, query_kind text NOT NULL REFERENCES retrieval_pairs,
  unit_ids bigint[] NOT NULL DEFAULT '{}', hyde_text text, chunk_id text, rank smallint, rrf_score real, bm25_rank smallint, vec_rank smallint, rerank_score real,
  notes text[] NOT NULL DEFAULT '{}', corpus_version text, created_at timestamptz NOT NULL DEFAULT now());
-- 1차 근거는 tier 0·3 뿐이다(S0-14, R4). tier 1·2 청크 저장 시도는 거부한다.
CREATE FUNCTION evidence_scope_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE t smallint;
BEGIN
  IF NEW.chunk_id IS NOT NULL THEN
    SELECT d.tier INTO t FROM doc_chunks c JOIN company_docs d USING(doc_id) WHERE c.chunk_id=NEW.chunk_id;
    IF t IN (1,2) THEN RAISE EXCEPTION 'EVIDENCE_OUT_OF_SCOPE'; END IF;
  END IF;
  RETURN NEW; END $$;
CREATE TRIGGER resume_evidence_scope BEFORE INSERT ON resume_evidence FOR EACH ROW EXECUTE FUNCTION evidence_scope_guard();
CREATE TRIGGER screening_labels_scope BEFORE INSERT ON screening_labels FOR EACH ROW EXECUTE FUNCTION evidence_scope_guard();
CREATE TABLE resume_similarity(application_id bigint NOT NULL REFERENCES applications, query_kind text NOT NULL REFERENCES retrieval_pairs, unit_id bigint NOT NULL REFERENCES resume_text_units,
  source_field text NOT NULL, source_ord smallint NOT NULL DEFAULT 0, chunk_id text NOT NULL, bm25_rank smallint, vec_rank smallint, dense_mode text NOT NULL DEFAULT 'summary',
  rerank_score real, rrf_score real, corpus_version text, created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(application_id, query_kind, unit_id, chunk_id));
CREATE TABLE screening_similarity_opinions(evaluation_id bigint NOT NULL REFERENCES screening_evaluations, application_id bigint NOT NULL REFERENCES applications, chunk_id text NOT NULL,
  item text NOT NULL, opinion text NOT NULL, corpus_version text, PRIMARY KEY(evaluation_id, chunk_id, item));
CREATE TABLE screening_filters(application_id bigint NOT NULL REFERENCES applications, rule text NOT NULL, passed boolean, detail jsonb NOT NULL DEFAULT '{}', checked_at timestamptz NOT NULL DEFAULT now(),
  note text, sparse boolean, sparse_reason text, PRIMARY KEY(application_id, rule));

-- 담당자 1차 결정(쌓기만). 평가가 시작된 뒤(T+7)부터 T+14 까지 몇 번이든(S0-46·47).
CREATE TABLE screening_decisions(decision_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications, decision text NOT NULL CHECK(decision IN('pass','fail','hold')),
  decided_by bigint REFERENCES admin_accounts(account_id), decided_at timestamptz NOT NULL DEFAULT now(), evaluation_id bigint REFERENCES screening_evaluations, reason text, actor text,
  CONSTRAINT "SCREEN_DECISION_WHO" CHECK((decided_by IS NOT NULL AND actor IS NULL) OR (decided_by IS NULL AND actor='system:screen_expired')));
CREATE FUNCTION screening_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' AND coalesce(current_setting('app.purging', true),'')='on' THEN RETURN OLD; END IF;
  RAISE EXCEPTION 'SCREENING_IMMUTABLE'; END $$;
CREATE TRIGGER screening_evaluations_immutable BEFORE UPDATE OR DELETE ON screening_evaluations FOR EACH ROW EXECUTE FUNCTION screening_immutable();
CREATE TRIGGER screening_labels_immutable BEFORE UPDATE OR DELETE ON screening_labels FOR EACH ROW EXECUTE FUNCTION screening_immutable();
CREATE TRIGGER screening_decisions_immutable BEFORE UPDATE OR DELETE ON screening_decisions FOR EACH ROW EXECUTE FUNCTION screening_immutable();
CREATE FUNCTION screening_decision_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE p record;
BEGIN
  IF NEW.actor IS NULL THEN
    SELECT j.screen_start_at, j.screen_due_at INTO p FROM applications a JOIN job_postings j USING(posting_code) WHERE a.application_id=NEW.application_id;
    IF p.screen_due_at IS NOT NULL AND now() >= p.screen_due_at THEN RAISE EXCEPTION 'DECISION_WINDOW_CLOSED'; END IF;
    IF p.screen_start_at IS NULL OR now() < p.screen_start_at THEN RAISE EXCEPTION 'SCREEN_NOT_OPEN'; END IF;
    IF (SELECT status FROM applications WHERE application_id=NEW.application_id) NOT IN('submitted') THEN RAISE EXCEPTION 'SCREEN_ALREADY_FINAL'; END IF;
  END IF;
  RETURN NEW; END $$;
CREATE TRIGGER screening_decisions_guard BEFORE INSERT ON screening_decisions FOR EACH ROW EXECUTE FUNCTION screening_decision_guard();

-- 날짜 신호 대상
CREATE VIEW v_screen_start_due AS
 SELECT a.application_id, a.posting_code FROM applications a JOIN job_postings p USING(posting_code)
 WHERE a.status='submitted' AND a.withdrawn_at IS NULL AND a.purged_at IS NULL AND p.screen_start_at IS NOT NULL AND now() >= p.screen_start_at
   AND NOT EXISTS(SELECT 1 FROM screening_evaluations e WHERE e.application_id=a.application_id);
CREATE VIEW v_screen_due AS
 SELECT a.application_id, a.posting_code,
        (SELECT d.decision FROM screening_decisions d WHERE d.application_id=a.application_id AND d.actor IS NULL ORDER BY d.decided_at DESC, d.decision_id DESC LIMIT 1) AS last_decision
 FROM applications a JOIN job_postings p USING(posting_code)
 WHERE a.status='submitted' AND a.withdrawn_at IS NULL AND a.purged_at IS NULL AND p.screen_due_at IS NOT NULL AND now() >= p.screen_due_at;

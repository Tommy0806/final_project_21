-- 0001 S2 수직 조각 핵심 표 (DB-TRD 이름 기준). 감정 표와 S0/S1 본 표는 뒤 migration.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE products(code text PRIMARY KEY, name text NOT NULL, is_public boolean NOT NULL DEFAULT false,
  source_doc text, created_by text NOT NULL DEFAULT 'system', created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE corpus_versions(corpus_version text PRIMARY KEY, is_active boolean NOT NULL DEFAULT true,
  loaded_at timestamptz NOT NULL DEFAULT now(), chunk_count integer NOT NULL DEFAULT 0, note text,
  seq integer NOT NULL UNIQUE);

CREATE TABLE company_docs(doc_id text PRIMARY KEY, doc_type text NOT NULL, title text NOT NULL,
  tier smallint NOT NULL CHECK(tier BETWEEN 0 AND 3), topic text REFERENCES products(code),
  disclosure text NOT NULL, status text, stages text[] NOT NULL DEFAULT '{}', source_file text NOT NULL,
  raw_text text NOT NULL, meta jsonb NOT NULL DEFAULT '{}', version integer NOT NULL DEFAULT 1,
  is_active boolean NOT NULL DEFAULT true, updated_at timestamptz NOT NULL DEFAULT now(),
  paired_doc text REFERENCES company_docs(doc_id),
  forbid_status text NOT NULL DEFAULT 'none' CHECK(forbid_status IN('none','proposed','confirmed')));

CREATE TABLE doc_chunks(chunk_id text PRIMARY KEY, doc_id text NOT NULL REFERENCES company_docs(doc_id),
  ord smallint NOT NULL, sec text NOT NULL, heading text NOT NULL, topic text REFERENCES products(code),
  dept text[] NOT NULL DEFAULT '{}', level text[] NOT NULL DEFAULT '{}', ct_band text NOT NULL DEFAULT '',
  related text[] NOT NULL DEFAULT '{}', forbid text[] NOT NULL DEFAULT '{}',
  chunk_text text NOT NULL, embed_text text NOT NULL, embedding vector(1024), embed_model text,
  algo text, first_version text NOT NULL REFERENCES corpus_versions(corpus_version),
  section_visibility text CHECK(section_visibility IN('situation','hidden','excluded')),
  visibility_source text CHECK(visibility_source IN('title_rule','llm','human')));
CREATE INDEX doc_chunks_hnsw ON doc_chunks USING hnsw (embedding vector_cosine_ops) WITH (m=16, ef_construction=64);
CREATE INDEX doc_chunks_doc ON doc_chunks(doc_id);

CREATE TABLE chunk_versions(corpus_version text NOT NULL REFERENCES corpus_versions(corpus_version),
  chunk_id text NOT NULL, doc_id text NOT NULL, doc_type text NOT NULL, tier smallint, stages text[] NOT NULL DEFAULT '{}',
  disclosure text, sec text, heading text, chunk_text text NOT NULL, PRIMARY KEY(corpus_version, chunk_id));
CREATE FUNCTION chunk_versions_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'CHUNK_VERSION_IMMUTABLE'; END $$;
CREATE TRIGGER chunk_versions_ro BEFORE UPDATE OR DELETE ON chunk_versions
  FOR EACH ROW EXECUTE FUNCTION chunk_versions_immutable();

CREATE TABLE admin_accounts(account_id bigserial PRIMARY KEY, login_id text NOT NULL UNIQUE,
  password_hash text NOT NULL, display_name text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE job_postings(posting_code text PRIMARY KEY, title text NOT NULL, public_title text NOT NULL,
  job_family text NOT NULL, topic text NOT NULL REFERENCES products(code), hrq_doc text,
  status text NOT NULL DEFAULT 'draft', career_levels text[] NOT NULL DEFAULT '{}',
  apply_until timestamptz, edit_until timestamptz, screen_start_at timestamptz, screen_due_at timestamptz,
  exam_from timestamptz, close_at timestamptz, announce_at timestamptz,
  corpus_version text REFERENCES corpus_versions(corpus_version), published_at timestamptz);
CREATE FUNCTION posting_version_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.status='open' AND NEW.corpus_version IS DISTINCT FROM OLD.corpus_version THEN
    RAISE EXCEPTION 'POSTING_VERSION_IMMUTABLE'; END IF;
  RETURN NEW; END $$;
CREATE TRIGGER posting_ver_guard BEFORE UPDATE ON job_postings FOR EACH ROW EXECUTE FUNCTION posting_version_immutable();

CREATE TABLE candidates(candidate_id bigserial PRIMARY KEY, is_test boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE candidate_pii(candidate_id bigint PRIMARY KEY REFERENCES candidates, name text NOT NULL,
  gender text, birth_date date, phone text, email text, address text, github_url text,
  purge_after date, photo_path text);

CREATE TABLE applications(application_id bigserial PRIMARY KEY, candidate_id bigint NOT NULL REFERENCES candidates,
  posting_code text NOT NULL REFERENCES job_postings, status text NOT NULL, as_of date NOT NULL DEFAULT current_date,
  submitted_at timestamptz NOT NULL DEFAULT now(), retain_until timestamptz, revision integer NOT NULL DEFAULT 1,
  application_no integer NOT NULL DEFAULT 1, withdrawn_at timestamptz,
  withdrawn_stage text CHECK(withdrawn_stage IN('pre_screen','exam')), is_test boolean NOT NULL DEFAULT false);

CREATE TABLE status_transitions(from_status text, to_status text, note text NOT NULL DEFAULT '', PRIMARY KEY(from_status,to_status));
INSERT INTO status_transitions(from_status,to_status) VALUES
 ('submitted','screen_passed'),('submitted','screen_rejected'),('screen_passed','coding_waiting'),
 ('coding_waiting','coding'),('coding','interview'),('interview','report_ready'),
 ('report_ready','final_pass'),('report_ready','final_fail'),
 ('coding_waiting','no_show'),('coding','no_show'),('interview','no_show'),
 ('submitted','withdrawn'),('screen_passed','withdrawn'),('coding_waiting','withdrawn'),('coding','withdrawn'),
 ('interview','withdrawn'),('report_ready','withdrawn');
CREATE FUNCTION guard_status_transition() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='INSERT' THEN
    IF NEW.status<>'submitted' AND coalesce(current_setting('app.allow_seed_status',true),'')<>'on' THEN
      RAISE EXCEPTION 'STATUS_INSERT'; END IF;
  ELSIF NEW.status<>OLD.status THEN
    IF NOT EXISTS(SELECT 1 FROM status_transitions WHERE from_status=OLD.status AND to_status=NEW.status) THEN
      RAISE EXCEPTION 'STATUS_TRANSITION'; END IF;
  END IF; RETURN NEW; END $$;
CREATE TRIGGER applications_status_guard BEFORE INSERT OR UPDATE ON applications
  FOR EACH ROW EXECUTE FUNCTION guard_status_transition();

CREATE TABLE resumes(resume_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications,
  form_version text NOT NULL DEFAULT 'v0.3', file_name text, file_sha256 text, headline text,
  extracted jsonb NOT NULL, loaded_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz,
  revision integer NOT NULL DEFAULT 1, source text NOT NULL CHECK(source IN('pdf','form','fixture')));

CREATE TABLE applicant_consents(application_id bigint REFERENCES applications,
  kind text CHECK(kind IN('external_ai','biometric','affect')), agreed boolean NOT NULL,
  at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(application_id,kind));

CREATE TABLE handoff(application_id bigint PRIMARY KEY REFERENCES applications, check_in_list jsonb NOT NULL DEFAULT '[]',
  weak_value text, weak_basis text, coverage jsonb NOT NULL DEFAULT '{}', hyde_doc text,
  is_synthetic boolean NOT NULL DEFAULT false, llm_model text, prompt_version text, flags text[] NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE coding_session(session_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications,
  status text NOT NULL DEFAULT 'finished', started_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE coding_result(session_id bigint PRIMARY KEY REFERENCES coding_session, q3_scaled numeric(5,2),
  weakness_summary jsonb, interview_band text CHECK(interview_band IN('하','중','상')), band_source text,
  fallback_flags text[] NOT NULL DEFAULT '{}', created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE device_check(application_id bigint REFERENCES applications, try_no smallint, ok boolean NOT NULL,
  detail jsonb NOT NULL DEFAULT '{}', checked_at timestamptz NOT NULL DEFAULT now(), phase text NOT NULL,
  PRIMARY KEY(application_id,try_no), CONSTRAINT "DEVICE_TRIES" CHECK(try_no BETWEEN 1 AND 3));
CREATE TABLE exam_heartbeat(application_id bigint PRIMARY KEY REFERENCES applications, phase text NOT NULL,
  last_seen_at timestamptz NOT NULL);

CREATE TABLE admin_notifications(notice_id bigserial PRIMARY KEY,
  kind text NOT NULL CHECK(kind IN('staffing_pending','posting_draft','posting_blocked','posting_opened','screen_due','final_due','resume_sparse','doc_review','notice_failed','device_check_failed','report_delayed','job_failed')),
  application_id bigint REFERENCES applications, body text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now(), read_at timestamptz);

CREATE TABLE interview_session(session_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications,
  thread_id text, graph_version text NOT NULL, corpus_version text NOT NULL REFERENCES corpus_versions,
  start_band text NOT NULL CHECK(start_band IN('하','중','상')), band_source text NOT NULL,
  topic_order text[] NOT NULL DEFAULT '{}', consent_api boolean NOT NULL, q1_source text, status text NOT NULL,
  settings jsonb NOT NULL DEFAULT '{}', started_at timestamptz NOT NULL DEFAULT now(), ended_at timestamptz,
  CONSTRAINT "INTERVIEW_SESSION_STATUS" CHECK(status IN('ready','running','paused','finished','aborted','no_show')));
CREATE UNIQUE INDEX interview_one_live ON interview_session(application_id) WHERE status IN('ready','running','paused');

CREATE TABLE interview_turn(session_id bigint NOT NULL REFERENCES interview_session, item smallint NOT NULL,
  kind text NOT NULL, track text NOT NULL, topic text, band text, band_wanted text, depth smallint,
  retry_of smallint, retry_reason text, retry_mode text, question text NOT NULL, answer text,
  answer_status text CHECK(answer_status IN('ok','timeout','silent','no_stt')),
  min_tier smallint NOT NULL DEFAULT 0, jdc_id text, card_ids text[] NOT NULL DEFAULT '{}',
  fallback boolean NOT NULL DEFAULT false, checks jsonb NOT NULL DEFAULT '{}', meta jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(), supp_of smallint,
  answer_source text CHECK(answer_source IN('voice','text')), answer_raw text, answer_edit_ratio numeric,
  answer_input_ms integer, replay_used boolean NOT NULL DEFAULT false, PRIMARY KEY(session_id,item));

CREATE TABLE interview_evidence(session_id bigint, item smallint, role text, corpus_version text NOT NULL,
  chunk_id text, ord smallint NOT NULL, rrf_rank integer, filter_ok boolean,
  PRIMARY KEY(session_id,item,role,chunk_id), FOREIGN KEY(session_id,item) REFERENCES interview_turn,
  FOREIGN KEY(corpus_version,chunk_id) REFERENCES chunk_versions);

CREATE TABLE interview_eval(session_id bigint, item smallint, scores jsonb, total numeric(5,2),
  parse_error boolean NOT NULL DEFAULT false, strength text, weakness text, comment text, good_quote text,
  good_quote_valid boolean, card_signal_met boolean, card_signal_quote text, card_signal_reason text,
  ce_answer_relevance real, opinion text, consistency text, follow_check text, evidence_quotes jsonb,
  eval_model text, eval_prompt_version text, PRIMARY KEY(session_id,item),
  FOREIGN KEY(session_id,item) REFERENCES interview_turn);
CREATE TABLE interview_context_eval(session_id bigint, item smallint, model text, score real, weak_claims jsonb,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(session_id,item,model),
  FOREIGN KEY(session_id,item) REFERENCES interview_turn);
CREATE TABLE interview_card_hits(hit_id bigserial PRIMARY KEY, session_id bigint NOT NULL REFERENCES interview_session,
  item smallint NOT NULL, card_doc text NOT NULL REFERENCES company_docs, quote text NOT NULL CHECK(length(quote)>=10),
  created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(session_id,item,card_doc));
CREATE TABLE interview_result(session_id bigint PRIMARY KEY REFERENCES interview_session, tech_score numeric(5,2),
  tech_base numeric(6,2), score_rows jsonb, report jsonb, recommendation text, report_model text,
  report_prompt_version text, corpus_version text, graph_version text, created_at timestamptz NOT NULL DEFAULT now(),
  provisional boolean NOT NULL DEFAULT false, provisional_reason text);
CREATE TABLE interview_llm_call(call_id bigserial PRIMARY KEY, session_id bigint NOT NULL REFERENCES interview_session,
  item smallint, provider text NOT NULL, model text NOT NULL, min_tier smallint NOT NULL,
  route text NOT NULL DEFAULT 'external', purpose text NOT NULL, input_hash text, input_tokens integer,
  output_tokens integer, latency_ms integer, retries smallint NOT NULL DEFAULT 0, fail_reason text,
  created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE proctor_events(event_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications,
  phase text NOT NULL CHECK(phase IN('coding','interview')), session_id bigint REFERENCES interview_session, item smallint,
  kind text NOT NULL CHECK(kind IN('no_face','multi_face','identity_mismatch','tab_hidden')), detail jsonb,
  at timestamptz NOT NULL DEFAULT now());

-- 점검 뷰(IV-91): tier 1·2가 든 호출이 외부 경로로 나간 행. 항상 0건이어야 한다. tts는 질문 글뿐이라 예외로 따로 센다.
CREATE VIEW v_interview_confidential_external AS
  SELECT * FROM interview_llm_call WHERE min_tier IN(1,2) AND route='external' AND purpose<>'tts';

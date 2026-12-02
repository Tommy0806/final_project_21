-- 0009 D 문서 편입 에이전트·인력 요청·공고(DB-TRD 묶음 4~5, 통합 TRD 6절). 계정주 승인: 2026-11-16 "나머지도 다 구현해줘".
-- DB-TRD 와 달리 한 것: ① 도구 호출 기록은 doc_tool_calls 표로 둔다(표 대신 jsonb 로 둘지 1단계에서 정한다고 했던 것) ② 레벨별 인원은 posting_levels 표 ③ 번역 캐시 doc_translations
--   ④ 코퍼스 잠금 corpus_lock·판 기록 corpus_write_log 를 DB 에 둔다(DOC-02). 폴더에 의존하는 운영 경로는 없다.
-- 문서 확인 전에는 검색에 실리지 않는다(DOC-56): v_search_chunks 와 rag.search 가 같은 조건을 쓴다.

CREATE TABLE doc_runs(run_id bigserial PRIMARY KEY, file_name text NOT NULL, file_sha256 text NOT NULL, uploaded_by bigint REFERENCES admin_accounts(account_id),
  status text NOT NULL DEFAULT 'reading' CHECK(status IN('reading','classifying','generating','awaiting_confirm','applied','awaiting_staffing','posting_draft','posted','rejected','held','failed','non_tech_pending')),
  label text CHECK(label IN('tech','non_tech','unrelated')), doc_kind text, hr_content boolean, hold_reason text, reject_reason text,
  tool_errors smallint NOT NULL DEFAULT 0, llm_calls smallint NOT NULL DEFAULT 0, steps smallint NOT NULL DEFAULT 0, regen jsonb NOT NULL DEFAULT '{}',
  confirm_status text NOT NULL DEFAULT 'pending' CHECK(confirm_status IN('pending','confirmed')), confirmed_by bigint REFERENCES admin_accounts(account_id), confirmed_at timestamptz,
  file_bytes bytea, body_text text, ko_text text, chunks jsonb NOT NULL DEFAULT '[]', proposals jsonb NOT NULL DEFAULT '{}', topic text, product text, summary text,
  corpus_version text, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX doc_runs_sha ON doc_runs(file_sha256);

ALTER TABLE company_docs ADD COLUMN run_id bigint REFERENCES doc_runs, ADD COLUMN superseded_by text REFERENCES company_docs(doc_id), ADD COLUMN superseded_from_version text REFERENCES corpus_versions(corpus_version),
  ADD COLUMN confirmed_by bigint REFERENCES admin_accounts(account_id), ADD COLUMN confirmed_at timestamptz;

CREATE TABLE doc_tool_calls(call_id bigserial PRIMARY KEY, run_id bigint NOT NULL REFERENCES doc_runs, step smallint NOT NULL, tool text NOT NULL, args jsonb NOT NULL DEFAULT '{}',
  result jsonb NOT NULL DEFAULT '{}', ok boolean NOT NULL, error text, llm_calls smallint NOT NULL DEFAULT 0, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE doc_translations(file_sha256 text PRIMARY KEY, ko_text text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE doc_edits(edit_id bigserial PRIMARY KEY, doc_id text NOT NULL REFERENCES company_docs, field text NOT NULL, old_value text, new_value text, edited_by bigint NOT NULL REFERENCES admin_accounts(account_id), edited_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE corpus_lock(id smallint PRIMARY KEY CHECK(id=1), holder text, locked_at timestamptz);
INSERT INTO corpus_lock(id) VALUES(1);
CREATE TABLE corpus_write_log(log_id bigserial PRIMARY KEY, corpus_version text NOT NULL, run_id bigint REFERENCES doc_runs, file_name text, source text NOT NULL,
  status text NOT NULL CHECK(status IN('applied','rolled_back')), steps text[] NOT NULL DEFAULT '{}', detail jsonb NOT NULL DEFAULT '{}', at timestamptz NOT NULL DEFAULT now());
-- 판 이름은 중복할 수 없다(DOC-54): 적용된 판은 한 줄만
CREATE UNIQUE INDEX corpus_write_log_applied_version ON corpus_write_log(corpus_version) WHERE status='applied';

CREATE TABLE staffing_requests(request_id bigserial PRIMARY KEY, run_id bigint NOT NULL REFERENCES doc_runs, status text NOT NULL DEFAULT 'pending' CHECK(status IN('pending','confirmed','rejected')),
  llm_proposal jsonb NOT NULL, final jsonb, product_code text, decided_by bigint REFERENCES admin_accounts(account_id), decided_at timestamptz, reject_reason text,
  created_at timestamptz NOT NULL DEFAULT now(), CONSTRAINT "STAFFING_REJECT_REASON" CHECK(status<>'rejected' OR reject_reason IS NOT NULL));

ALTER TABLE job_postings ADD COLUMN staffing_request_id bigint REFERENCES staffing_requests, ADD COLUMN run_id bigint REFERENCES doc_runs, ADD COLUMN body text, ADD COLUMN body_ai text,
  ADD COLUMN body_edited boolean NOT NULL DEFAULT false, ADD COLUMN body_check jsonb, ADD COLUMN created_by text NOT NULL DEFAULT 'system:doc_agent', ADD COLUMN decided_by bigint REFERENCES admin_accounts(account_id),
  ADD COLUMN level_mode text CHECK(level_mode IN('split','bundle')), ADD COLUMN coding_langs text[], ADD COLUMN coding_minutes smallint;
-- 지원자 화면에는 공고 코드(JP-…)를 보이지 않는다: 추측할 수 없는 공개 식별자를 따로 둔다.
ALTER TABLE job_postings ADD COLUMN public_id text UNIQUE DEFAULT substr(md5(random()::text || clock_timestamp()::text), 1, 12);
UPDATE job_postings SET public_id=substr(md5(random()::text || posting_code), 1, 12) WHERE public_id IS NULL;
CREATE TABLE posting_levels(posting_code text NOT NULL REFERENCES job_postings, level text NOT NULL CHECK(level IN('신입','주니어','시니어')), headcount smallint NOT NULL CHECK(headcount>=0),
  PRIMARY KEY(posting_code, level));

-- 게시한 공고의 레벨·인원은 바꿀 수 없다(DOC-103). 게시 전(pending_publish)에만 고친다.
CREATE FUNCTION posting_levels_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE st text;
BEGIN
  SELECT status INTO st FROM job_postings WHERE posting_code=coalesce(NEW.posting_code, OLD.posting_code);
  IF st IS NOT NULL AND st<>'pending_publish' THEN RAISE EXCEPTION 'POSTING_LEVELS_LOCKED'; END IF;
  RETURN coalesce(NEW, OLD); END $$;
CREATE TRIGGER posting_levels_lock BEFORE INSERT OR UPDATE OR DELETE ON posting_levels FOR EACH ROW EXECUTE FUNCTION posting_levels_guard();

-- 게시 전 상태는 '게시 대기'(pending_publish), 게시하면 open 이 되고 그때 코퍼스 판이 고정된다(R11, 기존 트리거). 날짜 순서는 DB 가 지킨다(POSTING_DATES_ORDER).
CREATE FUNCTION posting_dates_order() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status='open' AND NEW.apply_until IS NOT NULL THEN
    IF NOT (NEW.apply_until < NEW.edit_until AND NEW.edit_until < NEW.screen_start_at AND NEW.screen_start_at <= NEW.screen_due_at AND NEW.screen_due_at <= NEW.exam_from
            AND NEW.exam_from < NEW.close_at AND NEW.close_at <= NEW.announce_at) THEN RAISE EXCEPTION 'POSTING_DATES_ORDER'; END IF;
  END IF;
  RETURN NEW; END $$;
CREATE TRIGGER posting_dates_guard BEFORE INSERT OR UPDATE ON job_postings FOR EACH ROW EXECUTE FUNCTION posting_dates_order();

-- 판 보관 표는 고칠 수 없다(R10). 단 방금 만든 문서를 같은 작업에서 되돌릴 때(app.corpus_rollback=on)만 지울 수 있다(DOC-52·53·90). UPDATE 는 어떤 경우에도 거부한다.
CREATE OR REPLACE FUNCTION chunk_versions_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' AND coalesce(current_setting('app.corpus_rollback', true),'')='on' THEN RETURN OLD; END IF;
  RAISE EXCEPTION 'CHUNK_VERSION_IMMUTABLE'; END $$;

-- 검색 뷰: 확인된 문서(run_id 가 없거나 확인됨)의 청크만. 꼬리 검색은 tier 1·2 이면 forbid_status=confirmed 문서만. 대체된 문서는 뷰가 아니라 검색 함수가 공고의 판으로 뺀다(DOC-59a).
CREATE VIEW v_search_chunks AS
 SELECT c.chunk_id, c.doc_id, d.tier, c.first_version, c.section_visibility, d.forbid_status, d.superseded_from_version
 FROM doc_chunks c JOIN company_docs d USING(doc_id)
 WHERE d.is_active AND (d.run_id IS NULL OR EXISTS(SELECT 1 FROM doc_runs r WHERE r.run_id=d.run_id AND r.confirm_status='confirmed'))
   AND (d.tier NOT IN(1,2) OR d.forbid_status='confirmed' OR d.run_id IS NULL);

-- D 계정 권한(DOC-04): D 의 노드는 지원자·평가 표를 읽거나 쓰지 않는다. 역할만 만들고 필요한 표만 준다(시험이 확인한다).
DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='doc_agent') THEN CREATE ROLE doc_agent NOLOGIN; END IF;
END $$;
GRANT SELECT, INSERT, UPDATE ON doc_runs, doc_tool_calls, doc_translations, staffing_requests, corpus_write_log, corpus_lock, doc_edits TO doc_agent;
GRANT SELECT, INSERT, UPDATE ON company_docs, doc_chunks, chunk_versions, corpus_versions, products, retrieval_pairs TO doc_agent;
GRANT SELECT, INSERT, UPDATE ON job_postings, posting_levels TO doc_agent;
GRANT SELECT ON admin_accounts TO doc_agent;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO doc_agent;

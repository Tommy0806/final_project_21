DROP VIEW IF EXISTS v_search_chunks;
CREATE OR REPLACE FUNCTION chunk_versions_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'CHUNK_VERSION_IMMUTABLE'; END $$;
DROP TRIGGER IF EXISTS posting_dates_guard ON job_postings;
DROP FUNCTION IF EXISTS posting_dates_order();
DROP TRIGGER IF EXISTS posting_levels_lock ON posting_levels;
DROP TABLE IF EXISTS posting_levels CASCADE;
DROP FUNCTION IF EXISTS posting_levels_guard();
ALTER TABLE job_postings DROP COLUMN IF EXISTS staffing_request_id, DROP COLUMN IF EXISTS run_id, DROP COLUMN IF EXISTS body, DROP COLUMN IF EXISTS body_ai, DROP COLUMN IF EXISTS body_edited,
  DROP COLUMN IF EXISTS public_id, DROP COLUMN IF EXISTS body_check, DROP COLUMN IF EXISTS created_by, DROP COLUMN IF EXISTS decided_by, DROP COLUMN IF EXISTS level_mode, DROP COLUMN IF EXISTS coding_langs, DROP COLUMN IF EXISTS coding_minutes;
DROP TABLE IF EXISTS staffing_requests, corpus_write_log, corpus_lock, doc_edits, doc_translations, doc_tool_calls CASCADE;
ALTER TABLE company_docs DROP COLUMN IF EXISTS run_id, DROP COLUMN IF EXISTS superseded_by, DROP COLUMN IF EXISTS superseded_from_version, DROP COLUMN IF EXISTS confirmed_by, DROP COLUMN IF EXISTS confirmed_at;
DROP TABLE IF EXISTS doc_runs CASCADE;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM doc_agent;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM doc_agent;
-- 역할은 클러스터 전체 객체라 지우지 않는다(다른 DB 에도 권한이 남아 있을 수 있다). 이 DB 의 권한만 걷는다.

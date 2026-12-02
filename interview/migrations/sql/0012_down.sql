DROP TRIGGER IF EXISTS interview_llm_call_ro ON interview_llm_call;
DROP TRIGGER IF EXISTS screening_llm_call_ro ON screening_llm_call;
DROP TRIGGER IF EXISTS final_report_llm_call_ro ON final_report_llm_call;
DROP TRIGGER IF EXISTS deletion_log_ro ON deletion_log;
DROP TRIGGER IF EXISTS corpus_versions_ro ON corpus_versions;
DROP TRIGGER IF EXISTS corpus_write_log_ro ON corpus_write_log;
DROP TRIGGER IF EXISTS doc_chunks_text_guard ON doc_chunks;
DROP FUNCTION IF EXISTS llm_call_append_only(), deletion_log_append_only(), corpus_versions_append_only(), corpus_write_log_guard(), chunk_text_guard();
CREATE OR REPLACE FUNCTION posting_version_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.status='open' AND NEW.corpus_version IS DISTINCT FROM OLD.corpus_version THEN
    RAISE EXCEPTION 'POSTING_VERSION_IMMUTABLE'; END IF;
  RETURN NEW; END $$;

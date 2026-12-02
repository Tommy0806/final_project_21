DROP INDEX IF EXISTS coding_problem_generated;
DROP TABLE IF EXISTS coding_llm_call CASCADE;
DROP FUNCTION IF EXISTS coding_llm_call_append();
CREATE OR REPLACE FUNCTION coding_problem_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='UPDATE' AND TG_TABLE_NAME='coding_problem' AND NEW.status IS DISTINCT FROM OLD.status AND
     NEW.statement=OLD.statement AND NEW.title=OLD.title THEN RETURN NEW; END IF;
  RAISE EXCEPTION 'CODING_PROBLEM_IMMUTABLE'; END $$;

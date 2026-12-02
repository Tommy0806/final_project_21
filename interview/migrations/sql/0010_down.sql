ALTER TABLE coding_result DROP COLUMN IF EXISTS q1_partial, DROP COLUMN IF EXISTS q2_partial, DROP COLUMN IF EXISTS q3_base_grade, DROP COLUMN IF EXISTS upgrade_reason, DROP COLUMN IF EXISTS q3_partial,
  DROP COLUMN IF EXISTS score_table_version, DROP COLUMN IF EXISTS related_doc_ids, DROP COLUMN IF EXISTS s1_llm_calls, DROP COLUMN IF EXISTS hyde_variant, DROP COLUMN IF EXISTS critic_ran,
  DROP COLUMN IF EXISTS no_doc_evidence, DROP COLUMN IF EXISTS s1_trace;
DROP TABLE IF EXISTS coding_review, coding_grading_jobs, coding_submission, coding_attempt CASCADE;
ALTER TABLE coding_session DROP COLUMN IF EXISTS graph_thread_id, DROP COLUMN IF EXISTS graph_version, DROP COLUMN IF EXISTS ended_at, DROP COLUMN IF EXISTS error_at, DROP COLUMN IF EXISTS error_note,
  DROP COLUMN IF EXISTS deadline_at, DROP COLUMN IF EXISTS minutes;
DROP TABLE IF EXISTS coding_case, coding_wrong_code, coding_problem, grade_allowed_type, algo_type CASCADE;
DROP FUNCTION IF EXISTS coding_problem_immutable();

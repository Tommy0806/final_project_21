DROP VIEW IF EXISTS v_screen_due, v_screen_start_due;
DROP TABLE IF EXISTS screening_decisions, screening_filters, screening_similarity_opinions, resume_similarity, resume_evidence, screening_labels,
  screening_evaluations, resume_text_units, retrieval_pairs CASCADE;
DROP FUNCTION IF EXISTS screening_decision_guard(), screening_immutable(), evidence_scope_guard();
ALTER TABLE job_postings DROP COLUMN IF EXISTS required_langs;

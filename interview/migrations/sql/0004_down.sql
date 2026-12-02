DROP VIEW IF EXISTS v_final_confidential_external, v_final_due, v_final_report_display, v_final_ranking, v_posting_eval_status;
DROP TRIGGER IF EXISTS applications_report_ready ON applications;
DROP TABLE IF EXISTS final_decisions, llm_ranking, llm_ranking_run, rank_comparison, rank_request, final_report_llm_call, final_report_ref, final_report CASCADE;
DROP FUNCTION IF EXISTS decision_guard(), report_ready_guard(), report_ref_scope(), report_gate_guard(), report_immutable(), gate_pass(bigint, bigint);
ALTER TABLE coding_result DROP COLUMN IF EXISTS q3_grade;
DROP TABLE IF EXISTS gate_coding_by_grade, hiring_policy CASCADE;

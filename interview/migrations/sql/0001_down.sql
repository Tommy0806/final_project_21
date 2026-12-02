DROP VIEW IF EXISTS v_interview_confidential_external;
DROP TABLE IF EXISTS proctor_events, interview_llm_call, interview_result, interview_card_hits, interview_context_eval,
  interview_eval, interview_evidence, interview_turn, interview_session, admin_notifications, exam_heartbeat, device_check,
  coding_result, coding_session, handoff, applicant_consents, resumes, status_transitions, applications, candidate_pii,
  candidates, job_postings, admin_accounts, chunk_versions, doc_chunks, company_docs, corpus_versions, products CASCADE;
DROP FUNCTION IF EXISTS guard_status_transition(), posting_version_immutable(), chunk_versions_immutable();

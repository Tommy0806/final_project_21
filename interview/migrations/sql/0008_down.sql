DROP TABLE IF EXISTS validation_log, resume_revisions, application_drafts CASCADE;
DROP FUNCTION IF EXISTS revisions_append_only();
ALTER TABLE applicant_notice DROP CONSTRAINT IF EXISTS applicant_notice_account;
DROP INDEX IF EXISTS applications_one_active;
ALTER TABLE applications DROP COLUMN IF EXISTS account_id;
DROP TABLE IF EXISTS applicant_accounts CASCADE;

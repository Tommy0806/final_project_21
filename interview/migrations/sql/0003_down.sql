DROP VIEW IF EXISTS v_retention_due, v_notice_due;
DROP TABLE IF EXISTS deletion_log, applicant_notice;
ALTER TABLE applications DROP COLUMN IF EXISTS purged_at, DROP COLUMN IF EXISTS end_status;

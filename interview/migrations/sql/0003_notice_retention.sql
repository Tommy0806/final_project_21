-- 0003 안내와 보관(DB-TRD 묶음 11). 계정주 승인: 2026-11-16 "나머지도 다 구현해줘".
-- 지원자 계정 표(applicant_accounts)는 아직 없어 intended_account_id 는 FK 없는 칸으로 둔다(계정 단계에서 FK 를 더한다) - 단계 보고에 적는다.

ALTER TABLE applications ADD COLUMN purged_at timestamptz, ADD COLUMN end_status text;

CREATE TABLE applicant_notice(notice_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications,
  kind text NOT NULL CHECK(kind IN('exam_invite','screen_fail','final_pass','final_fail')), stage text NOT NULL,
  sent_by text NOT NULL, sent_at timestamptz, channel text NOT NULL CHECK(channel IN('site','email')), scheduled_at timestamptz NOT NULL,
  read_at timestamptz, status text NOT NULL CHECK(status IN('pending','sent','failed','skipped')), attempts smallint NOT NULL DEFAULT 0,
  fail_reason text, intended_account_id bigint, redirected boolean NOT NULL DEFAULT false, sent_to text,
  body text NOT NULL DEFAULT '', created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT notice_once UNIQUE(application_id, kind, channel));     -- 같은 안내 두 번 금지(작업은 여러 번 돌아도 결과가 같다)

-- 안내 대상: 시각이 지났고 아직 안내 행이 없는 건
CREATE VIEW v_notice_due AS
 SELECT a.application_id, k.kind, c.channel,
        CASE k.kind WHEN 'exam_invite' THEN p.exam_from WHEN 'screen_fail' THEN p.screen_due_at ELSE p.announce_at + interval '1 day' END AS scheduled_at
 FROM applications a JOIN job_postings p USING(posting_code)
 JOIN (VALUES ('coding_waiting','exam_invite'),('screen_rejected','screen_fail'),('final_pass','final_pass'),('final_fail','final_fail')) k(status,kind) ON k.status=a.status
 CROSS JOIN (VALUES ('site'),('email')) c(channel)
 WHERE a.purged_at IS NULL
   AND now() >= CASE k.kind WHEN 'exam_invite' THEN p.exam_from WHEN 'screen_fail' THEN p.screen_due_at ELSE p.announce_at + interval '1 day' END
   AND NOT EXISTS(SELECT 1 FROM applicant_notice n WHERE n.application_id=a.application_id AND n.kind=k.kind AND n.channel=c.channel);

CREATE TABLE deletion_log(log_id bigserial PRIMARY KEY, application_id bigint NOT NULL, posting_code text NOT NULL, end_status text NOT NULL,
  retain_until timestamptz NOT NULL, deleted_kinds text[] NOT NULL, file_count integer NOT NULL, row_count integer NOT NULL,
  actor text NOT NULL CHECK(actor='system:retention'), deleted_at timestamptz NOT NULL DEFAULT now());

-- 보관 기한이 지난 건(이미 지운 건 제외). 원본 파일·미제출 초안·개정 사본은 삭제 작업이 함께 지운다.
CREATE VIEW v_retention_due AS
 SELECT application_id, posting_code, status, retain_until FROM applications WHERE retain_until IS NOT NULL AND retain_until <= now() AND purged_at IS NULL;

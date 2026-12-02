-- 0008 지원자 계정·지원서 초안·개정 사본(통합 TRD 3·5·11절, DB-TRD 묶음 5~6). 계정주 승인: 2026-11-16 "나머지도 다 구현해줘".
-- DB-TRD 와 달리 한 것: ① 표준 기술 목록 표(skills)가 아직 없어 SKILL_UNREGISTERED 판정은 두지 않았다 ② 초안 표를 application_drafts 하나로 묶었다(양식 JSON + 추출 JSON)
--   ③ 개정 사본은 resume_revisions(전체 양식 JSON)로 쌓는다(R10). resumes 는 최신본만 가진다.
-- 비밀번호는 argon2 해시만 저장한다(DB-63). Google 은 sub 만 저장하고 토큰은 저장하지 않는다(N79).

CREATE TABLE applicant_accounts(account_id bigserial PRIMARY KEY, email text NOT NULL, password_hash text, name text NOT NULL, phone text,
  google_sub text UNIQUE, is_test boolean NOT NULL DEFAULT false, terms_agreed_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(), left_at timestamptz,
  CONSTRAINT "ACCOUNT_AUTH" CHECK(left_at IS NOT NULL OR password_hash IS NOT NULL OR google_sub IS NOT NULL));
CREATE UNIQUE INDEX applicant_accounts_email ON applicant_accounts(lower(email)) WHERE left_at IS NULL;

ALTER TABLE applications ADD COLUMN account_id bigint REFERENCES applicant_accounts;
-- 진행 중인 지원은 하나(APP-07). 끝난 상태(불합격·철회·불참·최종)는 세지 않는다.
CREATE UNIQUE INDEX applications_one_active ON applications(account_id) WHERE account_id IS NOT NULL AND status NOT IN('screen_rejected','withdrawn','no_show','final_pass','final_fail');
ALTER TABLE applicant_notice ADD CONSTRAINT applicant_notice_account FOREIGN KEY(intended_account_id) REFERENCES applicant_accounts(account_id);

CREATE TABLE application_drafts(draft_id bigserial PRIMARY KEY, account_id bigint NOT NULL REFERENCES applicant_accounts, posting_code text NOT NULL REFERENCES job_postings,
  form jsonb NOT NULL DEFAULT '{}', extracted jsonb, auto_fields text[] NOT NULL DEFAULT '{}', extract_status text NOT NULL DEFAULT 'none' CHECK(extract_status IN('none','running','done','failed')),
  extract_error text, extract_notes text[] NOT NULL DEFAULT '{}', file_name text, file_sha256 text, photo_path text, consent_external boolean, source text NOT NULL DEFAULT 'form' CHECK(source IN('form','pdf','fixture')),
  is_test boolean NOT NULL DEFAULT false, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE(account_id, posting_code));

CREATE TABLE resume_revisions(application_id bigint NOT NULL REFERENCES applications, revision integer NOT NULL, form jsonb NOT NULL, saved_by bigint REFERENCES applicant_accounts,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(application_id, revision));
CREATE FUNCTION revisions_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' AND coalesce(current_setting('app.purging', true),'')='on' THEN RETURN OLD; END IF;
  RAISE EXCEPTION 'REVISION_IMMUTABLE'; END $$;
CREATE TRIGGER resume_revisions_append BEFORE UPDATE OR DELETE ON resume_revisions FOR EACH ROW EXECUTE FUNCTION revisions_append_only();

CREATE TABLE validation_log(log_id bigserial PRIMARY KEY, application_id bigint, draft_id bigint, field text NOT NULL, code text NOT NULL, level text NOT NULL CHECK(level IN('reject','warn')),
  at timestamptz NOT NULL DEFAULT now());

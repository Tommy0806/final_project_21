-- 0013 시험 모드 '다음 날짜로 넘기기' 기록(DB-57·OP-09a, DB-TRD 묶음 5 test_clock_advances)과 점검 뷰 v_card_unknown_jdc(RC-37·DB-80). 계정주 승인(R9): 2026-11-22.
-- DB-TRD 와 달리 한 것: ① job_result 는 날짜를 옮긴 트랜잭션 뒤에 도는 날짜 작업의 결과라서, 비어 있을 때 한 번만 채울 수 있다(그 밖의 UPDATE·DELETE 는 거부)
--   ② DB 는 settings.yaml 의 test_mode 를 읽지 못한다. 날짜 넘기기 작업은 test_mode 가 켜져 있을 때만 같은 트랜잭션에서 app.test_advance=on 을 켜고, DB 는 그 설정이 없으면 기록을 거부한다(TEST_MODE_OFF)

CREATE TABLE test_clock_advances(advance_id bigserial PRIMARY KEY, posting_code text NOT NULL REFERENCES job_postings(posting_code),
  step text NOT NULL CHECK(step IN('edit_until','screen_start_at','screen_due_at','close_at','announce_at','final_notice','retention')),
  shifted_by interval NOT NULL, dates_before jsonb NOT NULL, dates_after jsonb NOT NULL, job_result jsonb,
  actor text NOT NULL DEFAULT 'test:advance' CHECK(actor='test:advance'), admin_account_id bigint NOT NULL REFERENCES admin_accounts(account_id),
  created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX test_clock_advances_posting ON test_clock_advances(posting_code, created_at);

CREATE FUNCTION test_clock_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='INSERT' THEN
    IF coalesce(current_setting('app.test_advance', true),'')<>'on' THEN RAISE EXCEPTION 'TEST_MODE_OFF'; END IF;
    RETURN NEW;
  END IF;
  IF TG_OP='UPDATE' AND OLD.job_result IS NULL AND NEW.job_result IS NOT NULL
     AND (NEW.advance_id, NEW.posting_code, NEW.step, NEW.shifted_by, NEW.dates_before, NEW.dates_after, NEW.actor, NEW.admin_account_id, NEW.created_at)
         IS NOT DISTINCT FROM (OLD.advance_id, OLD.posting_code, OLD.step, OLD.shifted_by, OLD.dates_before, OLD.dates_after, OLD.actor, OLD.admin_account_id, OLD.created_at) THEN
    RETURN NEW; END IF;
  RAISE EXCEPTION 'TEST_CLOCK_APPEND_ONLY'; END $$;
CREATE TRIGGER test_clock_advances_guard BEFORE INSERT OR UPDATE OR DELETE ON test_clock_advances FOR EACH ROW EXECUTE FUNCTION test_clock_guard();

-- 점검 뷰(RC-37): 기술 카드(CRT-CARD-*)의 related 가 JD 체크리스트(CRT-JDC-*)의 항목 ID(섹션 ID)가 아니면 나타난다. 항상 0건이어야 한다.
CREATE VIEW v_card_unknown_jdc AS
 SELECT c.chunk_id, c.doc_id, j.jdc
 FROM doc_chunks c JOIN company_docs d USING(doc_id) CROSS JOIN LATERAL unnest(c.related) AS j(jdc)
 WHERE d.doc_id LIKE 'CRT-CARD-%' AND d.is_active
   AND NOT EXISTS(SELECT 1 FROM doc_chunks k JOIN company_docs kd ON kd.doc_id=k.doc_id
                  WHERE kd.doc_id LIKE 'CRT-JDC-%' AND kd.is_active AND k.sec=j.jdc);

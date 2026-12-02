-- 0011 S1 3번 준비의 LLM 호출 기록(7-2단계). DB-TRD 에 코딩 쪽 호출 표가 없어 interview_llm_call·final_report_llm_call 과 같은 모양으로 더한다(R9: 계정주 승인 11-16 "나머지도 다 구현").
-- 외부 호출에 기밀(tier 1·2)이 없는지 훑는 leak_check 가 이 표도 본다.
CREATE TABLE coding_llm_call(call_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications, node text NOT NULL, attempt smallint NOT NULL DEFAULT 1,
  provider text NOT NULL, model text NOT NULL, min_tier smallint NOT NULL, input_hash text NOT NULL, input_tokens integer, output_tokens integer, latency_ms integer, fail_reason text,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX coding_llm_call_app ON coding_llm_call(application_id, created_at);
CREATE FUNCTION coding_llm_call_append() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' AND current_setting('app.purging', true)='on' THEN RETURN OLD; END IF;
  RAISE EXCEPTION 'CODING_LLM_CALL_APPEND_ONLY'; END $$;
CREATE TRIGGER coding_llm_call_ro BEFORE UPDATE OR DELETE ON coding_llm_call FOR EACH ROW EXECUTE FUNCTION coding_llm_call_append();
-- 3번 즉석 출제 문제 표시: 지원 건 하나만을 위해 만든 문제는 대체 문제 풀에 섞이지 않는다.
CREATE INDEX coding_problem_generated ON coding_problem((meta->>'generated_for')) WHERE meta ? 'generated_for';
-- 보관 기한 배치(app.purging)는 지원 건 하나를 위해 만든 문제와 그 케이스를 지울 수 있다. 평소에는 여전히 고칠 수 없다.
CREATE OR REPLACE FUNCTION coding_problem_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' AND current_setting('app.purging', true)='on' THEN RETURN OLD; END IF;
  IF TG_OP='UPDATE' AND TG_TABLE_NAME='coding_problem' AND NEW.status IS DISTINCT FROM OLD.status AND
     NEW.statement=OLD.statement AND NEW.title=OLD.title THEN RETURN NEW; END IF;
  RAISE EXCEPTION 'CODING_PROBLEM_IMMUTABLE'; END $$;

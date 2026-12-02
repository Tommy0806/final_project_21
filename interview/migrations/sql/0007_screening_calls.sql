-- 0007 1차(S0)·handoff 외부 호출 기록. 점검 뷰 '1차 외부 호출'(DB-TRD 5.2절)이 읽는다. 계정주 승인: 2026-11-16.
CREATE TABLE screening_llm_call(call_id bigserial PRIMARY KEY, application_id bigint NOT NULL REFERENCES applications, node text NOT NULL, attempt smallint NOT NULL DEFAULT 1,
  provider text NOT NULL, model text NOT NULL, min_tier smallint NOT NULL, input_hash text, input_tokens integer, output_tokens integer, latency_ms integer,
  fail_reason text, created_at timestamptz NOT NULL DEFAULT now());
CREATE VIEW v_screening_confidential_external AS SELECT * FROM screening_llm_call WHERE min_tier IN(1,2) AND provider<>'ollama';

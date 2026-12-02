-- 0010 S1 코딩 테스트(DB-TRD 묶음 7, 통합 TRD 8절, 코딩 TRD 9장). 계정주 승인: 2026-11-16 "나머지도 다 구현해줘".
-- 채점은 서버가 한다(N68): 비공개 케이스의 입력·기대 출력, 정답 코드는 이 표들에만 있고 지원자에게 가는 응답에는 없다(CT-34).
-- DB-TRD 와 달리 한 것: ① coding_problem.meta(씨앗의 제목·입출력 설명·예제·함수 매개변수·검증 통계)와 title ② 오답 코드 원문은 씨앗에 없어(통계만 있다) coding_wrong_code 는 비어 있다
--   ③ algo_type·grade_allowed_type 은 씨앗 문제에서 읽은 (등급, 유형) 짝만 넣었다 - 등급별 허용표의 값이 저장소에 없어 계정주가 정해야 한다(source='seed-derived').

CREATE TABLE algo_type(key text PRIMARY KEY, name text NOT NULL, aliases text[] NOT NULL DEFAULT '{}');
CREATE TABLE grade_allowed_type(version integer NOT NULL, grade text NOT NULL, algo_key text NOT NULL REFERENCES algo_type(key), source text NOT NULL DEFAULT 'seed-derived',
  PRIMARY KEY(version, grade, algo_key));

CREATE TABLE coding_problem(problem_id text NOT NULL, version integer NOT NULL DEFAULT 1, slot smallint NOT NULL CHECK(slot IN(1,2,3)), grade text CHECK(grade IN('L1','L2','L3','L4','L5')),
  type text NOT NULL REFERENCES algo_type(key), mode text NOT NULL CHECK(mode IN('stdin','func')), origin text NOT NULL, status text NOT NULL DEFAULT 'approved' CHECK(status IN('draft','approved','retired')),
  title text NOT NULL, statement text NOT NULL, answer_java text, answer_python text, brute_force text, generator text, checker text, seed bigint, java_call text, java_sig text,
  time_limit_ms jsonb NOT NULL, prompt_version text, source_doc_ids text[] NOT NULL DEFAULT '{}', rewrite_count smallint NOT NULL DEFAULT 0, validated_at timestamptz,
  approved_by text, approved_at timestamptz, meta jsonb NOT NULL DEFAULT '{}', created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(problem_id, version));
CREATE TABLE coding_wrong_code(problem_id text NOT NULL, version integer NOT NULL, wrong_id text NOT NULL, kind text CHECK(kind IN('minor','major')), language text NOT NULL, code text NOT NULL,
  PRIMARY KEY(problem_id, version, wrong_id), FOREIGN KEY(problem_id, version) REFERENCES coding_problem);
CREATE TABLE coding_case(problem_id text NOT NULL, version integer NOT NULL, case_no integer NOT NULL, size_group smallint NOT NULL, input text NOT NULL, expected text NOT NULL,
  is_sample boolean NOT NULL DEFAULT false, in_grading_set boolean NOT NULL DEFAULT true, kills text[] NOT NULL DEFAULT '{}', PRIMARY KEY(problem_id, version, case_no),
  FOREIGN KEY(problem_id, version) REFERENCES coding_problem);
-- 문제 자료는 고칠 수 없다(NFR-CT-05: 같은 문제 ID 는 언제 다시 열어도 같은 지문·케이스·기대 출력). 새 판은 새 행으로 더한다(R10).
CREATE FUNCTION coding_problem_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='UPDATE' AND TG_TABLE_NAME='coding_problem' AND NEW.status IS DISTINCT FROM OLD.status AND
     NEW.statement=OLD.statement AND NEW.title=OLD.title THEN RETURN NEW; END IF;       -- 상태(승인·폐기)만 바꿀 수 있다
  RAISE EXCEPTION 'CODING_PROBLEM_IMMUTABLE'; END $$;
CREATE TRIGGER coding_problem_ro BEFORE UPDATE OR DELETE ON coding_problem FOR EACH ROW EXECUTE FUNCTION coding_problem_immutable();
CREATE TRIGGER coding_case_ro BEFORE UPDATE OR DELETE ON coding_case FOR EACH ROW EXECUTE FUNCTION coding_problem_immutable();

ALTER TABLE coding_session ADD COLUMN graph_thread_id text, ADD COLUMN graph_version text, ADD COLUMN ended_at timestamptz, ADD COLUMN error_at timestamptz, ADD COLUMN error_note text,
  ADD COLUMN deadline_at timestamptz, ADD COLUMN minutes smallint;
CREATE TABLE coding_attempt(attempt_id bigserial PRIMARY KEY, session_id bigint NOT NULL REFERENCES coding_session, slot smallint NOT NULL CHECK(slot IN(1,2,3)), problem_id text NOT NULL,
  version integer NOT NULL, language text, assigned_reason text, started_at timestamptz NOT NULL DEFAULT now(), ended_at timestamptz, last_code text, last_saved_at timestamptz,
  FOREIGN KEY(problem_id, version) REFERENCES coding_problem, UNIQUE(session_id, slot));
CREATE TABLE coding_submission(submission_id bigserial PRIMARY KEY, attempt_id bigint NOT NULL REFERENCES coding_attempt, submitted_at timestamptz NOT NULL DEFAULT now(), language text NOT NULL,
  code text NOT NULL, note text, note_suspect boolean NOT NULL DEFAULT false, case_verdicts jsonb NOT NULL DEFAULT '[]', group_scores jsonb NOT NULL DEFAULT '[]', partial_score numeric(5,2),
  auto boolean NOT NULL DEFAULT false);
CREATE TABLE coding_grading_jobs(job_id bigserial PRIMARY KEY, submission_id bigint NOT NULL UNIQUE REFERENCES coding_submission, status text NOT NULL CHECK(status IN('queued','running','done','failed','timeout')),
  queued_at timestamptz NOT NULL DEFAULT now(), started_at timestamptz, finished_at timestamptz, cases_total smallint, cases_run smallint, cases_skipped smallint, elapsed_ms integer,
  attempts smallint NOT NULL DEFAULT 0, error text);
CREATE TABLE coding_review(review_id bigserial PRIMARY KEY, attempt_id bigint NOT NULL REFERENCES coding_attempt, rubric_opinions jsonb NOT NULL DEFAULT '[]', summary jsonb, quality_eval jsonb,
  explain_opinion text, q3_status text, llm_model text, prompt_version text, created_at timestamptz NOT NULL DEFAULT now());

ALTER TABLE coding_result ADD COLUMN q1_partial numeric(5,2), ADD COLUMN q2_partial numeric(5,2), ADD COLUMN q3_base_grade text, ADD COLUMN upgrade_reason jsonb, ADD COLUMN q3_partial numeric(5,2),
  ADD COLUMN score_table_version text, ADD COLUMN related_doc_ids text[] NOT NULL DEFAULT '{}', ADD COLUMN s1_llm_calls smallint, ADD COLUMN hyde_variant text, ADD COLUMN critic_ran boolean,
  ADD COLUMN no_doc_evidence boolean NOT NULL DEFAULT false, ADD COLUMN s1_trace jsonb;

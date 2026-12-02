-- 0014 표준 기술 사전(APP-36)·공고의 기술(DOC-83·85)·게시 뒤 잠금 넓히기. 계정주 승인(R9): 2026-11-22 (docs/claude/patches/2026-11-22-skills.md 9절, decisions.md "게시 뒤 잠금").
-- 표 6개(skills·skill_aliases·skill_field_map·posting_skills·resume_skills·resume_skill_items)는 DB-TRD 이름 그대로다. 씨앗은 tools/load_seed.py 가 넣는다(이 파일은 행을 넣지 않는다).
-- DB-TRD 와 달리 한 것: ① skills.name UNIQUE, skills.category CHECK(지시서 2a절의 16개), skill_aliases.alias 는 정규형만(CHECK)
--   ② resume_skill_items.skill_id 는 NULL 허용(미등록 기술). 이력서·공고를 지우면 기술 행도 함께 지워진다(ON DELETE CASCADE)
--   ③ 거부 코드 SKILL_NOT_IN_DICTIONARY(지시서) 외에 POSTING_REQUIRED_SKILL_DERIVED 를 더했다: required 행은 required_langs 에서만 생긴다(DOC-85)
--   ④ 게시 뒤 잠금(POSTING_VERSION_IMMUTABLE)에 직군(job_family)·제품(topic)·모집 인원(headcount)·필수 언어(required_langs)·우대 기술(posting_skills)을 더했다

CREATE TABLE skills(skill_id integer PRIMARY KEY, name text NOT NULL UNIQUE,
  category text NOT NULL CHECK(category IN('언어','백엔드','데이터베이스','메시징','인프라','형상 관리','테스트','관측','프론트엔드','AI','데이터','임베디드','의료 표준','협업·사무','개발 도구','형식')),
  subcategory text, is_coding_lang boolean NOT NULL DEFAULT false);
CREATE TABLE skill_aliases(alias text PRIMARY KEY CHECK(alias <> '' AND alias = lower(alias) AND alias !~ '[[:space:]._-]'),
  skill_id integer NOT NULL REFERENCES skills(skill_id));
CREATE TABLE skill_field_map(field_raw text PRIMARY KEY,
  field_std text NOT NULL CHECK(field_std IN('backend','frontend','embedded','data','ai','database','test','devenv','language','collab','other')));

CREATE TABLE posting_skills(posting_code text NOT NULL REFERENCES job_postings(posting_code) ON DELETE CASCADE,
  skill_id integer NOT NULL REFERENCES skills(skill_id), kind text NOT NULL CHECK(kind IN('required','preferred')),
  PRIMARY KEY(posting_code, skill_id));

CREATE TABLE resume_skills(resume_skill_id bigserial PRIMARY KEY, resume_id bigint NOT NULL REFERENCES resumes(resume_id) ON DELETE CASCADE,
  ord smallint NOT NULL, field_raw text NOT NULL, skill_text_raw text NOT NULL, description text, is_empty boolean NOT NULL, UNIQUE(resume_id, ord));
CREATE TABLE resume_skill_items(resume_skill_id bigint NOT NULL REFERENCES resume_skills(resume_skill_id) ON DELETE CASCADE,
  token_raw text NOT NULL, skill_id integer REFERENCES skills(skill_id), PRIMARY KEY(resume_skill_id, token_raw));
CREATE INDEX resume_skill_items_unreg ON resume_skill_items(token_raw) WHERE skill_id IS NULL;

-- 미등록 기술(APP-36c, UI-229): 사전에 없는 토큰과 나온 건수. 평가 입력은 이 뷰를 읽지 않는다
CREATE VIEW v_unregistered_skills AS
 SELECT i.token_raw, count(*)::int AS n, count(DISTINCT s.resume_id)::int AS resumes
 FROM resume_skill_items i JOIN resume_skills s USING(resume_skill_id)
 WHERE i.skill_id IS NULL GROUP BY i.token_raw;

-- ---------------------------------------------------------------- 공고의 필수 언어(DOC-83): is_coding_lang 이 참인 표준 이름만. 대소문자는 표준 이름으로 맞춘다
CREATE FUNCTION posting_required_langs_canon() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE canon text[] := '{}'; x text; nm text;
BEGIN
  FOREACH x IN ARRAY coalesce(NEW.required_langs, '{}') LOOP
    SELECT name INTO nm FROM skills WHERE lower(name) = lower(btrim(x)) AND is_coding_lang;
    IF nm IS NULL THEN RAISE EXCEPTION 'SKILL_NOT_IN_DICTIONARY' USING DETAIL = format('필수 언어 %s 는 코딩 테스트 언어가 아닙니다', x); END IF;
    IF NOT nm = ANY(canon) THEN canon := canon || nm; END IF;
  END LOOP;
  NEW.required_langs := canon;
  RETURN NEW; END $$;
-- 이름순으로 posting_ver_guard 보다 먼저 돈다(맞춘 값으로 잠금을 비교한다)
CREATE TRIGGER posting_langs_canon BEFORE INSERT OR UPDATE OF required_langs ON job_postings FOR EACH ROW EXECUTE FUNCTION posting_required_langs_canon();

-- required 행은 required_langs 에서 만든다(DOC-85). 두 값이 어긋나지 않는다
CREATE FUNCTION posting_required_sync() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  DELETE FROM posting_skills ps USING skills s
   WHERE ps.posting_code = NEW.posting_code AND ps.kind = 'required' AND s.skill_id = ps.skill_id AND NOT s.name = ANY(NEW.required_langs);
  INSERT INTO posting_skills(posting_code, skill_id, kind)
   SELECT NEW.posting_code, s.skill_id, 'required' FROM skills s WHERE s.is_coding_lang AND s.name = ANY(NEW.required_langs)
   ON CONFLICT (posting_code, skill_id) DO UPDATE SET kind = 'required';
  RETURN NULL; END $$;
CREATE TRIGGER posting_required_sync AFTER INSERT OR UPDATE OF required_langs ON job_postings FOR EACH ROW EXECUTE FUNCTION posting_required_sync();

-- 공고 기술 행: 사전에 있는 기술만(SKILL_NOT_IN_DICTIONARY). required 는 required_langs 에서만. 게시한 공고는 바꿀 수 없다(직접 쓰는 문장만 막는다: 공고 행의 트리거가 하는 동기화는 depth>1)
CREATE FUNCTION posting_skills_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE p_status text; p_langs text[]; s_name text; s_lang boolean;
BEGIN
  IF TG_OP = 'DELETE' THEN
    SELECT status, required_langs INTO p_status, p_langs FROM job_postings WHERE posting_code = OLD.posting_code;
    IF NOT FOUND THEN RETURN OLD; END IF;                                            -- 공고를 지우는 중(ON DELETE CASCADE)
    IF p_status = 'open' AND pg_trigger_depth() = 1 THEN RAISE EXCEPTION 'POSTING_VERSION_IMMUTABLE'; END IF;
    IF OLD.kind = 'required' AND EXISTS(SELECT 1 FROM skills WHERE skill_id = OLD.skill_id AND name = ANY(p_langs)) THEN
      RAISE EXCEPTION 'POSTING_REQUIRED_SKILL_DERIVED'; END IF;
    RETURN OLD;
  END IF;
  SELECT name, is_coding_lang INTO s_name, s_lang FROM skills WHERE skill_id = NEW.skill_id;
  IF s_name IS NULL THEN RAISE EXCEPTION 'SKILL_NOT_IN_DICTIONARY'; END IF;
  SELECT status, required_langs INTO p_status, p_langs FROM job_postings WHERE posting_code = NEW.posting_code;
  IF p_status = 'open' AND pg_trigger_depth() = 1 THEN RAISE EXCEPTION 'POSTING_VERSION_IMMUTABLE'; END IF;
  IF NEW.kind = 'required' THEN
    IF NOT s_lang THEN RAISE EXCEPTION 'SKILL_NOT_IN_DICTIONARY' USING DETAIL = format('%s 는 코딩 테스트 언어가 아닙니다', s_name); END IF;
    IF NOT s_name = ANY(coalesce(p_langs, '{}')) THEN RAISE EXCEPTION 'POSTING_REQUIRED_SKILL_DERIVED'; END IF;
  ELSIF TG_OP = 'UPDATE' AND OLD.kind = 'required' AND s_name = ANY(coalesce(p_langs, '{}')) THEN
    RAISE EXCEPTION 'POSTING_REQUIRED_SKILL_DERIVED';
  END IF;
  RETURN NEW; END $$;
CREATE TRIGGER posting_skills_guard BEFORE INSERT OR UPDATE OR DELETE ON posting_skills FOR EACH ROW EXECUTE FUNCTION posting_skills_guard();

-- ---------------------------------------------------------------- 게시 뒤 잠금(DB-52·R11, 0012 를 넓힌다): 직군·제품·모집 인원·필수 언어도 바꿀 수 없다
CREATE OR REPLACE FUNCTION posting_version_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
       (OLD.status='draft' AND NEW.status IN ('pending_publish','open')) OR (OLD.status='pending_publish' AND NEW.status='open')) THEN
    RAISE EXCEPTION 'POSTING_STATUS_TRANSITION'; END IF;
  IF OLD.status='open' THEN
    IF NEW.corpus_version IS DISTINCT FROM OLD.corpus_version OR NEW.career_levels IS DISTINCT FROM OLD.career_levels THEN
      RAISE EXCEPTION 'POSTING_VERSION_IMMUTABLE'; END IF;
    IF (NEW.job_family, NEW.topic, NEW.headcount, NEW.required_langs) IS DISTINCT FROM (OLD.job_family, OLD.topic, OLD.headcount, OLD.required_langs) THEN
      RAISE EXCEPTION 'POSTING_VERSION_IMMUTABLE'; END IF;
    IF (NEW.apply_until, NEW.edit_until, NEW.screen_start_at, NEW.screen_due_at, NEW.exam_from, NEW.close_at, NEW.announce_at)
       IS DISTINCT FROM (OLD.apply_until, OLD.edit_until, OLD.screen_start_at, OLD.screen_due_at, OLD.exam_from, OLD.close_at, OLD.announce_at)
       AND coalesce(current_setting('app.test_advance', true),'')<>'on' THEN
      RAISE EXCEPTION 'POSTING_VERSION_IMMUTABLE'; END IF;
  END IF;
  RETURN NEW; END $$;

-- 문서 편입 에이전트(0009 의 doc_agent)는 사전을 읽고 공고의 우대 기술을 쓴다
GRANT SELECT ON skills, skill_aliases, skill_field_map TO doc_agent;
GRANT SELECT, INSERT, UPDATE, DELETE ON posting_skills TO doc_agent;

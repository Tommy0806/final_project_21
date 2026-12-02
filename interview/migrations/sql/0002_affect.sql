-- 0002 감정 참고 수치(통합 TRD 5.8, DB-TRD 묶음 9·10). 계정주 승인: 2026-11-16 "나머지도 다 구현해줘".
-- 감정은 평가 입력이 아니다(R6, D12): 채점·judge·순위·AI 추천 뷰는 이 표들을 읽지 않는다. 얼굴 감정만 받고 목소리는 받지 않는다.
-- 표정 기반 관찰값일 뿐이며 거짓·진실·의도 같은 해석 낱말은 글 칸이 CHECK 로 거부한다.

CREATE TABLE affect_axis(key text PRIMARY KEY, label text NOT NULL, ord smallint NOT NULL, active boolean NOT NULL DEFAULT true,
  kind text NOT NULL CHECK(kind IN('emotion','trait')));
INSERT INTO affect_axis(key,label,ord,kind) VALUES
 ('angry','화남',1,'emotion'),('disgust','불쾌',2,'emotion'),('fear','두려움',3,'emotion'),('happy','기쁨',4,'emotion'),
 ('sad','슬픔',5,'emotion'),('surprise','놀람',6,'emotion'),('neutral','중립',7,'emotion'),
 ('confidence','자신감',1,'trait'),('stability','안정감',2,'trait'),('tension','긴장',3,'trait'),('openness','개방성',4,'trait'),('passion','열정',5,'trait');

CREATE TABLE pad_map_version(version text PRIMARY KEY, source text NOT NULL, note text, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE pad_map(version text REFERENCES pad_map_version, emotion text REFERENCES affect_axis(key), p real NOT NULL, a real NOT NULL, d real NOT NULL,
  PRIMARY KEY(version, emotion));
CREATE TABLE trait_formula_version(version text PRIMARY KEY, description text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());

-- 제안값: TRD 가 PAD 좌표표 값과 지표 식을 '아직 정하지 않은 것'으로 남겼다. 계정주가 확정하기 전의 제안이다(판 번호로 구분, 쌓기만 한다).
INSERT INTO pad_map_version(version, source, note) VALUES
 ('pad-mehrabian-approx-1', 'Mehrabian(1996) PAD 감정 좌표의 근사. DeepFace 7감정에 가장 가까운 영어 감정어로 대응', '제안값 — 계정주 확정 전. 확정되면 새 판을 쌓는다');
INSERT INTO pad_map(version, emotion, p, a, d) VALUES
 ('pad-mehrabian-approx-1','angry',-0.51,0.59,0.25),('pad-mehrabian-approx-1','disgust',-0.60,0.35,0.11),('pad-mehrabian-approx-1','fear',-0.64,0.60,-0.43),
 ('pad-mehrabian-approx-1','happy',0.81,0.51,0.46),('pad-mehrabian-approx-1','sad',-0.63,-0.27,-0.33),('pad-mehrabian-approx-1','surprise',0.40,0.67,-0.13),
 ('pad-mehrabian-approx-1','neutral',0.0,0.0,0.0);
INSERT INTO trait_formula_version(version, description) VALUES
 ('trait-proposal-1', '제안식 — 각 지표 = 50 + 50 × (가중합), 가중합은 PAD(−1~1)의 선형식을 0~100 으로 자름. 자신감=0.6D+0.4P, 안정감=0.5P−0.5A+0.0D, 긴장=0.6A−0.4D−0.2P, 개방성=0.5P+0.3A+0.2D, 열정=0.6A+0.4P. 표정 기반 관찰값이며 계정주 확정 전');

CREATE TABLE interview_affect_run(session_id bigint PRIMARY KEY REFERENCES interview_session, consent boolean NOT NULL, enabled boolean NOT NULL,
  status text NOT NULL CHECK(status IN('pending','no_consent','disabled','running','done','failed')), face_model text, face_backend text, voice_model text,
  mapping_version text, agent_status text, agent_model text, agent_tool_calls smallint, agent_llm_calls smallint, fail_reason text,
  created_at timestamptz NOT NULL DEFAULT now(), pad_map_version text REFERENCES pad_map_version, trait_formula_version text REFERENCES trait_formula_version);

-- AFFECT_NOT_ALLOWED: 감정 동의와 기능 켬이 모두 참인 세션에만 값을 받는다(IV-70)
CREATE FUNCTION affect_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS(SELECT 1 FROM interview_affect_run r WHERE r.session_id=NEW.session_id AND r.consent AND r.enabled) THEN
    RAISE EXCEPTION 'AFFECT_NOT_ALLOWED'; END IF;
  RETURN NEW; END $$;

CREATE TABLE interview_affect(session_id bigint, item smallint, face_frames integer NOT NULL, face_found integer NOT NULL,
  voice_seconds real, voice_unknown real, distance real, top_axes text[] NOT NULL DEFAULT '{}', low_sample boolean NOT NULL,
  PRIMARY KEY(session_id,item), FOREIGN KEY(session_id,item) REFERENCES interview_turn);
CREATE TRIGGER affect_guard_t BEFORE INSERT OR UPDATE ON interview_affect FOR EACH ROW EXECUTE FUNCTION affect_guard();

CREATE FUNCTION affect_axis_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ax text; want text;
BEGIN
  IF TG_TABLE_NAME='interview_affect_value' THEN
    IF NEW.modality<>'face' THEN RAISE EXCEPTION 'AFFECT_VOICE_UNUSED'; END IF;     -- 목소리 감정은 받지 않는다(IV-71)
    ax := NEW.axis; want := 'emotion';
  ELSE
    ax := NEW.trait; want := 'trait';
  END IF;
  IF NOT EXISTS(SELECT 1 FROM affect_axis WHERE key=ax AND kind=want AND active) THEN RAISE EXCEPTION 'AFFECT_AXIS'; END IF;
  RETURN NEW; END $$;

CREATE TABLE interview_affect_value(session_id bigint, item smallint, modality text, axis text REFERENCES affect_axis(key), value real NOT NULL,
  PRIMARY KEY(session_id,item,modality,axis), FOREIGN KEY(session_id,item) REFERENCES interview_affect);
CREATE TRIGGER affect_value_guard BEFORE INSERT OR UPDATE ON interview_affect_value FOR EACH ROW EXECUTE FUNCTION affect_axis_guard();
CREATE TABLE interview_affect_pad(session_id bigint, item smallint, p real NOT NULL, a real NOT NULL, d real NOT NULL, PRIMARY KEY(session_id,item),
  FOREIGN KEY(session_id,item) REFERENCES interview_affect);
CREATE TABLE interview_affect_trait(session_id bigint, item smallint, trait text REFERENCES affect_axis(key), value real NOT NULL CHECK(value BETWEEN 0 AND 100),
  PRIMARY KEY(session_id,item,trait), FOREIGN KEY(session_id,item) REFERENCES interview_affect);
CREATE TRIGGER affect_trait_guard BEFORE INSERT OR UPDATE ON interview_affect_trait FOR EACH ROW EXECUTE FUNCTION affect_axis_guard();

-- 설명 글: 해석 낱말은 CHECK 로 거부한다(거짓·진실·숨김·의도 등). 숫자는 도구 값만 쓴다.
CREATE TABLE affect_note(note_id bigserial PRIMARY KEY, session_id bigint NOT NULL REFERENCES interview_affect_run, item smallint, body text NOT NULL,
  model text, prompt_version text, created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT "AFFECT_WORDS" CHECK(body !~ '(거짓|진실|속이|속임|숨기|숨김|의도|거짓말|정직|불안정한 사람|우울|질병|진단)'));
CREATE TRIGGER affect_note_guard BEFORE INSERT ON affect_note FOR EACH ROW EXECUTE FUNCTION affect_guard();

-- 감정 표를 읽는 뷰는 이 셋뿐이다(DB-TRD 점검 뷰 '감정 의존성'). 채점·judge·순위·AI 추천 뷰는 이 표를 읽지 않는다(R6).
CREATE VIEW v_interview_affect_trait AS
  SELECT t.session_id, t.item, t.trait, t.value, a.low_sample FROM interview_affect_trait t JOIN interview_affect a USING(session_id,item);
CREATE VIEW v_interview_affect_trait_z AS
  SELECT session_id, item, trait, value, avg(value) OVER w AS mean_v, stddev_samp(value) OVER w AS sd_v,
         CASE WHEN stddev_samp(value) OVER w > 0 THEN (value - avg(value) OVER w) / stddev_samp(value) OVER w ELSE 0 END AS z
  FROM interview_affect_trait WINDOW w AS (PARTITION BY session_id, trait);
CREATE VIEW v_interview_affect_detail AS
  SELECT a.session_id, a.item, a.face_frames, a.face_found, a.low_sample, p.p, p.a, p.d FROM interview_affect a LEFT JOIN interview_affect_pad p USING(session_id,item);

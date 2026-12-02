-- 0014 되돌리기: 기술 표 6개·뷰·트리거를 지우고 공고 잠금 함수를 0012 판으로 돌린다
DROP TRIGGER IF EXISTS posting_required_sync ON job_postings;
DROP TRIGGER IF EXISTS posting_langs_canon ON job_postings;
DROP VIEW IF EXISTS v_unregistered_skills;
DROP TABLE IF EXISTS resume_skill_items;
DROP TABLE IF EXISTS resume_skills;
DROP TABLE IF EXISTS posting_skills;
DROP TABLE IF EXISTS skill_field_map;
DROP TABLE IF EXISTS skill_aliases;
DROP TABLE IF EXISTS skills;
DROP FUNCTION IF EXISTS posting_skills_guard(), posting_required_sync(), posting_required_langs_canon();
CREATE OR REPLACE FUNCTION posting_version_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
       (OLD.status='draft' AND NEW.status IN ('pending_publish','open')) OR (OLD.status='pending_publish' AND NEW.status='open')) THEN
    RAISE EXCEPTION 'POSTING_STATUS_TRANSITION'; END IF;
  IF OLD.status='open' THEN
    IF NEW.corpus_version IS DISTINCT FROM OLD.corpus_version OR NEW.career_levels IS DISTINCT FROM OLD.career_levels THEN
      RAISE EXCEPTION 'POSTING_VERSION_IMMUTABLE'; END IF;
    IF (NEW.apply_until, NEW.edit_until, NEW.screen_start_at, NEW.screen_due_at, NEW.exam_from, NEW.close_at, NEW.announce_at)
       IS DISTINCT FROM (OLD.apply_until, OLD.edit_until, OLD.screen_start_at, OLD.screen_due_at, OLD.exam_from, OLD.close_at, OLD.announce_at)
       AND coalesce(current_setting('app.test_advance', true),'')<>'on' THEN
      RAISE EXCEPTION 'POSTING_VERSION_IMMUTABLE'; END IF;
  END IF;
  RETURN NEW; END $$;

-- 0012 쌓기만(R10)·게시 뒤 공고 잠금(DB-52)·청크 글 고정(CHUNK_TEXT_CHANGED)을 DB 가 한 번 더 막는다. 계정주 승인(R9): 2026-11-22.
-- DB-TRD 와 달리 한 것: ① 거부 코드 LLM_CALL_APPEND_ONLY · DELETION_LOG_APPEND_ONLY · CORPUS_VERSION_IMMUTABLE · CORPUS_WRITE_LOG_APPEND_ONLY · POSTING_STATUS_TRANSITION 은 DB-TRD 9절 목록에 없는 이름이다
--   ② CHUNK_TEXT_CHANGED 는 "확인된(검색에 나오는) 문서의 청크"에만 건다. 확인 전 문서는 담당자 확인 화면에서 아직 고쳐질 수 있는 단계라서다(앱에는 청크 글을 고치는 경로가 없다)
--   ③ 공고 잠금은 DB-52 범위(날짜·레벨 구성·코퍼스 판)다. DB-TRD 의 직무·제품·인원 잠금은 이 파일에 넣지 않았다

-- ---------------------------------------------------------------- LLM 호출 기록 3표: 고칠 수 없다. 보관 기한 삭제(app.purging=on, 같은 트랜잭션)만 지울 수 있다
CREATE FUNCTION llm_call_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' AND coalesce(current_setting('app.purging', true),'')='on' THEN RETURN OLD; END IF;
  RAISE EXCEPTION 'LLM_CALL_APPEND_ONLY'; END $$;
CREATE TRIGGER interview_llm_call_ro BEFORE UPDATE OR DELETE ON interview_llm_call FOR EACH ROW EXECUTE FUNCTION llm_call_append_only();
CREATE TRIGGER screening_llm_call_ro BEFORE UPDATE OR DELETE ON screening_llm_call FOR EACH ROW EXECUTE FUNCTION llm_call_append_only();
CREATE TRIGGER final_report_llm_call_ro BEFORE UPDATE OR DELETE ON final_report_llm_call FOR EACH ROW EXECUTE FUNCTION llm_call_append_only();

-- ---------------------------------------------------------------- 삭제 기록: 예외 없이 쌓기만 한다(DB-74)
CREATE FUNCTION deletion_log_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'DELETION_LOG_APPEND_ONLY'; END $$;
CREATE TRIGGER deletion_log_ro BEFORE UPDATE OR DELETE ON deletion_log FOR EACH ROW EXECUTE FUNCTION deletion_log_append_only();

-- ---------------------------------------------------------------- 코퍼스 판: 고칠 수 없다. 방금 만든 판을 같은 작업에서 되돌릴 때(app.corpus_rollback=on)만 지울 수 있다(DOC-90)
CREATE FUNCTION corpus_versions_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='DELETE' AND coalesce(current_setting('app.corpus_rollback', true),'')='on' THEN RETURN OLD; END IF;
  RAISE EXCEPTION 'CORPUS_VERSION_IMMUTABLE'; END $$;
CREATE TRIGGER corpus_versions_ro BEFORE UPDATE OR DELETE ON corpus_versions FOR EACH ROW EXECUTE FUNCTION corpus_versions_append_only();

-- ---------------------------------------------------------------- 코퍼스 쓰기 기록: 지울 수 없다. 되돌리기(app.corpus_rollback=on)에서만 applied → rolled_back 으로 바꾼다(사유 detail 은 함께 적는다)
CREATE FUNCTION corpus_write_log_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='UPDATE' AND coalesce(current_setting('app.corpus_rollback', true),'')='on'
     AND OLD.status='applied' AND NEW.status='rolled_back'
     AND NEW.log_id=OLD.log_id AND NEW.corpus_version=OLD.corpus_version AND NEW.run_id IS NOT DISTINCT FROM OLD.run_id
     AND NEW.file_name IS NOT DISTINCT FROM OLD.file_name AND NEW.source=OLD.source AND NEW.steps=OLD.steps AND NEW.at=OLD.at THEN
    RETURN NEW; END IF;
  RAISE EXCEPTION 'CORPUS_WRITE_LOG_APPEND_ONLY'; END $$;
CREATE TRIGGER corpus_write_log_ro BEFORE UPDATE OR DELETE ON corpus_write_log FOR EACH ROW EXECUTE FUNCTION corpus_write_log_guard();

-- ---------------------------------------------------------------- 청크 글(CHUNK_TEXT_CHANGED): 확인된 문서(초기 코퍼스 포함, v_search_chunks 와 같은 조건)의 청크 글은 바꿀 수 없다. 고친 문서는 새 ID 로 들어온다
CREATE FUNCTION chunk_text_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.chunk_text IS DISTINCT FROM OLD.chunk_text AND EXISTS(
       SELECT 1 FROM company_docs d WHERE d.doc_id=OLD.doc_id
          AND (d.run_id IS NULL OR EXISTS(SELECT 1 FROM doc_runs r WHERE r.run_id=d.run_id AND r.confirm_status='confirmed'))) THEN
    RAISE EXCEPTION 'CHUNK_TEXT_CHANGED'; END IF;
  RETURN NEW; END $$;
CREATE TRIGGER doc_chunks_text_guard BEFORE UPDATE OF chunk_text ON doc_chunks FOR EACH ROW EXECUTE FUNCTION chunk_text_guard();

-- ---------------------------------------------------------------- 공고(DB-52·R11): 게시 뒤 코퍼스 판·레벨 구성·날짜는 바꿀 수 없다.
-- 예외는 시험 모드의 '다음 날짜로 넘기기' 하나(OP-09a): 그 작업이 같은 트랜잭션에서 app.test_advance=on 을 켜고 날짜만 옮긴다. 상태에는 예외가 없다.
-- 상태 전이: draft → pending_publish, draft·pending_publish → open. open 에서 나가는 전이와 그 밖의 전이는 거부한다.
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

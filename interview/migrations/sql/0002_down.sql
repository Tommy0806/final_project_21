DROP VIEW IF EXISTS v_interview_affect_detail, v_interview_affect_trait_z, v_interview_affect_trait;
DROP TABLE IF EXISTS affect_note, interview_affect_trait, interview_affect_pad, interview_affect_value, interview_affect, interview_affect_run,
  trait_formula_version, pad_map, pad_map_version, affect_axis CASCADE;
DROP FUNCTION IF EXISTS affect_guard(), affect_axis_guard();

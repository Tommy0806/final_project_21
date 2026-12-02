# seed/

읽기 전용. 계정주 확정 2026-11-22. 고치지 않는다.

- `skills.json` — 표준 기술 사전 씨앗(skills 103, aliases 115, field_map 73). 지시서 `docs/claude/patches/2026-11-22-skills.md` 8절 그대로.
- `hrq_preferred_expected.json` — 인력 요청서 10건의 우대 기술 맞추기 기대값. 8절 그대로이되, 계정주 11-22 선택 (가)에 따라 HRQ-EMB-MED 한 건만 바뀌었다: "리눅스 서비스 관리"가 별칭 `리눅스`로 Linux에 맞춰진다(matched에 Linux, not_in_dictionary에서 뺌).

빠진 기술이 보이면 고치지 말고 보고한다. 담당자가 화면에서 등록한 기술은 DB에만 들어가고 이 파일은 바뀌지 않는다.

-- 0005 모집 인원(최종 결정 화면의 "합격 p명 / 모집 q명", S3-77·77a). DB-TRD 의 공고 표에 칸이 없어 더한다(R9). 계정주 승인: 2026-11-16 "나머지도 다 구현해줘".
ALTER TABLE job_postings ADD COLUMN headcount smallint CHECK(headcount IS NULL OR headcount > 0);

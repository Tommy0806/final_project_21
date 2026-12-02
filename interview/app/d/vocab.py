"""D 어휘(2.5절): 코퍼스·DB·프롬프트가 같은 값을 쓴다. algo 키 18개, 알고리즘 한글 이름 18개, 약점 태그 13개, 직무 코드 5개, 레벨 3개."""
from __future__ import annotations

ALGO_KEYS = ["impl", "bfsdfs", "brute", "greedy", "dp", "backtrack", "bitmask", "bsearch", "hash", "heap", "prefix", "shortest", "sort", "string", "topo", "tree", "twoptr", "unionfind"]
ALGO_NAMES = ["구현/시뮬레이션", "DFS/BFS", "완전탐색", "그리디", "동적 계획법", "백트래킹", "비트마스킹", "이진 탐색", "해시", "우선순위 큐/힙", "누적 합", "최단 경로(다익스트라)", "정렬", "문자열",
              "위상 정렬", "트리", "투 포인터/슬라이딩 윈도우", "Union Find"]
ALGO_NAME_OF = dict(zip(ALGO_KEYS, ALGO_NAMES))
WEAK_TAGS = ["경계값 처리", "구현 정확성", "그래프 탐색", "그리디 판단", "동적 계획법", "시간 복잡도", "예외 입력 처리", "오버플로·정밀도", "이분 탐색", "입출력 처리", "자료구조 선택", "최단 경로"]
DEFAULT_WEAK = "구현 정확성"
# algo 키의 기본 약점 태그(표기만 다른 것은 맞추고, 비면 이 태그로 채운다, DOC-40)
ALGO_DEFAULT_TAG = {"impl": "구현 정확성", "bfsdfs": "그래프 탐색", "brute": "시간 복잡도", "greedy": "그리디 판단", "dp": "동적 계획법", "backtrack": "시간 복잡도", "bitmask": "경계값 처리",
                    "bsearch": "이분 탐색", "hash": "자료구조 선택", "heap": "자료구조 선택", "prefix": "경계값 처리", "shortest": "최단 경로", "sort": "구현 정확성", "string": "입출력 처리",
                    "topo": "그래프 탐색", "tree": "자료구조 선택", "twoptr": "경계값 처리", "unionfind": "자료구조 선택"}
DEPTS = ["BE", "AI", "FE", "EMB", "DATA"]
LEVELS = ["신입", "주니어", "시니어"]
CT_BANDS = ["하", "중", "상"]

# 문서 종류(2.4절): 종류 → (파일 번호, doc_type, tier, 문서 ID 접두어, 최소 섹션)
KINDS = {
    "project3": {"file": "01", "doc_type": "project", "tier": 3, "min_sections": 2, "label": "3급 프로젝트", "stages": ["2차"]},
    "project2": {"file": "02", "doc_type": "project", "tier": 2, "min_sections": 3, "label": "2급 프로젝트", "stages": ["2차"]},
    "project1": {"file": "03", "doc_type": "project", "tier": 1, "min_sections": 2, "label": "1급 프로젝트", "stages": ["2차"]},
    "research": {"file": "04", "doc_type": "research", "tier": 1, "min_sections": 4, "label": "연구 논문", "stages": ["2차"]},
    "unit_code": {"file": "14", "doc_type": "unit_code", "tier": 0, "min_sections": 1, "label": "단위 코드", "stages": ["2차"]},
    "open_issue": {"file": "07", "doc_type": "open_issue", "tier": 2, "min_sections": 1, "label": "장애 해결 과제", "stages": ["2차"]},
    "incident_detail": {"file": "06", "doc_type": "incident", "tier": 2, "min_sections": 1, "label": "장애 회고 상세", "stages": ["2차"]},
    "incident_public": {"file": "06b", "doc_type": "incident", "tier": 3, "min_sections": 1, "label": "장애 회고 공개", "stages": ["1차", "2차"]},
}

#!/bin/bash
# 문서/src/*.html → 문서/*.pdf (Edge headless 인쇄). mermaid 그림이 그려질 시간을 기다린다.
cd "$(dirname "$0")"
EDGE="/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
declare -A NAME=(
 [langgraph]="LangGraph 흐름도 TRD — 정돌테크 AI 채용 면접 시스템 (2026-11-25)"
 [rag]="RAG TRD — 정돌테크 AI 채용 면접 시스템 (2026-11-25)"
 [functional]="TRD 기능 요구사항 — 정돌테크 AI 채용 면접 시스템 (2026-11-25)"
 [nonfunctional]="TRD 비기능 요구사항 — 정돌테크 AI 채용 면접 시스템 (2026-11-25)"
 [db]="DB TRD — 정돌테크 AI 채용 면접 시스템 (2026-11-25)"
 [trace]="TRD 요구사항 대조표 — 정돌테크 AI 채용 면접 시스템 (2026-11-25)"
 [system]="AI 채용 시스템 에이전트·그래프 구조 — 정돌테크 AI 채용 면접 시스템 (2026-11-25)"
 [code_map]="코드 지도 — 주요 파이썬 파일의 역할 — 정돌테크 AI 채용 면접 시스템 (2026-11-25)"
 [coding_screens]="코딩 테스트 화면 정의서(보충판) — 정돌테크 AI 채용 면접 시스템 (2026-12-02)"
 [prd]="PRD — 제품 요구사항 정의서 — 정돌테크 AI 채용 면접 시스템 (2026-12-02)"
 [prd_features]="PRD 기능 정의서 — 정돌테크 AI 채용 면접 시스템 (2026-12-02)"
 [prd_nfr]="PRD 비기능 정의서 — 정돌테크 AI 채용 면접 시스템 (2026-12-02)"
 [prd_flow]="PRD 워크플로우 액티비티 다이어그램 — 정돌테크 AI 채용 면접 시스템 (2026-12-02)"
)
for k in "${@:-langgraph rag functional nonfunctional db trace system code_map coding_screens prd prd_features prd_nfr prd_flow}"; do for f in $k; do
  [ -f "$f.html" ] || { echo "없음: $f.html"; continue; }
  out="$(cygpath -w "$PWD/../${NAME[$f]}.pdf")"
  "$EDGE" --headless=new --disable-gpu --no-pdf-header-footer --virtual-time-budget=20000 --run-all-compositor-stages-before-draw \
    --print-to-pdf="$out" "file:///$(cygpath -m "$PWD/$f.html")" 2>/dev/null
  echo "$f → ${NAME[$f]}.pdf"
done; done

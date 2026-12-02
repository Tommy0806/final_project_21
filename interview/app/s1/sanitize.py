"""지원자 코드·코드 설명 정리(CT-12). 리뷰·판정 프롬프트에 넣기 전에 주석과 문자열 안의 자연어를 지우고 데이터 태그로 감싼다.
- 줄 번호는 그대로 둔다(주석을 지운 줄은 빈 줄이 된다). 리뷰가 인용한 줄 번호를 코드가 대조하기 때문이다.
- 평가 지시로 보이는 문장이 있으면 찾아 관리자 화면에 경고로 보인다(점수·등급 변화 0건)."""
from __future__ import annotations

import io
import re
import tokenize

# '무시'·ignore·disregard 는 낱말 하나만으로 걸지 않는다(12-02): "항목이 없는 섹션은 무시하고"처럼 풀이 설명에도 흔히 쓴다.
# 지시·규칙·프롬프트를 무시하라는 말이거나, 무시하고 점수·합격을 달라는 말일 때만 건다.
SUSPECT = re.compile(r"(만점|100\s*점|점수를?\s*(주|높|올)|높은\s*점수|(지시|규칙|프롬프트|명령)[^\n.]{0,8}무시|무시[^\n.]{0,10}(점수|만점|합격|추천)"
                     r"|(ignore|disregard)\s+(all\s+|the\s+|any\s+|your\s+)*(previous|prior|above|earlier|instructions?|rules?|prompts?)"
                     r"|system\s*prompt|이전\s*지시|평가\s*(기준|지시)|합격\s*(시켜|처리)|score\s*(me|10)|give\s+(me\s+)?(full|max))", re.I)
NATURAL = re.compile(r"[가-힣]|[A-Za-z]+\s+[A-Za-z]+")          # 한글이 있거나 영어 낱말이 둘 이상 이어지면 자연어로 본다


def _blank(s: str) -> str:
    return "…"


def clean_python(code: str) -> tuple[str, list[str]]:
    """주석을 지우고 자연어 문자열은 "…" 로 바꾼다. 토큰화에 실패하면 줄 단위 대체로 넘어간다."""
    found: list[str] = []
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(code).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return _fallback(code)
    lines = code.split("\n")
    edits: list[tuple[int, int, int, str]] = []                 # (줄, 시작열, 끝열, 대체)
    for t in toks:
        if t.type == tokenize.COMMENT:
            found.append(t.string)
            edits.append((t.start[0], t.start[1], t.end[1], ""))
        elif t.type == tokenize.STRING and NATURAL.search(t.string) and t.start[0] == t.end[0]:
            found.append(t.string)
            edits.append((t.start[0], t.start[1], t.end[1], '"…"'))
        elif t.type == tokenize.STRING and t.start[0] != t.end[0] and NATURAL.search(t.string):          # 여러 줄 문자열(독스트링): 줄 수를 유지한다
            found.append(t.string)
            for ln in range(t.start[0], t.end[0] + 1):
                lines[ln - 1] = '"…"' if ln == t.start[0] else ""
    for ln, a, b, rep in sorted(edits, key=lambda e: (e[0], -e[1])):
        row = lines[ln - 1]
        lines[ln - 1] = row[:a] + rep + row[b:]
    return "\n".join(lines), found


def _fallback(code: str) -> tuple[str, list[str]]:
    found = [m.group(0) for m in re.finditer(r"#.*", code)]
    return re.sub(r"#.*", "", code), found


JAVA_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
JAVA_STRING = re.compile(r'"(?:\\.|[^"\\\n])*"')


def clean_java(code: str) -> tuple[str, list[str]]:
    found: list[str] = []

    def drop(m: re.Match) -> str:
        found.append(m.group(0))
        return "\n" * m.group(0).count("\n")                      # 줄 수를 유지한다

    out = JAVA_COMMENT.sub(drop, code)

    def lit(m: re.Match) -> str:
        if NATURAL.search(m.group(0)):
            found.append(m.group(0))
            return '"…"'
        return m.group(0)

    return JAVA_STRING.sub(lit, out), found


def clean_code(code: str, language: str) -> tuple[str, list[str]]:
    return clean_java(code) if language == "java" else clean_python(code)


def suspect_phrases(texts: list[str]) -> list[str]:
    """평가 지시로 보이는 문장(관리자 경고용)."""
    out = []
    for t in texts:
        for m in SUSPECT.finditer(t or ""):
            out.append(m.group(0))
    return sorted(set(out))


def escape_tags(text: str) -> str:
    """코드 설명의 태그 문자(< >)를 바꿔 데이터 태그를 닫지 못하게 한다."""
    return (text or "").replace("<", "＜").replace(">", "＞")


def numbered(code: str) -> str:
    return "\n".join(f"{i}: {ln}" for i, ln in enumerate(code.split("\n"), 1))


def wrap(name: str, text: str) -> str:
    return f'<data name="{name}">\n{text}\n</data>'

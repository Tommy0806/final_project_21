"""표준 기술 사전과 공고의 기술(지시서 2026-11-22: APP-36·36a~e, DOC-83~85, UI-226~229). 맞추기는 코드 규칙만(LLM 없음)."""
import json
import pathlib
import re
import sys

import psycopg
import pytest

from app.applications import service as APPS
from app.d import runs
from app.ingest import resume_to_db
from app.s0 import qualify
from app.skills import link as L
from app.skills import service as SK
from conftest import DB, posting_unlocked
from test_d_agent import denv  # noqa: F401
from test_d_flow import final_of, runner, to_staffing  # noqa: F401
from test_s0 import g, respond_with, submitted  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent          # finalproject/
SEED = ROOT / "seed" / "skills.json"
EXPECTED = ROOT / "seed" / "hrq_preferred_expected.json"
FIX = ROOT / "fixtures"
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import load_seed  # noqa: E402


@pytest.fixture(scope="module")
def d():
    with psycopg.connect(DB) as c:
        return L.load_dictionary(c)


def name_of(d, tok):
    sid = L.match(tok, d)
    return d.by_id.get(sid) if sid is not None else None


def _err(c, sql, params=()):
    try:
        with c.transaction():
            c.execute(sql, params)
    except psycopg.Error as e:
        return str(e).split("\n")[0]
    return ""


# ---------------------------------------------------------------------------------------------------- APP-36a·36b 나누기·맞추기
def test_APP36a_split_and_strip_examples(d):
    assert name_of(d, "Python 3.12") == "Python"
    assert name_of(d, "Java 17(학습용 API)") == "Java"
    assert name_of(d, "Spring Boot 기초") == "Spring Boot"
    assert name_of(d, "객체 저장소(S3 호환)") == "객체 저장소"
    assert L.split_tokens("Python, Java / C·C++\nGit") == ["Python", "Java", "C", "C++", "Git"]       # 쉼표·슬래시·가운뎃점·줄바꿈
    assert L.split_tokens("객체 저장소(S3 호환/MinIO), Redis") == ["객체 저장소(S3 호환/MinIO)", "Redis"]     # 괄호 안에서는 나누지 않는다
    rows = L.link_rows([{"field_raw": "프로그래밍", "skill_text_raw": "Python 3.12, Java 17(학습용 API)", "is_empty": False}], d)
    assert [i["token_raw"] for i in rows[0]["items"]] == ["Python 3.12", "Java 17(학습용 API)"]          # token_raw 에는 원문을 남긴다


def test_APP36a_version_strip_only_after_space_and_unstripped_first(d):
    assert name_of(d, "k6") == "k6" and name_of(d, "HL7") == "HL7" and name_of(d, "CSS3") == "CSS" and name_of(d, "ROS 2") == "ROS 2"   # 계정주 11-22: 떼기 전 글로 먼저


def test_APP36a_empty_rows_make_no_tokens(d):
    rows = L.link_rows([{"field_raw": "개발 관련", "skill_text_raw": "Python", "is_empty": True},
                        {"field_raw": "개발 관련", "skill_text_raw": "기재사항 없음", "is_empty": False}], d)
    assert [len(r["items"]) for r in rows] == [0, 0]


def test_APP36b_match_examples(d):
    assert name_of(d, "pandas") == name_of(d, "Pandas") == "Pandas"
    assert name_of(d, "ROS") == name_of(d, "ROS 2") == "ROS 2"
    assert name_of(d, "React Testing Library") == "Testing Library"
    assert name_of(d, "postgres") == name_of(d, "포스트그레스") == "PostgreSQL"
    assert name_of(d, "k8s") == "Kubernetes"
    assert L.normalize("Spring-Boot_ 3.x") == "springboot3x"


# ---------------------------------------------------------------------------------------------------- APP-36c 미등록
def test_APP36c_unregistered_tokens_stay_null_and_do_not_block_ingest(conn, d):
    assert name_of(d, "입력 검증") is None and name_of(d, "혼동 행렬") is None                          # 방법·개념은 사전에 넣지 않는다
    conn.execute("""INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,status,career_levels,corpus_version)
                    VALUES('JP-T-01','백엔드','백엔드 신입 모집','BE','TKT','open','{신입}','1110c')""")
    aid = resume_to_db.ingest(conn, {"pii": {"name": "시험"}, "skills": [{"field_raw": "검증", "skill_text_raw": "입력 검증, 혼동 행렬, Python", "is_empty": False}]},
                              posting_code="JP-T-01", is_test=True)
    rid = L.latest_resume_id(conn, aid)
    items = dict(conn.execute("SELECT i.token_raw, i.skill_id FROM resume_skill_items i JOIN resume_skills s USING(resume_skill_id) WHERE s.resume_id=%s", (rid,)).fetchall())
    assert items == {"입력 검증": None, "혼동 행렬": None, "Python": 1}                                      # 지원 건은 만들어졌다(막지 않는다)
    unreg = {u["token"] for u in SK.unregistered(conn, 5000)}
    assert {"입력 검증", "혼동 행렬"} <= unreg


def test_APP36c_register_and_alias_relink_same_token(conn):
    conn.execute("""INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,status,career_levels,corpus_version)
                    VALUES('JP-T-01','백엔드','백엔드 신입 모집','BE','TKT','open','{신입}','1110c')""")
    aid = resume_to_db.ingest(conn, {"pii": {"name": "시험"}, "skills": [{"field_raw": "검증", "skill_text_raw": "정돌시험기술(사내), 정돌시험별칭", "is_empty": False}]},
                              posting_code="JP-T-01", is_test=True)
    rid = L.latest_resume_id(conn, aid)
    q = "SELECT i.token_raw, i.skill_id FROM resume_skill_items i JOIN resume_skills s USING(resume_skill_id) WHERE s.resume_id=%s"
    try:
        r = SK.register(conn, "정돌시험기술(사내)", "개발 도구", None, 1)
        assert r["name"] == "정돌시험기술" and r["relinked"] >= 1
        r2 = SK.link_alias(conn, "정돌시험별칭", 1, 1)
        assert r2["alias"] == "정돌시험별칭" and r2["relinked"] >= 1
        items = dict(conn.execute(q, (rid,)).fetchall())
        assert items == {"정돌시험기술(사내)": r["skill_id"], "정돌시험별칭": 1}                             # 등록 뒤 같은 토큰의 skill_id 가 채워진다
        assert not {"정돌시험기술(사내)", "정돌시험별칭"} & {u["token"] for u in SK.unregistered(conn, 5000)}   # 목록에서 사라진다(UI-229)
        assert json.loads(SEED.read_text(encoding="utf-8"))["skills"][-1]["skill_id"] == 103                  # 씨앗 파일은 바뀌지 않는다
    finally:
        conn.execute("UPDATE resume_skill_items SET skill_id=NULL WHERE token_raw IN ('정돌시험기술(사내)','정돌시험별칭')")
        conn.execute("DELETE FROM skill_aliases WHERE alias IN ('정돌시험별칭','정돌시험기술')")
        conn.execute("DELETE FROM skills WHERE name='정돌시험기술'")


# ---------------------------------------------------------------------------------------------------- APP-36·36d 가상 지원자 38명
def _fixture_rows(d):
    files = sorted((FIX / "json").glob("*.json")) + sorted((FIX / "pdf_expected").glob("*.json"))
    assert len(files) == 38
    return [r for f in files for r in L.link_rows(json.loads(f.read_text(encoding="utf-8")).get("skills"), d)]


def test_APP36_fixture_link_ratio_at_least_85(d):
    toks = [i for r in _fixture_rows(d) for i in r["items"]]
    linked = sum(i["skill_id"] is not None for i in toks)
    print(f"tokens={len(toks)} linked={linked} ratio={linked / len(toks):.4f}")
    assert linked / len(toks) >= 0.85
    assert (len(toks), linked) == (380, 329)                                                              # 참고값(지시서 6절)과 같다


def test_APP36d_fixture_fields_all_mapped(d):
    other = {r["field_raw"] for r in _fixture_rows(d) if r["field_std"] == "other"}
    assert other == {"조리 실무", "식재료 관리", "위생 관리", "업무 개선", "문제 대응", "직원 교육", "개발 관련"}   # field_map 에 other 로 적힌 7가지뿐
    assert all(r["field_raw"] in d.field_map for r in _fixture_rows(d))                                  # 맞춰지지 않은 분야 이름 0개
    assert L.field_std("없는 분야", d) == "other"                                                          # 없으면 other, 반려하지 않는다


# ---------------------------------------------------------------------------------------------------- APP-36e 코딩 언어
def test_APP36e_coding_lang_options_are_python_and_java_only(conn, seeded):
    assert SK.coding_langs(conn) == ["Python", "Java"]
    from app.s1 import session as S1
    assert set(S1._langs(conn, seeded.aid)) <= {"python", "java"}                                         # 응시 화면 언어 선택지도 is_coding_lang 에서


# ---------------------------------------------------------------------------------------------------- DOC-84 인력 요청서 우대 기술
def test_DOC84_hrq_preferred_matches_expected_all_10(d):
    exp = json.loads(EXPECTED.read_text(encoding="utf-8"))["requests"]
    assert len(exp) == 10
    for q in exp:
        r = L.match_preferred(q["source_text"], d)
        assert (r["matched"], r["not_in_dictionary"]) == (q["matched"], q["not_in_dictionary"]), q["request"]


def test_DOC84_hrq_source_text_comes_from_corpus_requirement():
    from app.d import staffing as ST
    md = (ROOT / "corpus" / "17_부서인력요청서.md").read_text(encoding="utf-8")
    for q in json.loads(EXPECTED.read_text(encoding="utf-8"))["requests"]:
        m = re.search(rf"## {q['request']}-R\d+ 우대 기술\n(?:.*\n)*?- 요건: (.+)", md)
        assert m, q["request"]
        assert ST.hrq_preferred_text("- 요건: " + m.group(1)) == q["source_text"], q["request"]


# ---------------------------------------------------------------------------------------------------- DOC-83·85 DB 규칙
def test_DOC83_85_db_rejects_non_dictionary_and_derives_required_rows(conn):
    conn.execute("SELECT set_config('app.test_advance','off',false)")
    conn.execute("""INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,status,career_levels,required_langs,headcount)
                    VALUES('JP-T-01','백엔드','백엔드 신입 모집','BE','TKT','draft','{신입}','{python}',2)""")
    rows = lambda: conn.execute("SELECT k.name, ps.kind FROM posting_skills ps JOIN skills k USING(skill_id) WHERE posting_code='JP-T-01' ORDER BY 1").fetchall()  # noqa: E731
    assert conn.execute("SELECT required_langs FROM job_postings WHERE posting_code='JP-T-01'").fetchone()[0] == ["Python"]   # 표준 이름으로 맞춘다
    assert rows() == [("Python", "required")]                                                              # required 행은 required_langs 에서(DOC-85)
    assert "SKILL_NOT_IN_DICTIONARY" in _err(conn, "UPDATE job_postings SET required_langs='{Rust}' WHERE posting_code='JP-T-01'")
    assert "SKILL_NOT_IN_DICTIONARY" in _err(conn, "UPDATE job_postings SET required_langs='{C++}' WHERE posting_code='JP-T-01'")   # 코딩 언어가 아닌 필수 언어
    assert "SKILL_NOT_IN_DICTIONARY" in _err(conn, "INSERT INTO posting_skills VALUES('JP-T-01', 99999, 'preferred')")
    assert "SKILL_NOT_IN_DICTIONARY" in _err(conn, "INSERT INTO posting_skills VALUES('JP-T-01', 4, 'required')")       # C++ 를 필수로
    assert "POSTING_REQUIRED_SKILL_DERIVED" in _err(conn, "INSERT INTO posting_skills VALUES('JP-T-01', 2, 'required')")  # 직접 쓴 required 행
    assert "POSTING_REQUIRED_SKILL_DERIVED" in _err(conn, "DELETE FROM posting_skills WHERE posting_code='JP-T-01' AND kind='required'")
    assert "check constraint" in _err(conn, "INSERT INTO posting_skills VALUES('JP-T-01', 30, 'bonus')")
    conn.execute("INSERT INTO posting_skills VALUES('JP-T-01', 30, 'preferred')")                          # Kafka
    conn.execute("UPDATE job_postings SET required_langs='{Python,Java}' WHERE posting_code='JP-T-01'")
    assert rows() == [("Java", "required"), ("Kafka", "preferred"), ("Python", "required")]
    mismatch = conn.execute("""SELECT count(*) FROM job_postings p WHERE (SELECT coalesce(array_agg(k.name ORDER BY k.name), '{}') FROM posting_skills ps JOIN skills k USING(skill_id)
                                WHERE ps.posting_code=p.posting_code AND ps.kind='required') IS DISTINCT FROM (SELECT coalesce(array_agg(x ORDER BY x), '{}') FROM unnest(p.required_langs) x)""").fetchone()[0]
    assert mismatch == 0                                                                                   # 두 값이 다른 공고 0건
    # 게시 뒤 잠금(DOC-85, decisions.md 게시 뒤 잠금): 필수 언어·우대 기술·직군·제품·모집 인원
    conn.execute("UPDATE job_postings SET status='open', corpus_version='1110c' WHERE posting_code='JP-T-01'")
    for sql in ("UPDATE job_postings SET required_langs='{Java}' WHERE posting_code='JP-T-01'", "UPDATE job_postings SET job_family='FE' WHERE posting_code='JP-T-01'",
                "UPDATE job_postings SET topic='MED' WHERE posting_code='JP-T-01'", "UPDATE job_postings SET headcount=3 WHERE posting_code='JP-T-01'",
                "INSERT INTO posting_skills VALUES('JP-T-01', 27, 'preferred')", "DELETE FROM posting_skills WHERE posting_code='JP-T-01' AND skill_id=30"):
        assert "POSTING_VERSION_IMMUTABLE" in _err(conn, sql), sql
    conn.execute("UPDATE job_postings SET public_title='백엔드 신입 모집(고침)' WHERE posting_code='JP-T-01'")   # 잠기지 않는 칸


def test_DOC83_85_staffing_prefill_and_confirm_write_posting_skills(denv, runner):
    e = denv
    rid = to_staffing(e, runner)
    runner.d.resume(rid, {"kind": "confirm", "admin": e.admin})
    view = runs.staffing_view(e.c, rid)
    req = view["llm_proposal"]["requests"][0]
    assert req["preferred_skills"] == ["Python"] and req["preferred_unmatched"] == [] and req["required_langs"] == []   # 에이전트가 사전으로 미리 채운다(DOC-84)
    assert view["skills"]["coding_langs"] == ["Python", "Java"] and len(view["skills"]["items"]) >= 103          # 화면 선택지는 DB 에서(UI-226·APP-36e)
    bad = final_of(view["llm_proposal"])
    bad["requests"][0]["preferred_skills"] = ["Kafka", "입력 검증"]
    out = runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": bad})
    assert out.get("error") == "STAFFING_INVALID" and "SKILL_NOT_IN_DICTIONARY" in out["message"]             # 사전 밖의 이름은 저장되지 않는다
    bad["requests"][0].update(preferred_skills=["Kafka"], required_langs=["C++"])
    assert "SKILL_NOT_IN_DICTIONARY" in runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": bad})["message"]
    good = final_of(view["llm_proposal"])
    good["requests"][0].update(required_langs=["Python"], preferred_skills=["Python", "Kafka", "Redis"])
    out = runner.d.resume(rid, {"kind": "confirm", "admin": e.admin, "final": good})
    codes = [p["posting_code"] for p in out["postings"]]
    assert codes
    for code in codes:
        assert SK.posting_skills(e.c, code) == {"required": ["Python"], "preferred": ["Kafka", "Redis"]}       # 필수로 고른 Python 은 우대에서 빠진다
        assert e.c.execute("SELECT required_langs FROM job_postings WHERE posting_code=%s", (code,)).fetchone()[0] == ["Python"]


# ---------------------------------------------------------------------------------------------------- S0-06 필수 언어 판정
def test_S0_06_required_language_by_linked_skill_ids_not_substring(seeded):
    posting_unlocked(seeded, "UPDATE job_postings SET required_langs='{Python}' WHERE posting_code='JP-T-01'")
    aid = seeded.aid
    sub_only = [{"field_raw": "프로그래밍", "skill_text_raw": "Java", "description": "python 스크립트를 읽어 본 적이 있다", "is_empty": False}]
    ok, missing, need = qualify.has_languages(seeded, aid, "JP-T-01", sub_only)
    assert (ok, missing, need) == (False, ["Python"], ["Python"])                                           # 설명 글의 낱말은 보유 기술이 아니다
    alias = [{"field_raw": "프로그래밍", "skill_text_raw": "파이썬 3.11", "description": "", "is_empty": False}]
    assert qualify.has_languages(seeded, aid, "JP-T-01", alias)[0] is True                                  # 별칭(파이썬)도 같은 기술이다
    rid = L.latest_resume_id(seeded, aid)
    assert seeded.execute("SELECT count(*) FROM resume_skills WHERE resume_id=%s", (rid,)).fetchone()[0] == 1   # 판정은 DB 의 연결 행으로 한다


# ---------------------------------------------------------------------------------------------------- DOC-83 우대 기술은 평가 입력에 없다
def test_DOC83_preferred_skills_not_read_by_evaluation_code():
    app = pathlib.Path(__file__).resolve().parent.parent / "app"
    for sub in ("s0", "s1", "s2", "s3", "graph"):
        for p in (app / sub).rglob("*.py"):
            src = p.read_text(encoding="utf-8")
            if "posting_skills" in src:
                assert p.name == "qualify.py" and "kind='required'" in src and "preferred" not in src.split("def has_languages")[1].split('"""', 2)[2], p   # 필수 언어 판정만 required 행을 읽는다


def test_DOC83_preferred_skills_absent_from_s0_llm_inputs(seeded, g, monkeypatch):
    seen = respond_with(monkeypatch)
    aid, _ = submitted(seeded)
    seeded.execute("ALTER TABLE posting_skills DISABLE TRIGGER posting_skills_guard")                     # 시험 준비: 게시한 공고에 우대 기술을 넣는다
    try:
        seeded.execute("INSERT INTO posting_skills(posting_code,skill_id,kind) SELECT 'JP-T-01', skill_id, 'preferred' FROM skills WHERE name IN ('MAVLink','pydicom')")
    finally:
        seeded.execute("ALTER TABLE posting_skills ENABLE TRIGGER posting_skills_guard")
    g.start(aid)
    assert seen and not any(("MAVLink" in pr or "pydicom" in pr) for _, pr in seen)                        # 1차 평가 LLM 입력 어디에도 없다


# ---------------------------------------------------------------------------------------------------- 이력서 저장 = 표 적재
def test_APP36_submit_and_revise_write_resume_skills(conn):
    conn.execute("""INSERT INTO job_postings(posting_code,title,public_title,job_family,topic,status,career_levels,corpus_version)
                    VALUES('JP-T-01','백엔드','백엔드 신입 모집','BE','TKT','open','{신입}','1110c')""")
    aid = resume_to_db.ingest(conn, {"pii": {"name": "시험"}, "skills": [{"field_raw": "백엔드", "skill_text_raw": "Java, Spring Boot", "is_empty": False}]},
                              posting_code="JP-T-01", is_test=True)
    rid = L.latest_resume_id(conn, aid)
    assert L.linked_skill_ids(conn, rid) == {2, 11}
    # 수정(revise)과 같은 경로: 기술내역을 고치면 다시 쓴다
    L.write_resume_skills(conn, rid, [{"field_raw": "백엔드", "skill_text_raw": "Kotlin", "is_empty": False}])
    assert L.linked_skill_ids(conn, rid) == {5}
    assert "write_resume_skills" in pathlib.Path(APPS.__file__).read_text(encoding="utf-8").split("def submit")[1].split("def _owned")[0]
    assert "write_resume_skills" in pathlib.Path(APPS.__file__).read_text(encoding="utf-8").split("def revise")[1]


# ---------------------------------------------------------------------------------------------------- 재적재
def test_seed_reload_keeps_row_counts():
    seed = json.loads(SEED.read_text(encoding="utf-8"))
    with psycopg.connect(DB, autocommit=True) as c:
        a = load_seed.load(c, seed)
        b = load_seed.load(c, seed)
    assert (a["skills"], a["skill_aliases"], a["skill_field_map"]) == (b["skills"], b["skill_aliases"], b["skill_field_map"])
    assert a["missing"] == [] and a["coding_langs"] == ["Python", "Java"]
    assert (len(seed["skills"]), len(seed["aliases"]), len(seed["field_map"])) == (103, 115, 73)

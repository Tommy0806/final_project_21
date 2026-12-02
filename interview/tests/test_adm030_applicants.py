"""지원자 현황(ADM-030): AI 1차 결론(평가 전엔 빈 칸), 삭제된 지원자 '삭제됨'(이름 없음), 상세의 개정별 지원서·기재 부족 알림·반복 내용 경고·원본 PDF·삭제 예정일."""
import json

import pytest
from fastapi.testclient import TestClient

from app.api import auth
from app.main import create_app
from test_accounts_apps import env  # noqa: F401
from test_applications import start_test, submit_min


@pytest.fixture()
def adm(env):
    env.db.execute("INSERT INTO admin_accounts(login_id,password_hash,display_name) VALUES('adm030.hr',%s,'시험담당') ON CONFLICT(login_id) DO UPDATE SET password_hash=excluded.password_hash",
                   (auth.hash_password("pw-1234"),))
    c = TestClient(create_app(env.orch, start_watcher=False)); c.__enter__()
    assert c.post("/api/admin/login", json={"login_id": "adm030.hr", "password": "pw-1234"}).status_code == 200
    yield c
    c.__exit__(None, None, None)
    env.db.execute("DELETE FROM admin_accounts WHERE login_id='adm030.hr'")


def test_ADM030_list_and_detail_carry_the_defined_fields(env, adm):
    db = env.db
    start_test(env.c)
    aid = submit_min(env.c)
    row = next(i for i in adm.get("/api/admin/applications").json()["items"] if i["application_id"] == aid)
    assert row["ai_first"] is None and row["purged"] is False                                    # 1차 평가 전에는 AI 1차 결론 칸이 비어 있다
    d = adm.get(f"/api/admin/applications/{aid}").json()
    assert [v["revision"] for v in d["revision_forms"]] == [1] and "essays" in d["revision_forms"][0]["resume"]     # 개정별 지원서(APP-41)
    assert d["sparse"] is None and d["repeat_warnings"] == [] and d["original_pdf"] is None       # 아직 평가 전 · 경고 없음 · PDF 로 내지 않음
    assert adm.get(f"/api/admin/applications/{aid}/pdf").status_code == 404
    # 기재 부족 알림과 반복 내용 경고
    db.execute("INSERT INTO screening_filters(application_id,rule,passed,detail,sparse,sparse_reason) VALUES(%s,'sparse_check',true,'{}',true,'프로젝트 설명이 짧습니다')", (aid,))
    db.execute("INSERT INTO validation_log(application_id,field,code,level) VALUES(%s,'essays.지원동기','TEXT_LOW_QUALITY','warn')", (aid,))
    d = adm.get(f"/api/admin/applications/{aid}").json()
    assert d["sparse"] == {"sparse": True, "reason": "프로젝트 설명이 짧습니다"}
    assert d["repeat_warnings"] == [{"field": "essays.지원동기", "code": "TEXT_LOW_QUALITY", "message": "반복된 내용이 있습니다. 확인해 주세요"}]
    # 삭제 예정일 · 삭제됨
    db.execute("UPDATE applications SET retain_until=now()+interval '3 days' WHERE application_id=%s", (aid,))
    assert adm.get(f"/api/admin/applications/{aid}").json()["retain_until"]
    db.execute("UPDATE applications SET purged_at=now() WHERE application_id=%s", (aid,))
    row = next(i for i in adm.get("/api/admin/applications").json()["items"] if i["application_id"] == aid)
    assert row["purged"] is True and row["name"] is None and row["status_label"] == "삭제됨"          # 줄은 남고 개인정보는 없다
    assert adm.get(f"/api/admin/applications/{aid}").json()["purged"] is True
    db.execute("UPDATE applications SET purged_at=NULL, retain_until=NULL WHERE application_id=%s", (aid,))


def test_ADM030_pdf_endpoint_requires_admin(env):
    anon = TestClient(create_app(env.orch, start_watcher=False))
    assert anon.get("/api/admin/applications/1/pdf").status_code == 401

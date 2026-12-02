"""publish_postings: 게시가 거절되면 점검 결과를 기록하고, 허용된 횟수만큼 담당자처럼 '다시 생성'을 누른 뒤 다시 게시한다(가짜 판은 0회 = 지금과 같다)."""
import pathlib

p = pathlib.Path("tests/test_e2e.py")
s = p.read_text(encoding="utf-8")
old = '''    codes = ok.json()["postings"]
    for code in codes:
        assert c.post(f"/api/admin/job-postings/{code}/publish").status_code == 200
    return codes
'''
new = '''    codes = ok.json()["postings"]
    w.publish_log = []
    for code in codes:
        for attempt in range(PUBLISH_REGEN + 1):
            r = c.post(f"/api/admin/job-postings/{code}/publish")
            if r.status_code == 200:
                break
            chk = c.get(f"/api/admin/job-postings/{code}").json().get("check")
            w.publish_log.append({"code": code, "attempt": attempt, "status": r.status_code, "detail": r.json().get("detail"), "check": chk})
            if attempt < PUBLISH_REGEN:                                                                                 # 담당자가 점검 결과를 보고 "다시 생성"을 누른다
                c.post(f"/api/admin/job-postings/{code}/regenerate")
        assert r.status_code == 200, (code, w.publish_log)
    return codes
'''
assert s.count(old) == 1
s = s.replace(old, new, 1)
old2 = 'TO = {"stage": 180,'
new2 = 'PUBLISH_REGEN = 0                                                                                                    # 게시 거절 때 "다시 생성" 횟수(실제 LLM 판만 늘린다)\nTO = {"stage": 180,'
assert s.count(old2) == 1
s = s.replace(old2, new2, 1)
p.write_text(s, encoding="utf-8")

q = pathlib.Path("tests/test_e2e_real.py")
t = q.read_text(encoding="utf-8")
old3 = '    monkeypatch.setitem(E.TO, "iv", 600)\n'
new3 = '    monkeypatch.setitem(E.TO, "iv", 600)\n    monkeypatch.setattr(E, "PUBLISH_REGEN", 2)\n'
assert t.count(old3) == 1
t = t.replace(old3, new3, 1)
old4 = '    out = {"reached": reached, "error": error, "seconds": times, "calls": calls, "per_applicant": per}'
new4 = '    out = {"reached": reached, "error": error, "seconds": times, "publish_log": getattr(w, "publish_log", []), "calls": calls, "per_applicant": per}'
assert t.count(old4) == 1
t = t.replace(old4, new4, 1)
q.write_text(t, encoding="utf-8")
print("patched")

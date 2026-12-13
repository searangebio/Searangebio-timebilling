import json


def test_roundtrip_identical(authed, sample_text):
    r = authed.post("/api/import", data=sample_text, headers={**authed.h, "Content-Type": "application/json"})
    assert r.status_code == 200, r.data
    res = r.get_json()
    assert res["file"] == res["live"] and res["live"]["counts"]["entries"] == 60
    out = authed.get("/api/export")
    assert out.headers["Content-Disposition"].startswith('attachment; filename="timebilling-backup-')
    exp, orig = json.loads(out.data), json.loads(sample_text)
    assert list(exp.keys()) == list(orig.keys())
    exp["exportedAt"] = orig["exportedAt"]
    assert exp == orig
    # byte-identical when serialised the way the app does (JSON.stringify(x, null, 2))
    assert json.dumps(exp, ensure_ascii=False, indent=2) == sample_text


def test_replace_needs_confirm_and_merge(authed, sample_text):
    h = {**authed.h, "Content-Type": "application/json"}
    authed.post("/api/import", data=sample_text, headers=h)
    assert authed.post("/api/import", data=sample_text, headers=h).status_code == 409
    authed.put("/api/records/clients/c1", json={"data": {"name": "Changed"}, "baseVersion": 1}, headers=authed.h)
    r = authed.post("/api/import?mode=merge", data=sample_text, headers=h).get_json()
    assert r["added"] == 0
    exp = json.loads(authed.get("/api/export").data)
    assert exp["clients"][0]["name"] == "Changed"
    r = authed.post("/api/import?mode=replace&confirm=1", data=sample_text, headers=h).get_json()
    assert r["file"] == r["live"]
    assert json.loads(authed.get("/api/export").data)["clients"][0]["name"] == "Acme Labs"


def test_accepts_safety_copy_wrapper_and_rejects_junk(authed, sample_text):
    h = {**authed.h, "Content-Type": "application/json"}
    d = json.loads(sample_text)
    wrapped = json.dumps({"at": 1, "reason": "Daily", "counts": {}, "data": {k: d[k] for k in ("clients", "projects", "retainers", "entries", "invoices", "meta")}})
    assert authed.post("/api/import", data=wrapped, headers=h).status_code == 200
    assert authed.post("/api/import?confirm=1", data="not json", headers=h).status_code == 400
    assert authed.post("/api/import?confirm=1", data='{"clients":[{"name":"no id"}]}', headers=h).status_code == 400
    assert authed.post("/api/import?confirm=1", data='{"entries":[{"id":"e","date":"11/3/26"}]}', headers=h).status_code == 400

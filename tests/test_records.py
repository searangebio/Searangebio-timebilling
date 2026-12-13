def put(c, coll, rid, data, base, **kw):
    return c.put(f"/api/records/{coll}/{rid}", json={"data": data, "baseVersion": base, **kw}, headers=c.h)


def test_crud_and_versions(authed):
    r = put(authed, "clients", "c1", {"name": "Acme"}, 0)
    assert r.status_code == 200 and r.get_json()["version"] == 1
    r = put(authed, "clients", "c1", {"name": "Acme Labs"}, 1)
    assert r.get_json()["version"] == 2 and r.get_json()["data"] == {"id": "c1", "name": "Acme Labs"}
    ch = authed.get("/api/changes?since=0").get_json()
    assert [x["id"] for x in ch["records"]] == ["c1"] and ch["seq"] == 2
    assert authed.get(f"/api/changes?since={ch['seq']}").get_json()["records"] == []
    r = authed.delete("/api/records/clients/c1", json={"baseVersion": 2}, headers=authed.h)
    assert r.status_code == 200 and r.get_json()["deleted"]
    rec = authed.get("/api/changes?since=2").get_json()["records"][0]
    assert rec["deleted"] and rec["version"] == 3


def test_conflict_detected_not_overwritten(authed):
    put(authed, "entries", "e1", {"date": "2026-11-01", "hours": 1}, 0)
    a = put(authed, "entries", "e1", {"date": "2026-11-01", "hours": 2}, 1)   # device A
    assert a.status_code == 200
    b = put(authed, "entries", "e1", {"date": "2026-11-01", "hours": 3}, 1)   # device B, stale
    assert b.status_code == 409
    body = b.get_json()
    assert body["current"]["data"]["hours"] == 2 and body["current"]["version"] == 2
    # B chooses "keep mine": retries on top of the current version
    assert put(authed, "entries", "e1", {"date": "2026-11-01", "hours": 3}, 2).get_json()["version"] == 3
    # creating something that already exists is also a conflict
    assert put(authed, "entries", "e1", {"date": "2026-11-02"}, 0).status_code == 409


def test_identical_write_is_not_a_conflict(authed):
    put(authed, "meta", "timer", {"running": True, "startedAt": 1}, 0)
    r = put(authed, "meta", "timer", {"running": True, "startedAt": 1}, 0)
    assert r.status_code == 200 and r.get_json()["version"] == 1


def test_shared_timer_visible_to_other_device(app, authed, google):
    from conftest import GOOD, do_login
    phone = app.test_client()
    do_login(phone, google, GOOD)
    put(authed, "meta", "timer", {"running": True, "projectId": "p1", "startedAt": 1730000000000}, 0)
    recs = phone.get("/api/changes?since=0").get_json()["records"]
    assert recs[0]["data"]["running"] is True


def test_history_logged(authed):
    put(authed, "clients", "c9", {"name": "A"}, 0)
    put(authed, "clients", "c9", {"name": "B"}, 1)
    h = authed.get("/api/history?coll=clients&id=c9").get_json()
    assert [x["action"] for x in h] == ["update", "create"]
    assert '"B"' in h[0]["after"] and '"A"' in h[0]["before"] and h[0]["device"] == "test"


def test_bad_input(authed):
    assert put(authed, "nope", "x", {"a": 1}, 0).status_code == 400
    assert authed.put("/api/records/clients/x", json={"data": [1]}, headers=authed.h).status_code == 400

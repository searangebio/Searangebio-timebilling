from test_records import put

INV = {"number": "TST-0009", "clientId": "c1", "status": "draft", "lines": [{"desc": "x", "amount": 100}], "total": 100}


def test_draft_editable_then_locked_once_sent(authed):
    assert put(authed, "invoices", "i9", INV, 0).status_code == 200
    assert put(authed, "invoices", "i9", {**INV, "total": 120, "lines": [{"desc": "x", "amount": 120}]}, 1).status_code == 200
    sent = {**INV, "total": 120, "lines": [{"desc": "x", "amount": 120}], "status": "sent"}
    assert put(authed, "invoices", "i9", sent, 2).status_code == 200          # draft -> sent allowed
    # status/payment changes stay allowed on a sent invoice
    paid = {**sent, "status": "paid", "payments": [{"id": "p", "amount": 120}], "paidDate": "2026-11-20"}
    assert put(authed, "invoices", "i9", paid, 3).status_code == 200
    # content edits are locked
    r = put(authed, "invoices", "i9", {**paid, "total": 999}, 4)
    assert r.status_code == 423 and r.get_json()["fields"] == ["total"]
    assert authed.delete("/api/records/invoices/i9", json={"baseVersion": 4}, headers=authed.h).status_code == 423
    # ...unless saved as a new revision, which keeps the sent version
    r = put(authed, "invoices", "i9", {**paid, "total": 999}, 4, revise=True, reason="typo")
    assert r.status_code == 200
    revs = authed.get("/api/invoices/i9/revisions").get_json()
    assert len(revs) == 1 and revs[0]["data"]["total"] == 120 and revs[0]["reason"] == "typo"
    h = authed.get("/api/history?coll=invoices&id=i9").get_json()
    assert h[0]["action"] == "update+revision"

"""Read-only Mercury sync: matching, payment application, HTTP client, and endpoints."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from timebilling import mercury as m
from timebilling.backup import last_job
from timebilling.store import snapshot


class FakeMercury:
    """In-memory stand-in for MercuryClient. Records every call; offers only GET-like methods."""

    def __init__(self, customers=None, invoices=None, payments=None, error=None):
        self.customers = list(customers or [])
        self.invoices = list(invoices or [])
        self.payments = dict(payments or {})  # invoice_id -> [payments]
        self.error = error
        self.calls = []

    def list_customers(self):
        self.calls.append("list_customers")
        if self.error:
            raise self.error
        return self.customers

    def list_invoices(self):
        self.calls.append("list_invoices")
        if self.error:
            raise self.error
        return self.invoices

    def list_invoice_payments(self, invoice_id):
        self.calls.append(("list_invoice_payments", invoice_id))
        if self.error:
            raise self.error
        return list(self.payments.get(invoice_id, []))


def _inv(**kw):
    base = dict(id="i1", number="TB-0001", clientId="c1", status="sent", total=637.5,
                issueDate="2026-11-02", dueDate="2026-11-17", payments=[])
    base.update(kw)
    return base


def _client(**kw):
    base = dict(id="c1", name="Initech", email="ap@initech.example", currency="GBP")
    base.update(kw)
    return base


def _m(**kw):
    base = dict(id="bb05bf70-e8e7-11f1-ae9b-a11f71a77467", number="INV-1", status="Unpaid",
                amount=637.5, customer="Initech Ltd", customerId="cust-1",
                slug="7fmdzprwvg189bdp", url="https://app.mercury.com/pay/7fmdzprwvg189bdp",
                invoiceDate="2026-11-02", dueDate="2026-11-17")
    base.update(kw)
    return base


# ---------------------------------------------------------------- matching
def test_match_by_mercury_id_first():
    local = [_inv(mercuryId="mid-old", number="OTHER", total=10), _inv(id="i2", number="TB-0001", mercuryId="mid-1", total=100)]
    mercury = [_m(id="mid-1", number="INV-99", amount=100, customer="X")]
    rows = m.match_invoices(local, [_client()], mercury)
    assert rows[0]["i"]["id"] == "i2" and rows[0]["how"] == "Mercury ID"


def test_match_by_invoice_number():
    rows = m.match_invoices([_inv(number="tb-0001")], [_client()], [_m(number="TB-0001", amount=637.5)])
    assert rows[0]["how"] == "Invoice number" and rows[0]["i"]["id"] == "i1"


def test_match_by_unique_client_and_amount_with_legal_suffix():
    # Numbers do not share a tail (INV-1 vs TB-0004); names differ only by "Ltd".
    rows = m.match_invoices([_inv(number="TB-0004")], [_client(name="Initech")], [_m(number="INV-1")])
    assert rows[0]["how"] == "Client + amount" and rows[0]["i"]["id"] == "i1"


def test_no_match_when_client_and_amount_are_ambiguous():
    local = [_inv(number="TB-0004"), _inv(id="i2", number="TB-0008", total=637.5, clientId="c1")]
    rows = m.match_invoices(local, [_client()], [_m(number="INV-1")])
    assert rows[0]["i"] is None and rows[0]["how"] == ""


def test_skips_void_invoices_and_does_not_create():
    rows = m.match_invoices([_inv(status="void")], [_client()], [_m(number="TB-0001")])
    assert rows[0]["i"] is None


def test_tail_digits_and_amount_when_unique():
    # TB-0004 vs TB-0004: numbers differ, tail digits and amount uniquely agree.
    rows = m.match_invoices([_inv(number="TB-0004")], [_client(name="Other")],
                            [_m(number="INV-0004", customer="Nobody")])
    assert rows[0]["how"] == "Number digits + amount"


def test_same_client_by_stored_mercury_customer_id():
    rows = m.match_invoices(
        [_inv(number="TB-0004")], [_client(name="Totally Different", mercuryCustomerId="cust-1")],
        [_m(number="INV-1", customer="Acme", customerId="cust-1")],
    )
    assert rows[0]["how"] == "Client + amount"


# ---------------------------------------------------------------- plans
def test_paid_adds_mercury_payment_and_marks_paid():
    plan = m.plan_invoice(_inv(), _m(status="Paid", amountPaid=637.5, paidAt="2026-11-20"), today="2026-11-25")
    assert plan["pay"]["source"] == "mercury" and plan["pay"]["amount"] == 637.5
    assert plan["pay"]["date"] == "2026-11-20"
    assert plan["n"]["status"] == "paid" and plan["n"]["paidDate"] == "2026-11-20"
    assert plan["n"]["mercuryStatus"] == "Paid"


def test_second_sync_does_not_duplicate_payment():
    first = m.plan_invoice(_inv(), _m(status="Paid", amountPaid=637.5, paidAt="2026-11-20"))
    again = m.plan_invoice(first["n"], _m(status="Paid", amountPaid=637.5, paidAt="2026-11-20"))
    assert again["pay"] is None and len(again["n"]["payments"]) == 1
    assert again["n"]["status"] == "paid"


def test_cancelled_is_flagged_not_voided():
    plan = m.plan_invoice(_inv(), _m(status="Cancelled"))
    assert plan["n"]["status"] == "sent"
    assert plan["pay"] is None
    assert any("Cancelled" in n for n in plan["notes"])
    assert plan["n"]["mercuryStatus"] == "Cancelled"


def test_draft_marked_sent_when_unpaid_in_mercury():
    plan = m.plan_invoice(_inv(status="draft"), _m(status="Unpaid"))
    assert plan["n"]["status"] == "sent" and plan["pay"] is None


def test_amount_mismatch_is_noted():
    plan = m.plan_invoice(_inv(total=700), _m(status="Unpaid", amount=637.5))
    assert any("Amount differs" in n for n in plan["notes"])
    assert plan["n"]["status"] == "sent" and plan["pay"] is None


# ---------------------------------------------------------------- apply + HTTP + endpoints
def _load(authed, clients, invoices):
    body = {"format": "timebilling-backup", "version": 1, "exportedAt": "2026-11-25T00:00:00.000Z",
            "clients": clients, "projects": [], "retainers": [], "entries": [],
            "invoices": invoices, "meta": []}
    import json
    r = authed.post("/api/import", data=json.dumps(body),
                    headers={**authed.h, "Content-Type": "application/json"})
    assert r.status_code == 200, r.data


def test_mercury_is_off_by_default(authed, cfg):
    assert cfg.mercury_enabled is False
    r = authed.post("/api/mercury/sync", headers=authed.h)
    assert r.status_code == 404 and r.get_json()["ok"] is False
    assert authed.post("/api/mercury/invoices/x/push", headers=authed.h).status_code == 404
    assert authed.get("/api/mercury/invoices/x/preview").status_code == 404
    assert last_job(authed.application.tb["con"], m.KIND) is None
    st = authed.get("/api/status").get_json()
    assert st["mercuryConfigured"] is False and st["mercury"] is None


def test_sync_matches_stores_customer_id_and_status(app, authed, cfg):
    _load(authed, [_client()], [_inv(number="TB-0004")])
    fake = FakeMercury(
        customers=[{"id": "cust-1", "name": "Initech Ltd", "email": "ap@initech.example"}],
        invoices=[{
            "id": "mid-1", "invoiceNumber": "INV-1", "status": "Unpaid", "amount": 637.5,
            "customerId": "cust-1", "slug": "abc", "invoiceDate": "2026-11-02", "dueDate": "2026-11-17",
        }],
    )
    app.tb["mercury_client"] = fake
    r = authed.post("/api/mercury/sync", headers=authed.h)
    assert r.status_code == 200, r.data
    body = r.get_json()
    assert body["ok"] and body["matched"] == 1 and body["updated"] == 1 and body["unmatched"] == 0
    assert body["clientsUpdated"] == 1 and body["payments"] == 0
    snap = snapshot(app.tb["con"])
    inv = next(i for i in snap["invoices"] if i["id"] == "i1")
    assert inv["mercuryId"] == "mid-1" and inv["mercuryStatus"] == "Unpaid"
    assert inv["mercurySlug"] == "abc" and inv["mercuryUrl"] == "https://app.mercury.com/pay/abc"
    assert inv["status"] == "sent" and not inv.get("payments")
    client = next(c for c in snap["clients"] if c["id"] == "c1")
    assert client["mercuryCustomerId"] == "cust-1"
    meta = next(x for x in snap["meta"] if x["id"] == "mercury")
    assert meta["lastSync"] and meta["seen"] == 1
    assert last_job(app.tb["con"], m.KIND)["ok"] == 1
    assert authed.get("/api/status").get_json()["mercuryConfigured"] is True
    assert fake.calls[0] == "list_customers" and "list_invoices" in fake.calls
    # A second sync is a no-op on the invoice (only meta.lastSync moves).
    r2 = authed.post("/api/mercury/sync", headers=authed.h).get_json()
    assert r2["ok"] and r2["updated"] == 0 and r2["clientsUpdated"] == 0


def test_sync_paid_records_payment_from_mercury_payments_list(app, authed):
    _load(authed, [_client()], [_inv(number="TB-0004")])
    fake = FakeMercury(
        customers=[{"id": "cust-1", "name": "Initech Ltd"}],
        invoices=[{"id": "mid-1", "invoiceNumber": "INV-1", "status": "Paid", "amount": 637.5,
                   "customerId": "cust-1", "updatedAt": "2026-11-21T12:00:00Z"}],
        payments={"mid-1": [{"amount": 637.5, "date": "2026-11-20", "source": "transaction"}]},
    )
    app.tb["mercury_client"] = fake
    body = authed.post("/api/mercury/sync", headers=authed.h).get_json()
    assert body["payments"] == 1 and body["updated"] == 1
    inv = next(i for i in snapshot(app.tb["con"])["invoices"] if i["id"] == "i1")
    assert inv["status"] == "paid"
    assert inv["payments"][0]["source"] == "mercury" and inv["payments"][0]["amount"] == 637.5
    assert inv["payments"][0]["date"] == "2026-11-20"
    # sent-invoice content stays locked; this write did not require revise
    assert inv["total"] == 637.5


def test_sync_cancelled_flags_and_does_not_void(app, authed):
    _load(authed, [_client()], [_inv(number="TB-0004")])
    fake = FakeMercury(
        customers=[{"id": "cust-1", "name": "Initech Ltd"}],
        invoices=[{"id": "mid-1", "invoiceNumber": "INV-1", "status": "Cancelled", "amount": 637.5,
                   "customerId": "cust-1"}],
    )
    app.tb["mercury_client"] = fake
    body = authed.post("/api/mercury/sync", headers=authed.h).get_json()
    assert body["ok"] and any("Cancelled" in i["note"] for i in body["issues"])
    inv = next(i for i in snapshot(app.tb["con"])["invoices"] if i["id"] == "i1")
    assert inv["status"] == "sent" and inv["mercuryStatus"] == "Cancelled" and not inv.get("payments")


def test_unmatched_mercury_invoice_is_not_created(app, authed):
    _load(authed, [_client(name="Acme Labs")], [_inv(number="TB-0001", total=10)])
    fake = FakeMercury(
        invoices=[{"id": "mid-x", "invoiceNumber": "INV-99", "status": "Unpaid", "amount": 999,
                   "customerId": "other", "customerName": "Someone Else"}],
        customers=[],
    )
    app.tb["mercury_client"] = fake
    body = authed.post("/api/mercury/sync", headers=authed.h).get_json()
    assert body["matched"] == 0 and body["unmatched"] == 1 and body["updated"] == 0
    assert [i["number"] for i in snapshot(app.tb["con"])["invoices"]] == ["TB-0001"]


def test_sync_requires_login(app):
    r = app.test_client().post("/api/mercury/sync")
    assert r.status_code == 401


def test_sync_reports_api_error(app, authed):
    app.tb["mercury_client"] = FakeMercury(error=m.MercuryError("Mercury rejected the API token"))
    r = authed.post("/api/mercury/sync", headers=authed.h)
    assert r.status_code == 502 and "rejected" in r.get_json()["error"]
    assert last_job(app.tb["con"], m.KIND)["ok"] == 0


def test_scheduler_tick_runs_mercury_when_due(app, authed, cfg):
    _load(authed, [_client()], [_inv(number="TB-0004")])
    fake = FakeMercury(
        customers=[{"id": "cust-1", "name": "Initech Ltd"}],
        invoices=[{"id": "mid-1", "invoiceNumber": "INV-1", "status": "Unpaid", "amount": 637.5,
                   "customerId": "cust-1"}],
    )
    app.tb["mercury_client"] = fake
    cfg.MERCURY_API_TOKEN = "secret-token:test"
    cfg.MERCURY_SYNC_MINUTES = 15
    tz = ZoneInfo("America/Los_Angeles")
    t0 = datetime(2026, 11, 25, 16, 0, tzinfo=tz)
    did = app.tb["tick"](t0)
    assert "mercury_sync" in did
    assert snapshot(app.tb["con"])["invoices"][0]["mercuryId"] == "mid-1"
    # record_job stamps wall-clock time; pin it to t0 so due() is testable.
    app.tb["con"].execute(
        "UPDATE jobs SET at=? WHERE kind=? AND jid=(SELECT MAX(jid) FROM jobs WHERE kind=?)",
        (t0.astimezone(__import__("datetime").timezone.utc).isoformat(timespec="seconds"), m.KIND, m.KIND),
    )
    # Too soon to run again.
    assert "mercury_sync" not in app.tb["tick"](t0 + timedelta(minutes=5))
    # After the interval it runs again.
    assert "mercury_sync" in app.tb["tick"](t0 + timedelta(minutes=15))


def test_scheduler_skips_mercury_without_token(app, authed):
    tz = ZoneInfo("America/Los_Angeles")
    # Before 2 AM, backup is not due; mercury is also skipped with no token.
    assert app.tb["tick"](datetime(2026, 11, 25, 1, 0, tzinfo=tz)) == []


def test_http_client_paginates_and_uses_bearer_auth():
    calls = []

    class S:
        def get(self, url, headers=None, params=None, timeout=None):
            calls.append((url, headers, params))
            start = (params or {}).get("start_after")

            class R:
                status_code = 200

                def json(self):
                    if start:
                        return {"invoices": [{"id": "b", "invoiceNumber": "2"}], "page": {}}
                    return {"invoices": [{"id": "a", "invoiceNumber": "1"}],
                            "page": {"nextPage": "a"}}
            return R()

    c = m.MercuryClient("secret-token:abc", base="https://api.mercury.com/api/v1", session=S())
    items = c.list_invoices()
    assert [i["id"] for i in items] == ["a", "b"]
    assert calls[0][1]["Authorization"] == "Bearer secret-token:abc"
    assert calls[0][0].endswith("/ar/invoices")
    assert calls[1][2]["start_after"] == "a"
    # Client has no post/put/delete methods used by sync.
    assert not hasattr(c, "create_invoice") and not hasattr(c, "create_customer")

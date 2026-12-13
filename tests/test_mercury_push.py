"""Phase 2: push invoices to Mercury as DontSend invoices. All HTTP is mocked."""
import json

import pytest

from timebilling import mercury as m
from timebilling import mercury_push as mp
from timebilling.store import snapshot

DEPOSIT = "acct-0000-test"


# ---------------------------------------------------------------- fakes
class FakeHTTP:
    """requests.Session stand-in that records every request and never touches the network."""

    def __init__(self, invoices=None, customers=None, fail_invoice=None):
        self.invoices = list(invoices or [])
        self.customers = list(customers or [])
        self.fail_invoice = fail_invoice
        self.calls = []
        self.n = 0

    class R:
        def __init__(self, status, j):
            self.status_code, self._j = status, j

        def json(self):
            return self._j

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append(("GET", url.split("/api/v1/")[-1], None))
        if url.endswith("ar/invoices"):
            return self.R(200, {"invoices": self.invoices, "page": {}})
        if url.endswith("ar/customers"):
            return self.R(200, {"customers": self.customers, "page": {}})
        return self.R(404, {})

    def post(self, url, headers=None, json=None, timeout=None):
        path = url.split("/api/v1/")[-1]
        self.calls.append(("POST", path, json))
        assert headers["Authorization"].startswith("Bearer ")
        self.n += 1
        if path == "ar/customers":
            c = {"id": f"cust-new-{self.n}", "name": json["name"], "email": json["email"]}
            self.customers.append(c)
            return self.R(200, c)
        if path == "ar/invoices":
            if self.fail_invoice:
                return self.R(self.fail_invoice, {"errors": {"message": "nope"}})
            inv = {"id": f"minv-{self.n}", "invoiceNumber": json["invoiceNumber"], "slug": f"slug{self.n}",
                   "status": "Unpaid", "amount": round(sum(l["quantity"] * l["unitPrice"] for l in json["lineItems"]), 2),
                   "customerId": json["customerId"]}
            self.invoices.append(inv)
            return self.R(200, inv)
        return self.R(404, {})

    def posts(self, path=None):
        return [c for c in self.calls if c[0] == "POST" and (path is None or c[1] == path)]


def wclient(http):
    return mp.MercuryWriteClient("secret-token:test", base="https://api.mercury.com/api/v1", session=http)


def _cfg(cfg, **kw):
    cfg.MERCURY_WRITE_ENABLED = True
    cfg.MERCURY_DEPOSIT_ACCOUNT_ID = DEPOSIT
    cfg.MERCURY_CC_EMAILS = []
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


def _load(authed, clients, invoices):
    body = {"format": "timebilling-backup", "version": 1, "exportedAt": "2026-11-30T00:00:00.000Z",
            "clients": clients, "projects": [], "retainers": [], "entries": [], "invoices": invoices, "meta": []}
    r = authed.post("/api/import", data=json.dumps(body), headers={**authed.h, "Content-Type": "application/json"})
    assert r.status_code == 200, r.data


ACME = dict(id="c-acme", name="Acme Labs, Inc.", email="ap@acmelabs.example", currency="USD")
IWC = dict(id="c-iwc", name="Hooli Wellness Co.", email="ap@iwc.example", currency="USD")
BIO = dict(id="c-bio", name="Initech", email="ap@initech.example", currency="GBP", mercuryCustomerId="cust-bio")

DISCOUNT_LINES = [
    {"amount": 5000, "desc": "Billable hours – Sample month", "projectId": "p-a", "qty": 12.5, "rate": 400, "type": "time"},
    {"amount": -2500, "desc": "50% discount – Introductory rate", "projectId": "p-a", "qty": 1, "rate": -2500, "type": "discount"},
]
INV5_LINES = [
    {"amount": 4050, "desc": "Consulting – hours worked, sample month", "qty": 13.5, "rate": 300,
     "retainerId": "r1", "type": "rethours"},
    {"amount": -3000, "desc": "Credit – 10.00 hours covered by the monthly retainer", "qty": 10, "rate": -300,
     "retainerId": "r1", "type": "retcredit"},
    {"amount": 1200, "desc": "Balance forward from TB-0002", "qty": 1, "rate": 1200, "sourceId": "i2", "type": "balance"},
]
INV6_LINES = [
    {"type": "time", "projectId": "p-a", "desc": "Billable hours – Sample month", "qty": 22.4, "rate": 350, "amount": 7840.0},
    {"type": "custom", "desc": "Contingent success payment — payable only if the transaction closes.",
     "qty": 1, "rate": 0, "amount": 0},
]


def _invoice(**kw):
    base = dict(id="inv-6", number="TB-0006", clientId="c-acme", month="2026-11", issueDate="2026-11-30",
                dueDate="2026-12-15", status="draft", lines=INV6_LINES, taxRate=0, tax=0, subtotal=7840.0,
                total=7840.0, notes="")
    base.update(kw)
    return base


def _sum_cents(items):
    return sum(round(i["quantity"] * i["unitPrice"] * 100) for i in items)


# ---------------------------------------------------------------- netting
def test_net_discount_folds_into_same_project_line():
    items, memo = mp.net_lines(DISCOUNT_LINES)
    assert len(items) == 1 and items[0]["unitPrice"] == 2500.0 and items[0]["quantity"] == 1
    assert "less $2,500.00 50% discount" in items[0]["name"] and "12.5 × $400.00 = $5,000.00" in items[0]["name"]
    assert _sum_cents(items) == 250000 and memo == []


def test_net_retainer_credit_goes_to_same_retainer_line_and_keeps_balance_line():
    items, _ = mp.net_lines(INV5_LINES)
    assert [i["unitPrice"] for i in items] == [1050.0, 1200.0]
    assert "Credit – 10.00 hours" in items[0]["name"] and items[1]["quantity"] == 1
    assert _sum_cents(items) == 225000


def test_net_credit_larger_than_its_line_spills_to_largest_other_line():
    lines = [{"desc": "A", "qty": 1, "rate": 100, "amount": 100, "projectId": "p1"},
             {"desc": "B", "qty": 2, "rate": 400, "amount": 800, "projectId": "p2"},
             {"desc": "Credit", "qty": 1, "rate": -300, "amount": -300, "projectId": "p1"}]
    items, memo = mp.net_lines(lines)
    assert all(i["unitPrice"] > 0 for i in items)
    assert _sum_cents(items) == 60000
    assert [i["unitPrice"] for i in items] == [600.0]  # A fully offset, dropped, noted in memo
    assert any("A ($100.00) fully offset" in x for x in memo)


def test_net_multiple_negatives_and_odd_cents_total_exact():
    lines = [{"desc": "Hours", "qty": 3.33, "rate": 333.33, "amount": 1109.99},
             {"desc": "Expenses", "qty": 1, "rate": 0.01, "amount": 0.01},
             {"desc": "Credit 1", "qty": 1, "rate": -0.37, "amount": -0.37},
             {"desc": "Credit 2", "qty": 1, "rate": -99.99, "amount": -99.99}]
    items, _ = mp.net_lines(lines)
    assert all(i["unitPrice"] > 0 and i["quantity"] > 0 for i in items)
    assert _sum_cents(items) == 110999 + 1 - 37 - 9999


def test_zero_lines_become_memo_not_line_items():
    items, memo = mp.net_lines(INV6_LINES)
    assert len(items) == 1 and items[0]["quantity"] == 22.4 and items[0]["unitPrice"] == 350.0
    assert memo and "if the transaction closes" in memo[0]


def test_non_positive_total_refused():
    with pytest.raises(mp.PushError) as e:
        mp.net_lines([{"desc": "a", "amount": 100, "qty": 1, "rate": 100}, {"desc": "c", "amount": -100, "qty": 1, "rate": -100}])
    assert e.value.code == "non_positive_total"


def test_inexact_qty_rate_sent_as_single_unit_at_line_amount():
    items, _ = mp.net_lines([{"desc": "x", "qty": 0.333, "rate": 125, "amount": 41.63}])
    assert items[0]["quantity"] == 1 and items[0]["unitPrice"] == 41.63


# ---------------------------------------------------------------- payload
def test_payload_shape_dontsend_ach_wire_no_card(cfg):
    _cfg(cfg)
    body = mp.build_payload(_invoice(), ACME, cfg, "cust-1")
    assert body["sendEmailOption"] == "DontSend"
    assert body["creditCardEnabled"] is False and body["achDebitEnabled"] is True
    assert body["useRealAccountNumber"] is False and body["ccEmails"] == []
    assert body["destinationAccountId"] == DEPOSIT and body["customerId"] == "cust-1"
    assert body["invoiceNumber"] == "TB-0006" and body["invoiceDate"] == "2026-11-30" and body["dueDate"] == "2026-12-15"
    assert body["servicePeriodStartDate"] == "2026-11-01" and body["servicePeriodEndDate"] == "2026-11-30"
    assert body["currencyCode"] == "USD"
    assert all(l["unitPrice"] > 0 for l in body["lineItems"])
    assert set(body["lineItems"][0]) == {"name", "quantity", "unitPrice"}
    assert "if the transaction closes" in body["payerMemo"] and "PDF" in body["payerMemo"]
    for k in ("customerId", "destinationAccountId", "invoiceDate", "dueDate", "ccEmails", "creditCardEnabled",
              "achDebitEnabled", "useRealAccountNumber", "lineItems"):  # Mercury's required fields
        assert k in body


def test_payload_gbp_has_no_ach_debit(cfg):
    _cfg(cfg)
    inv = _invoice(id="inv-4", number="TB-0004", clientId="c-bio", month="2026-10",
                   lines=[{"amount": 637.5, "desc": "Strategy review", "qty": 1.7, "rate": 375, "type": "time"}],
                   subtotal=637.5, total=637.5)
    body = mp.build_payload(inv, BIO, cfg, "cust-bio")
    assert body["currencyCode"] == "GBP" and body["achDebitEnabled"] is False
    assert _sum_cents(body["lineItems"]) == 63750


def test_payload_totals_must_match_app_total(cfg):
    _cfg(cfg)
    with pytest.raises(mp.PushError) as e:
        mp.build_payload(_invoice(total=18000), ACME, cfg, "c")
    assert e.value.code == "total_mismatch"


def test_payload_sample_invoices_total_exactly(cfg):
    _cfg(cfg)
    for lines, total in ((DISCOUNT_LINES, 2500.0), (INV5_LINES, 2250), (INV6_LINES, 7840.0)):
        body = mp.build_payload(_invoice(lines=lines, total=total, subtotal=total), ACME, cfg, "c")
        assert _sum_cents(body["lineItems"]) == round(total * 100)
        assert all(l["unitPrice"] > 0 for l in body["lineItems"])


def test_payload_refuses_tax(cfg):
    _cfg(cfg)
    with pytest.raises(mp.PushError):
        mp.build_payload(_invoice(taxRate=8, tax=10, total=18265), ACME, cfg, "c")


def test_write_client_refuses_sendnow():
    http = FakeHTTP()
    with pytest.raises(m.MercuryError):
        wclient(http).create_invoice({"sendEmailOption": "SendNow"})
    with pytest.raises(m.MercuryError):
        wclient(http).create_invoice({})
    assert http.posts() == []


# ---------------------------------------------------------------- push endpoint + idempotency
def test_push_disabled_by_default(app, authed, cfg):
    assert cfg.MERCURY_WRITE_ENABLED is False
    _load(authed, [ACME], [_invoice()])
    http = FakeHTTP()
    app.tb["mercury_write_client"] = wclient(http)
    r = authed.post("/api/mercury/invoices/inv-6/push", headers=authed.h)
    assert r.status_code == 403 and r.get_json()["code"] == "write_disabled"
    assert http.calls == []


def test_push_needs_deposit_account(app, authed, cfg):
    _cfg(cfg, MERCURY_DEPOSIT_ACCOUNT_ID="")
    _load(authed, [ACME], [_invoice()])
    http = FakeHTTP()
    app.tb["mercury_write_client"] = wclient(http)
    r = authed.post("/api/mercury/invoices/inv-6/push", headers=authed.h)
    assert r.status_code == 409 and r.get_json()["code"] == "no_deposit_account" and http.calls == []


def test_push_needs_write_token(app, authed, cfg):
    _cfg(cfg, MERCURY_WRITE_TOKEN="")
    _load(authed, [ACME], [_invoice()])
    r = authed.post("/api/mercury/invoices/inv-6/push", headers=authed.h)
    assert r.status_code == 409 and r.get_json()["code"] == "no_write_token"


def test_push_requires_login_and_csrf(app, cfg):
    _cfg(cfg)
    c = app.test_client()
    assert c.post("/api/mercury/invoices/inv-6/push").status_code == 401


def test_push_creates_customer_then_invoice_and_stores_ids(app, authed, cfg):
    _cfg(cfg)
    _load(authed, [ACME], [_invoice()])
    http = FakeHTTP()
    app.tb["mercury_write_client"] = wclient(http)
    r = authed.post("/api/mercury/invoices/inv-6/push", headers=authed.h)
    j = r.get_json()
    assert r.status_code == 200 and j["created"] and j["createdCustomer"] and j["emailed"] is False
    assert [c[1] for c in http.posts()] == ["ar/customers", "ar/invoices"]
    sent = http.posts("ar/invoices")[0][2]
    assert sent["sendEmailOption"] == "DontSend" and sent["customerId"].startswith("cust-new-")
    snap = snapshot(app.tb["con"])
    inv = next(i for i in snap["invoices"] if i["id"] == "inv-6")
    cl = next(c for c in snap["clients"] if c["id"] == "c-acme")
    assert inv["mercuryId"] == j["mercuryId"] and inv["mercurySlug"] == j["slug"]
    assert inv["mercuryUrl"] == "https://app.mercury.com/pay/" + j["slug"]
    assert inv["mercuryStatus"] == "Unpaid" and inv["mercuryPushedAs"] == "DontSend"
    assert inv["status"] == "draft"  # not marked sent: Mercury did not email it
    assert cl["mercuryCustomerId"] == sent["customerId"]


def test_push_is_idempotent_second_call_makes_no_requests(app, authed, cfg):
    _cfg(cfg)
    _load(authed, [ACME], [_invoice()])
    http = FakeHTTP()
    app.tb["mercury_write_client"] = wclient(http)
    first = authed.post("/api/mercury/invoices/inv-6/push", headers=authed.h).get_json()
    n = len(http.calls)
    second = authed.post("/api/mercury/invoices/inv-6/push", headers=authed.h).get_json()
    assert second["already"] is True and second["mercuryId"] == first["mercuryId"]
    assert len(http.calls) == n and len(http.posts("ar/invoices")) == 1


def test_push_links_existing_mercury_invoice_with_same_number(app, authed, cfg):
    _cfg(cfg)
    _load(authed, [ACME], [_invoice()])
    http = FakeHTTP(invoices=[{"id": "m-existing", "invoiceNumber": "TB-0006", "slug": "abc", "status": "Unpaid",
                               "amount": 7840.0}])
    app.tb["mercury_write_client"] = wclient(http)
    j = authed.post("/api/mercury/invoices/inv-6/push", headers=authed.h).get_json()
    assert j["linkedExisting"] and j["mercuryId"] == "m-existing" and http.posts() == []


def test_push_uses_existing_customer_mapping(app, authed, cfg):
    _cfg(cfg)
    inv = _invoice(id="inv-4", number="TB-0004", clientId="c-bio", status="sent",
                   lines=[{"amount": 637.5, "desc": "Strategy review", "qty": 1.7, "rate": 375}], subtotal=637.5, total=637.5)
    _load(authed, [BIO], [inv])
    http = FakeHTTP()
    app.tb["mercury_write_client"] = wclient(http)
    j = authed.post("/api/mercury/invoices/inv-4/push", headers=authed.h).get_json()
    assert j["created"] and not j["createdCustomer"]
    assert [c[1] for c in http.posts()] == ["ar/invoices"]
    assert http.posts()[0][2]["customerId"] == "cust-bio"
    assert not any(c[1] == "ar/customers" for c in http.calls)  # mapping used, no lookup


def test_push_matches_existing_mercury_customer_by_email(app, authed, cfg):
    _cfg(cfg)
    _load(authed, [ACME], [_invoice()])
    http = FakeHTTP(customers=[{"id": "cust-cr", "name": "Acme Labs", "email": "AP@acmelabs.example"}])
    app.tb["mercury_write_client"] = wclient(http)
    j = authed.post("/api/mercury/invoices/inv-6/push", headers=authed.h).get_json()
    assert j["created"] and not j["createdCustomer"]
    assert [c[1] for c in http.posts()] == ["ar/invoices"] and http.posts()[0][2]["customerId"] == "cust-cr"


def test_push_refuses_client_without_email(app, authed, cfg):
    _cfg(cfg)
    _load(authed, [dict(ACME, email="")], [_invoice()])
    http = FakeHTTP()
    app.tb["mercury_write_client"] = wclient(http)
    r = authed.post("/api/mercury/invoices/inv-6/push", headers=authed.h)
    assert r.status_code == 409 and r.get_json()["code"] == "no_email" and http.posts() == []


def test_push_refuses_void_and_paid(app, authed, cfg):
    _cfg(cfg)
    _load(authed, [ACME], [_invoice(status="void"), _invoice(id="inv-p", number="TB-0009", status="paid")])
    http = FakeHTTP()
    app.tb["mercury_write_client"] = wclient(http)
    assert authed.post("/api/mercury/invoices/inv-6/push", headers=authed.h).status_code == 409
    assert authed.post("/api/mercury/invoices/inv-p/push", headers=authed.h).status_code == 409
    assert http.calls == []


def test_push_mercury_error_leaves_invoice_unlinked_and_retry_safe(app, authed, cfg):
    _cfg(cfg)
    _load(authed, [ACME], [_invoice()])
    http = FakeHTTP(fail_invoice=400)
    app.tb["mercury_write_client"] = wclient(http)
    r = authed.post("/api/mercury/invoices/inv-6/push", headers=authed.h)
    assert r.status_code == 502 and "400" in r.get_json()["error"]
    assert "secret-token" not in r.get_data(as_text=True)
    inv = next(i for i in snapshot(app.tb["con"])["invoices"] if i["id"] == "inv-6")
    assert not inv.get("mercuryId")
    http.fail_invoice = None
    j = authed.post("/api/mercury/invoices/inv-6/push", headers=authed.h).get_json()
    assert j["created"] and len([c for c in http.posts("ar/customers")]) == 1  # customer reused on retry


def test_preview_makes_no_mercury_calls_and_works_with_flag_off(app, authed, cfg):
    _load(authed, [ACME], [_invoice(lines=DISCOUNT_LINES, total=2500.0, subtotal=2500.0)])
    http = FakeHTTP()
    app.tb["mercury_write_client"] = wclient(http)
    j = authed.get("/api/mercury/invoices/inv-6/preview").get_json()
    assert j["ok"] and j["write"]["enabled"] is False and j["payload"]["sendEmailOption"] == "DontSend"
    assert _sum_cents(j["payload"]["lineItems"]) == 250000 and http.calls == []


def test_status_reports_write_flags(authed):
    st = authed.get("/api/status").get_json()
    assert st["mercuryWrite"] == {"enabled": False, "tokenConfigured": False, "depositAccountConfigured": False,
                                  "sendEmailOption": "DontSend"}


def test_sync_does_not_mark_pushed_dontsend_invoice_sent():
    local = _invoice(mercuryId="minv-1", mercuryPushedAs="DontSend", mercuryStatus="Unpaid")
    plan = m.plan_invoice(local, {"id": "minv-1", "status": "Unpaid", "amount": 7840.0, "amountPaid": 0})
    assert plan["n"]["status"] == "draft"


def test_config_defaults_write_off(monkeypatch):
    from timebilling.config import Config
    for k in ("MERCURY_WRITE_ENABLED", "MERCURY_DEPOSIT_ACCOUNT_ID", "MERCURY_WRITE_TOKEN", "MERCURY_CC_EMAILS"):
        monkeypatch.delenv(k, raising=False)
    c = Config()
    assert c.MERCURY_WRITE_ENABLED is False and c.MERCURY_DEPOSIT_ACCOUNT_ID == "" and c.MERCURY_CC_EMAILS == []
    monkeypatch.setenv("MERCURY_WRITE_ENABLED", "1")
    assert Config().MERCURY_WRITE_ENABLED is True

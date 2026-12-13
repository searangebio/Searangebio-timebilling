"""Read-only Mercury Accounts Receivable sync.

Pulls customers, invoices, and invoice payments from GET /ar/* and updates
local invoice status, payments, and mercury* fields. Never creates Mercury
invoices or customers, and never calls a write endpoint.
"""
import re
from datetime import datetime, timezone
from urllib.parse import urljoin

import requests

from . import backup as bk
from . import store

DEFAULT_BASE = "https://api.mercury.com/api/v1"
PAY_URL = "https://app.mercury.com/pay/"
DEVICE = "mercury-sync"
KIND = "mercury_sync"
# Trailing legal suffixes, matched as whole words in the original name.
_SUFFIXES = frozenset({
    "ltd", "limited", "llc", "llp", "inc", "incorporated", "corp", "corporation",
    "co", "company", "plc", "gmbh", "sa", "ag", "nv", "bv", "pty", "pc",
})


class MercuryError(Exception):
    pass


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def r2(n):
    return round(float(n) * 100 + 1e-9) / 100


def num(v, default=0):
    try:
        if v is None or v == "":
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def norm_num(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def tail_digits(s):
    m = re.search(r"(\d+)\s*$", str(s or ""))
    return int(m.group(1)) if m else None


def norm_name(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def core_name(s):
    """Compact name, dropping trailing legal suffixes (Ltd, Inc, LLC, …)."""
    parts = re.findall(r"[a-z0-9]+", str(s or "").lower())
    while parts and parts[-1] in _SUFFIXES:
        parts.pop()
    return "".join(parts)


def same_client(invoice, clients_by_id, mercury):
    c = clients_by_id.get(invoice.get("clientId")) if invoice else None
    if not c:
        return False
    mid = mercury.get("customerId") or ""
    if mid and c.get("mercuryCustomerId") and c.get("mercuryCustomerId") == mid:
        return True
    name = mercury.get("customer") or ""
    if not name:
        return False
    if norm_name(c.get("name")) == norm_name(name):
        return True
    # "Initech Ltd" should match a local client named "Initech".
    return bool(core_name(c.get("name")) and core_name(c.get("name")) == core_name(name))


# ---------------------------------------------------------------- HTTP client (GET only)
class MercuryClient:
    """Read-only Mercury AR client. Every public method is a GET."""

    def __init__(self, token, base=DEFAULT_BASE, session=None, timeout=30):
        if not token:
            raise MercuryError("MERCURY_API_TOKEN is missing")
        self.token = token
        self.base = (base or DEFAULT_BASE).rstrip("/") + "/"
        self.s = session or requests.Session()
        self.timeout = timeout

    def _headers(self):
        return {"Accept": "application/json", "Authorization": "Bearer " + self.token}

    def _get(self, path, params=None):
        url = path if path.startswith("http") else urljoin(self.base, path.lstrip("/"))
        try:
            r = self.s.get(url, headers=self._headers(), params=params or {}, timeout=self.timeout)
        except requests.RequestException as e:
            raise MercuryError(f"Mercury request failed: {e}") from e
        if r.status_code == 429:
            raise MercuryError("Mercury rate-limited the request; try again shortly")
        if r.status_code == 401:
            raise MercuryError("Mercury rejected the API token")
        if r.status_code >= 400:
            raise MercuryError(f"Mercury GET {path} returned {r.status_code}")
        try:
            return r.json()
        except ValueError as e:
            raise MercuryError("Mercury returned a non-JSON body") from e

    def _pages(self, path, key):
        items, params = [], {"limit": 1000, "order": "asc"}
        while True:
            data = self._get(path, params)
            if not isinstance(data, dict):
                raise MercuryError(f"Unexpected Mercury list response for {path}")
            batch = data.get(key) or []
            items.extend(batch)
            nxt = (data.get("page") or {}).get("nextPage")
            if not nxt or not batch:
                return items
            params = {"limit": 1000, "order": "asc", "start_after": nxt}

    def list_customers(self):
        return self._pages("ar/customers", "customers")

    def list_invoices(self):
        return self._pages("ar/invoices", "invoices")

    def list_invoice_payments(self, invoice_id):
        data = self._get(f"ar/invoices/{invoice_id}/payments")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for k in ("payments", "data", "items"):
                if isinstance(data.get(k), list):
                    return data[k]
        return []


# ---------------------------------------------------------------- normalize / match / plan
def pay_url(slug, url=None):
    if url:
        return url
    return (PAY_URL + slug) if slug else ""


def _day(v):
    if not v:
        return ""
    t = str(v)
    return t[:10]


def _pick_amount(p):
    for k in ("amount", "amountApplied", "appliedAmount", "paidAmount"):
        if p.get(k) is not None and p.get(k) != "":
            return r2(num(p[k]))
    return 0


def _pick_date(p):
    for k in ("date", "appliedAt", "appliedDate", "paidAt", "createdAt"):
        if p.get(k):
            return _day(p[k])
    return ""


def payments_summary(payments):
    """Return (total, latest_date) from a Mercury payments list, or (None, None)."""
    if not payments:
        return None, None
    total = r2(sum(_pick_amount(p) for p in payments))
    dates = [d for d in (_pick_date(p) for p in payments) if d]
    return total, (max(dates) if dates else None)


def normalize_invoice(raw, customers_by_id=None):
    customers_by_id = customers_by_id or {}
    cust = raw.get("customer") if isinstance(raw.get("customer"), dict) else {}
    cid = raw.get("customerId") or cust.get("id") or ""
    cname = (raw.get("customerName") or (cust.get("name") if cust else None)
             or (customers_by_id.get(cid) or {}).get("name") or "")
    slug = raw.get("slug") or ""
    url = raw.get("payUrl") or raw.get("url") or raw.get("invoiceUrl") or pay_url(slug)
    amount_paid = raw.get("amountPaid")
    if amount_paid is None:
        amount_paid = raw.get("paidAmount")
    return {
        "id": str(raw.get("id") or ""),
        "number": str(raw.get("invoiceNumber") or raw.get("number") or "").strip(),
        "status": str(raw.get("status") or "").strip(),
        "amount": None if raw.get("amount") is None else num(raw.get("amount")),
        "amountPaid": None if amount_paid is None else num(amount_paid),
        "dueDate": _day(raw.get("dueDate")),
        "invoiceDate": _day(raw.get("invoiceDate")),
        "paidAt": _day(raw.get("paidAt") or raw.get("paidDate")),
        "updatedAt": _day(raw.get("updatedAt")),
        "url": url,
        "slug": slug,
        "customer": cname,
        "customerId": str(cid or ""),
        "currencyCode": raw.get("currencyCode") or "",
    }


def match_invoices(local_invoices, clients, mercury_invoices):
    """Port of the app's matchMercury(): Mercury ID, then number, then tail-digits+amount,
    then unique client+amount. Never invents a local invoice."""
    clients_by_id = {c["id"]: c for c in clients if c.get("id")}
    live = [i for i in local_invoices if i.get("status") != "void"]
    used = set()

    def free(inv):
        return inv["id"] not in used

    rows = []
    for m in mercury_invoices:
        inv, how = None, ""
        if m.get("id"):
            inv = next((x for x in live if free(x) and x.get("mercuryId") == m["id"]), None)
            if inv:
                how = "Mercury ID"
        if inv is None and m.get("number"):
            want = norm_num(m["number"])
            inv = next((x for x in live if free(x) and norm_num(x.get("number")) == want), None)
            if inv:
                how = "Invoice number"

        def amt_ok(x):
            return m.get("amount") is not None and abs(num(x.get("total")) - m["amount"]) < 0.01

        if inv is None and tail_digits(m.get("number")) is not None:
            cands = [x for x in live if free(x) and not x.get("mercuryId")
                     and tail_digits(x.get("number")) == tail_digits(m.get("number")) and amt_ok(x)]
            if len(cands) == 1:
                inv, how = cands[0], "Number digits + amount"
        if inv is None and m.get("amount") is not None and (m.get("customer") or m.get("customerId")):
            cands = [x for x in live if free(x) and not x.get("mercuryId")
                     and amt_ok(x) and same_client(x, clients_by_id, m)]
            if len(cands) == 1:
                inv, how = cands[0], "Client + amount"
        if inv is not None:
            used.add(inv["id"])
        rows.append({"m": m, "i": inv, "how": how})
    return rows


def plan_invoice(local, mercury, today=None):
    """Decide local field updates for one matched invoice. Does not void on Cancelled."""
    today = today or datetime.now(timezone.utc).date().isoformat()
    notes = []
    n = dict(local)
    n["mercuryId"] = mercury.get("id") or local.get("mercuryId") or ""
    n["mercuryStatus"] = mercury.get("status") or local.get("mercuryStatus") or ""
    n["mercurySyncedAt"] = now_iso()
    if mercury.get("url"):
        n["mercuryUrl"] = mercury["url"]
    if mercury.get("slug"):
        n["mercurySlug"] = mercury["slug"]
    if mercury.get("amount") is not None and abs(mercury["amount"] - num(local.get("total"))) > 0.01:
        notes.append(
            f"Amount differs: Mercury {mercury['amount']}, here {num(local.get('total'))}"
        )
    mstatus = mercury.get("status") or ""
    # An invoice this app pushed with DontSend was not emailed by Mercury, so "Unpaid" there
    # does not mean it was sent; the user marks it sent here after sending it themselves.
    held = local.get("mercuryPushedAs") == "DontSend" and mstatus == "Unpaid"
    if local.get("status") == "draft" and mstatus and mstatus not in ("Cancelled", "Draft") and not held:
        n["status"] = "sent"
        notes.append("Mark as sent")

    if mstatus == "Paid":
        if mercury.get("amountPaid") is not None:
            target = mercury["amountPaid"]
        elif mercury.get("amount") is not None:
            target = mercury["amount"]
        else:
            target = num(local.get("total"))
    else:
        target = mercury.get("amountPaid") or 0

    already = r2(sum(num(p.get("amount")) for p in (local.get("payments") or [])
                     if p.get("source") == "mercury"))
    carried = bool(local.get("carriedTo"))
    paid_here = r2(sum(num(p.get("amount")) for p in (local.get("payments") or [])))
    if local.get("status") == "paid" and not (local.get("payments") or []):
        paid_here = num(local.get("total"))
    cap = 0 if carried else r2(num(local.get("total")) - paid_here)
    add = r2(min(num(target) - already, cap))
    pay = None
    if add > 0.004:
        pay = {
            "id": _payment_id(mercury.get("id") or local.get("id"), local.get("payments") or []),
            "date": mercury.get("paidAt") or mercury.get("updatedAt") or today,
            "amount": add,
            "method": "Mercury",
            "note": "Mercury " + (mercury.get("number") or mercury.get("id") or ""),
            "source": "mercury",
            "mercuryId": mercury.get("id") or "",
        }
        n["payments"] = list(local.get("payments") or []) + [pay]
        total_paid = r2(sum(num(p.get("amount")) for p in n["payments"]))
        paid = total_paid >= num(local.get("total")) - 0.004
        n["status"] = "paid" if paid else "sent"
        n["paidDate"] = max(p.get("date") or "" for p in n["payments"]) if paid else ""
        notes.append("Record payment" + (" (paid in full)" if paid else ""))
    elif num(target) - already > 0.004 and carried:
        notes.append("Balance was carried to a later invoice here, so no payment added")

    if mstatus == "Cancelled" and _balance(n) > 0.004:
        notes.append("Cancelled in Mercury but still open here")
    if not notes:
        if (local.get("mercuryStatus") == n.get("mercuryStatus")
                and local.get("mercuryId") == n.get("mercuryId")
                and local.get("mercuryUrl") == n.get("mercuryUrl")
                and local.get("mercurySlug") == n.get("mercurySlug")):
            notes.append("Up to date")
        else:
            notes.append("Save Mercury ID and status")
    return {"n": n, "pay": pay, "notes": notes}


def _payment_id(mercury_id, existing):
    base = "p-mercury-" + (mercury_id or "x")
    have = {p.get("id") for p in existing}
    if base not in have:
        return base
    i = 2
    while f"{base}-{i}" in have:
        i += 1
    return f"{base}-{i}"


def _balance(inv):
    if inv.get("status") in ("draft", "void") or inv.get("carriedTo"):
        return 0
    pays = inv.get("payments") or []
    paid = r2(sum(num(p.get("amount")) for p in pays)) if pays else (
        num(inv.get("total")) if inv.get("status") == "paid" else 0
    )
    return max(0, r2(num(inv.get("total")) - paid))


def _changed(old, new):
    return store.dumps(old) != store.dumps(new)


def _materially_changed(old, new):
    a = {k: v for k, v in old.items() if k != "mercurySyncedAt"}
    b = {k: v for k, v in new.items() if k != "mercurySyncedAt"}
    return _changed(a, b)


# ---------------------------------------------------------------- apply
def make_client(cfg, session=None):
    token = (cfg.MERCURY_API_TOKEN or "").strip()
    if not token:
        return None
    return MercuryClient(token, base=getattr(cfg, "MERCURY_API_BASE", None) or DEFAULT_BASE,
                         session=session)


def sync_due(con, cfg, local_now=None):
    if not (getattr(cfg, "MERCURY_API_TOKEN", "") or "").strip():
        return False
    last = bk.last_job(con, KIND)
    if not last or not last.get("at"):
        return True
    try:
        at = datetime.fromisoformat(last["at"].replace("Z", "+00:00"))
    except ValueError:
        return True
    now = local_now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    at = at.astimezone(now.tzinfo)
    minutes = int(getattr(cfg, "MERCURY_SYNC_MINUTES", 15) or 15)
    return (now - at).total_seconds() >= minutes * 60


def run_sync(con, cfg, client=None, today=None, fetch_payments=True):
    """Fetch Mercury AR data and apply matches. No-op when no token and no client."""
    if client is None:
        client = make_client(cfg)
    if client is None:
        return {"ok": True, "skipped": True, "reason": "no token"}
    try:
        raw_customers = client.list_customers()
        raw_invoices = client.list_invoices()
        customers_by_id = {str(c.get("id")): c for c in raw_customers if c.get("id")}
        mercury_invoices = [normalize_invoice(r, customers_by_id) for r in raw_invoices]
        snap = store.snapshot(con)
        rows = match_invoices(snap["invoices"], snap["clients"], mercury_invoices)
        if fetch_payments:
            for row in rows:
                if not row["i"] or not row["m"].get("id"):
                    continue
                if row["m"].get("status") in ("Cancelled",):
                    continue
                try:
                    pays = client.list_invoice_payments(row["m"]["id"])
                except MercuryError:
                    pays = []
                total, paid_on = payments_summary(pays)
                if total is not None:
                    row["m"]["amountPaid"] = total
                if paid_on and not row["m"].get("paidAt"):
                    row["m"]["paidAt"] = paid_on
        result = apply_matches(con, snap, rows, today=today)
        bk.record_job(con, KIND, True, result)
        return result
    except Exception as e:
        bk.record_job(con, KIND, False, {"error": str(e)})
        if isinstance(e, MercuryError):
            return {"ok": False, "skipped": False, "error": str(e)}
        raise


def apply_matches(con, snap, rows, today=None):
    clients_by_id = {c["id"]: c for c in snap["clients"]}
    updated = payments = clients_updated = 0
    issues = []
    unmatched = []
    for row in rows:
        m, inv = row["m"], row["i"]
        if inv is None:
            unmatched.append({
                "number": m.get("number") or "",
                "id": m.get("id") or "",
                "amount": m.get("amount"),
                "status": m.get("status") or "",
                "customer": m.get("customer") or "",
            })
            continue
        plan = plan_invoice(inv, m, today=today)
        for note in plan["notes"]:
            if note.startswith("Cancelled") or note.startswith("Amount differs"):
                issues.append({
                    "localNumber": inv.get("number") or "",
                    "localId": inv["id"],
                    "mercuryNumber": m.get("number") or "",
                    "mercuryId": m.get("id") or "",
                    "note": note,
                })
        # Ignore mercurySyncedAt alone so a quiet poll does not rewrite every invoice.
        if _materially_changed(inv, plan["n"]):
            _put(con, "invoices", plan["n"])
            updated += 1
            if plan["pay"]:
                payments += 1
        cid = m.get("customerId")
        client = clients_by_id.get(inv.get("clientId"))
        if cid and client and not client.get("mercuryCustomerId"):
            nc = dict(client)
            nc["mercuryCustomerId"] = cid
            _put(con, "clients", nc)
            clients_by_id[client["id"]] = nc
            clients_updated += 1
    ts = now_iso()
    meta = next((x for x in snap["meta"] if x.get("id") == "mercury"), {"id": "mercury"})
    meta = dict(meta)
    meta.update(id="mercury", lastSync=ts, lastImport=ts, seen=sum(1 for r in rows if r["i"]),
                unmatched=len(unmatched), issues=issues)
    cur = store.get(con, "meta", "mercury")
    _put(con, "meta", meta, base=(cur["version"] if cur else 0))
    return {
        "ok": True,
        "skipped": False,
        "matched": sum(1 for r in rows if r["i"]),
        "updated": updated,
        "payments": payments,
        "clientsUpdated": clients_updated,
        "unmatched": len(unmatched),
        "unmatchedInvoices": unmatched,
        "issues": issues,
        "lastSync": ts,
    }


def _put(con, coll, data, base=None):
    rid = data["id"]
    if base is None:
        cur = store.get(con, coll, rid)
        base = cur["version"] if cur else 0
    return store.write(con, coll, rid, data, base, device=DEVICE)

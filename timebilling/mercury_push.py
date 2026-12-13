"""Phase 2: push app invoices into Mercury Accounts Receivable, never emailing them.

Mercury has no "draft" invoice state. The closest it offers is creating the invoice
with sendEmailOption="DontSend": Mercury does not email the customer, but the invoice
exists with status Unpaid and a live pay page. This module ALWAYS sends DontSend and
refuses to run unless MERCURY_WRITE_ENABLED is on and a deposit account is configured.

Writes used (and only these): POST /ar/customers (only when the client has no
mercuryCustomerId and no existing Mercury customer matches), POST /ar/invoices.
"""
import re
import threading
from urllib.parse import urljoin

import requests

from . import mercury as mr
from . import store

DEVICE = "mercury-push"
KIND = "mercury_push"
SEND_OPTION = "DontSend"          # never "SendNow"
NAME_MAX = 299
MEMO_MAX = 5000
_locks = {}
_locks_guard = threading.Lock()


class PushError(Exception):
    def __init__(self, msg, code="bad_request", status=400):
        super().__init__(msg)
        self.code, self.status = code, status


def cents(x):
    return int(round(float(x) * 100))


def money(c, cur="USD"):
    sym = {"USD": "$", "GBP": "£", "EUR": "€"}.get(cur, "")
    s = f"{abs(c) / 100:,.2f}"
    return ("-" if c < 0 else "") + (sym + s if sym else s + " " + cur)


def _fmt_qty(q):
    return ("%.2f" % float(q)).rstrip("0").rstrip(".")


def _clip(s, n):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


# ---------------------------------------------------------------- netting
def _key(line):
    for k in ("retainerId", "sourceId", "projectId"):
        if line.get(k):
            return (k, line[k])
    return None


def line_cents(line):
    if line.get("amount") is not None and line.get("amount") != "":
        return cents(line["amount"])
    return cents(mr.r2(mr.num(line.get("qty")) * mr.num(line.get("rate"))))


def net_lines(lines, cur="USD"):
    """Fold negative lines (discounts, credits) into positive lines.

    Returns (items, memo_notes). Every item has cents > 0. The cent total of the items
    always equals the cent total of the input lines. $0 lines become memo notes.
    Raises PushError when the total is not positive.
    """
    pos, neg, memo = [], [], []
    for idx, l in enumerate(lines or []):
        c = line_cents(l)
        if c > 0:
            pos.append({"src": l, "idx": idx, "orig": c, "cents": c, "less": []})
        elif c < 0:
            neg.append({"src": l, "idx": idx, "cents": -c})
        elif (l.get("desc") or "").strip():
            memo.append(_clip(l["desc"], 1000))
    total = sum(p["orig"] for p in pos) - sum(n["cents"] for n in neg)
    if total <= 0:
        raise PushError("Invoice total must be greater than zero to push to Mercury", "non_positive_total")
    for n in neg:
        left = n["cents"]
        k = _key(n["src"])
        # Same retainer/source/project first, nearest line above the credit first, then the largest lines.
        same = [p for p in pos if k and _key(p["src"]) == k]
        same.sort(key=lambda p: (p["idx"] > n["idx"], abs(p["idx"] - n["idx"])))
        rest = sorted((p for p in pos if p not in same), key=lambda p: -p["cents"])
        for p in same + rest:
            if left <= 0:
                break
            take = min(left, p["cents"])
            if take <= 0:
                continue
            p["cents"] -= take
            p["less"].append((take, n["src"].get("desc") or "Credit"))
            left -= take
    items = []
    for p in pos:
        l = p["src"]
        if p["cents"] <= 0:
            memo.append(_clip(f"{l.get('desc') or 'Line'} ({money(p['orig'], cur)}) fully offset by "
                              + "; ".join(d for _, d in p["less"]), 1000))
            continue
        desc = (l.get("desc") or "Services").strip()
        if not p["less"]:
            q, rate = mr.num(l.get("qty"), 0), mr.num(l.get("rate"), 0)
            exact = q > 0 and cents(rate) / 100 == rate and round(q * cents(rate)) == p["cents"] \
                and abs(q * cents(rate) - p["cents"]) < 1e-6
            if exact:
                items.append({"name": _clip(desc, NAME_MAX), "quantity": q, "unitPrice": cents(rate) / 100,
                              "_cents": p["cents"]})
                continue
            items.append({"name": _clip(desc, NAME_MAX), "quantity": 1, "unitPrice": p["cents"] / 100,
                          "_cents": p["cents"]})
            continue
        q, rate = mr.num(l.get("qty"), 0), mr.num(l.get("rate"), 0)
        basis = f"{_fmt_qty(q)} × {money(cents(rate), cur)} = {money(p['orig'], cur)}" if q and rate else money(p["orig"], cur)
        less = "; ".join(f"less {money(c, cur)} {d}" for c, d in p["less"])
        name = f"{desc} ({basis}; {less})"
        items.append({"name": _clip(name, NAME_MAX), "quantity": 1, "unitPrice": p["cents"] / 100,
                      "_cents": p["cents"], "_netted": True})
    got = sum(i["_cents"] for i in items)
    if got != total:  # defensive; cannot happen by construction
        raise PushError(f"Netting error: {got} != {total} cents", "netting_mismatch", 500)
    return items, memo


# ---------------------------------------------------------------- payload
def invoice_cents(inv):
    return cents(mr.num(inv.get("total")))


def build_payload(inv, client, cfg, customer_id):
    if mr.num(inv.get("tax")) or mr.num(inv.get("taxRate")):
        raise PushError("Invoices with tax are not supported for Mercury push yet", "tax_unsupported")
    cur = (client.get("currency") or "USD").upper()
    items, memo_notes = net_lines(inv.get("lines") or [], cur)
    want = invoice_cents(inv)
    got = sum(i["_cents"] for i in items)
    if got != want:
        raise PushError(f"Line items add up to {money(got, cur)} but the invoice total is {money(want, cur)}",
                        "total_mismatch")
    for i in items:  # Mercury multiplies quantity × unitPrice; must match exactly
        if round(i["quantity"] * i["unitPrice"] * 100) != i["_cents"]:
            raise PushError("Line rounding mismatch", "rounding", 500)
    memo = []
    if inv.get("notes"):
        memo.append(str(inv["notes"]).strip())
    memo.extend(memo_notes)
    memo.append("Itemized time detail is in the accompanying PDF.")
    if any(i.get("_netted") for i in items):
        memo.append("Credits and balances are applied within the line items above.")
    ach = bool(getattr(cfg, "MERCURY_ACH_DEBIT", True)) and cur == "USD"
    body = {
        "customerId": customer_id,
        "destinationAccountId": cfg.MERCURY_DEPOSIT_ACCOUNT_ID,
        "invoiceDate": inv.get("issueDate"),
        "dueDate": inv.get("dueDate"),
        "invoiceNumber": inv.get("number"),
        "lineItems": [{"name": i["name"], "quantity": i["quantity"], "unitPrice": i["unitPrice"]} for i in items],
        "ccEmails": list(getattr(cfg, "MERCURY_CC_EMAILS", []) or []),
        "creditCardEnabled": False,
        "achDebitEnabled": ach,
        "useRealAccountNumber": bool(getattr(cfg, "MERCURY_USE_REAL_ACCOUNT_NUMBER", False)),
        "currencyCode": cur,
        "sendEmailOption": SEND_OPTION,
        "payerMemo": _clip("\n".join(memo), MEMO_MAX) if memo else None,
        "internalNote": _clip(f"Pushed from searangebio-timebilling (invoice {inv.get('number')}, id {inv.get('id')}).", MEMO_MAX),
    }
    month = inv.get("month") or ""
    if re.fullmatch(r"\d{4}-\d{2}", month):
        import calendar
        y, mo = int(month[:4]), int(month[5:])
        body["servicePeriodStartDate"] = f"{month}-01"
        body["servicePeriodEndDate"] = f"{month}-{calendar.monthrange(y, mo)[1]:02d}"
    if body["payerMemo"] is None:
        body.pop("payerMemo")
    for k in ("invoiceDate", "dueDate", "invoiceNumber"):
        if not body[k]:
            raise PushError(f"Invoice is missing {k}", "missing_field")
    return body


# ---------------------------------------------------------------- HTTP (writes)
class MercuryWriteClient(mr.MercuryClient):
    """Read methods from MercuryClient plus exactly two writes. Never sends an invoice."""

    def _post(self, path, body):
        url = urljoin(self.base, path.lstrip("/"))
        try:
            r = self.s.post(url, headers={**self._headers(), "Content-Type": "application/json"},
                            json=body, timeout=self.timeout)
        except requests.RequestException as e:
            raise mr.MercuryError(f"Mercury request failed: {type(e).__name__}") from e
        if r.status_code in (401, 403):
            raise mr.MercuryError(f"Mercury refused the write ({r.status_code}): check the read-write token "
                                  "and its IP allowlist")
        if r.status_code == 429:
            raise mr.MercuryError("Mercury rate-limited the request; try again shortly")
        if r.status_code >= 400:
            detail = ""
            try:
                j = r.json()
                detail = str(j.get("errors") or j.get("message") or j)[:300] if isinstance(j, dict) else ""
            except ValueError:
                pass
            raise mr.MercuryError(f"Mercury POST {path} returned {r.status_code} {detail}".strip())
        try:
            return r.json()
        except ValueError as e:
            raise mr.MercuryError("Mercury returned a non-JSON body") from e

    def create_customer(self, name, email):
        return self._post("ar/customers", {"name": name, "email": email})

    def create_invoice(self, body):
        if body.get("sendEmailOption") != SEND_OPTION:
            raise mr.MercuryError("Refusing to create a Mercury invoice that would be emailed")
        return self._post("ar/invoices", body)


def make_write_client(cfg, session=None):
    token = (getattr(cfg, "MERCURY_WRITE_TOKEN", "") or "").strip()
    if not token:
        return None
    return MercuryWriteClient(token, base=getattr(cfg, "MERCURY_API_BASE", None) or mr.DEFAULT_BASE,
                              session=session)


def write_status(cfg, client=None):
    return {
        "enabled": bool(getattr(cfg, "MERCURY_WRITE_ENABLED", False)),
        "tokenConfigured": bool((getattr(cfg, "MERCURY_WRITE_TOKEN", "") or "").strip()) or client is not None,
        "depositAccountConfigured": bool(getattr(cfg, "MERCURY_DEPOSIT_ACCOUNT_ID", "")),
        "sendEmailOption": SEND_OPTION,
    }


# ---------------------------------------------------------------- push
def _lock_for(rid):
    with _locks_guard:
        return _locks.setdefault(rid, threading.Lock())


def _find_customer(customers, client):
    email = (client.get("email") or "").strip().lower()
    if email:
        hits = [c for c in customers if (c.get("email") or "").strip().lower() == email]
        if len(hits) == 1:
            return hits[0]
    name = mr.core_name(client.get("name"))
    if name:
        hits = [c for c in customers if mr.core_name(c.get("name")) == name]
        if len(hits) == 1:
            return hits[0]
    return None


def _link(con, inv, m_raw, how, ts):
    n = dict(inv)
    norm = mr.normalize_invoice(m_raw)
    n["mercuryId"] = norm["id"]
    n["mercuryStatus"] = norm["status"] or n.get("mercuryStatus") or ""
    if norm["slug"]:
        n["mercurySlug"] = norm["slug"]
    if norm["url"]:
        n["mercuryUrl"] = norm["url"]
    n["mercuryPushedAt"] = ts
    n["mercuryPushedAs"] = SEND_OPTION
    n["mercuryPushHow"] = how
    cur = store.get(con, "invoices", inv["id"])
    store.write(con, "invoices", inv["id"], n, cur["version"], device=DEVICE)
    return n


def push_invoice(con, cfg, invoice_id, client=None):
    """Create invoice `invoice_id` in Mercury as an un-emailed (DontSend) invoice.

    Idempotent: an invoice that already has a mercuryId is returned as-is, and an
    existing Mercury invoice with the same number is linked instead of duplicated.
    """
    from . import backup as bk
    if not getattr(cfg, "MERCURY_WRITE_ENABLED", False):
        raise PushError("Mercury push is turned off (MERCURY_WRITE_ENABLED)", "write_disabled", 403)
    if not getattr(cfg, "MERCURY_DEPOSIT_ACCOUNT_ID", ""):
        raise PushError("No Mercury deposit account is set (MERCURY_DEPOSIT_ACCOUNT_ID)", "no_deposit_account", 409)
    if client is None:
        client = make_write_client(cfg)
    if client is None:
        raise PushError("No Mercury read-write token is set (MERCURY_WRITE_TOKEN)", "no_write_token", 409)
    with _lock_for(invoice_id):
        rec = store.get(con, "invoices", invoice_id)
        if not rec or rec["deleted"] or not rec["data"]:
            raise PushError("Invoice not found", "not_found", 404)
        inv = rec["data"]
        if inv.get("mercuryId"):
            return {"ok": True, "created": False, "already": True, "mercuryId": inv["mercuryId"],
                    "slug": inv.get("mercurySlug") or "", "url": inv.get("mercuryUrl") or "",
                    "status": inv.get("mercuryStatus") or ""}
        if inv.get("status") in ("void", "paid") or inv.get("carriedTo"):
            raise PushError(f"Invoice is {inv.get('carriedTo') and 'carried forward' or inv.get('status')}; "
                            "not pushed", "bad_status", 409)
        crec = store.get(con, "clients", inv.get("clientId") or "")
        cl = crec["data"] if crec and not crec["deleted"] else None
        if not cl:
            raise PushError("Invoice has no client", "no_client", 409)
        try:
            # Recover from a lost response: link an existing Mercury invoice with this number.
            want = mr.norm_num(inv.get("number"))
            existing = next((x for x in client.list_invoices()
                             if want and mr.norm_num(x.get("invoiceNumber") or x.get("number")) == want), None)
            ts = mr.now_iso()
            if existing:
                n = _link(con, inv, existing, "existing number", ts)
                res = {"ok": True, "created": False, "linkedExisting": True, "mercuryId": n["mercuryId"],
                       "slug": n.get("mercurySlug", ""), "url": n.get("mercuryUrl", ""),
                       "status": n.get("mercuryStatus", "")}
                bk.record_job(con, KIND, True, {**res, "invoice": inv.get("number")})
                return res
            cust_id = cl.get("mercuryCustomerId") or ""
            created_customer = False
            if not cust_id:
                found = _find_customer(client.list_customers(), cl)
                if found:
                    cust_id = str(found.get("id"))
                else:
                    if not (cl.get("email") or "").strip():
                        raise PushError(f"{cl.get('name')} has no billing email; Mercury needs one to create the "
                                        "customer", "no_email", 409)
                    made = client.create_customer(cl.get("name"), cl["email"].strip())
                    cust_id = str(made.get("id") or "")
                    created_customer = True
                    if not cust_id:
                        raise mr.MercuryError("Mercury did not return a customer id")
                nc = dict(cl, mercuryCustomerId=cust_id)
                store.write(con, "clients", cl["id"], nc, crec["version"], device=DEVICE)
            body = build_payload(inv, cl, cfg, cust_id)
            made = client.create_invoice(body)
            if not (made or {}).get("id"):
                raise mr.MercuryError("Mercury did not return an invoice id")
            n = _link(con, inv, made, "created", ts)
            res = {"ok": True, "created": True, "createdCustomer": created_customer, "mercuryId": n["mercuryId"],
                   "slug": n.get("mercurySlug", ""), "url": n.get("mercuryUrl", ""),
                   "status": n.get("mercuryStatus", ""), "emailed": False}
            bk.record_job(con, KIND, True, {**res, "invoice": inv.get("number")})
            return res
        except mr.MercuryError as e:
            bk.record_job(con, KIND, False, {"invoice": inv.get("number"), "error": str(e)})
            raise PushError(str(e), "mercury_error", 502) from e

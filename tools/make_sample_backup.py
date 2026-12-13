"""Generate a synthetic backup in the app's format (no real data) for tests."""
import json, pathlib, random
random.seed(7)
clients = [{"id": f"c{i}", "name": n, "rate": r, "currency": cur, "email": f"billing@{n.split()[0].lower()}.example", "terms": 15}
           for i, (n, r, cur) in enumerate([("Acme Labs", 250, "USD"), ("Globex Bio", 300, "USD"), ("Initech Ltd", 200, "GBP"), ("Umbrella Ré Co", 0, "USD")], 1)]
projects = [{"id": f"p{i}", "clientId": c["id"], "name": f"Project {i} – advisory", "rate": None if i % 2 else 275, "billable": True, "retainerId": "r1" if i == 1 else ""} for i, c in enumerate(clients * 2, 1)]
retainers = [{"id": "r1", "clientId": "c1", "name": "Monthly retainer", "amount": 5000, "hours": 10, "startMonth": "2026-09", "active": True}]
entries = []
for i in range(60):
    p = projects[i % len(projects)]
    entries.append({"id": f"e{i}", "date": f"2026-{9 + i % 3:02d}-{1 + i % 28:02d}", "projectId": p["id"], "hours": round(random.choice([0.25, 0.5, 1, 1.5, 2.33, 3.1]), 2),
                    "notes": random.choice(["Call w/ team", "Draft memo — review", "Data analysis 📊", ""]), "billable": i % 7 != 0,
                    **({"invoiceId": "i1"} if i < 10 else {}), **({"source": "external"} if i % 5 == 0 else {})})
invoices = [
    {"id": "i1", "number": "TST-0001", "clientId": "c1", "month": "2026-09", "issueDate": "2026-10-01", "dueDate": "2026-10-16", "status": "sent",
     "lines": [{"type": "retainer", "desc": "Retainer – September", "qty": 1, "rate": 5000, "amount": 5000}], "entryIds": [f"e{i}" for i in range(10)],
     "taxRate": 0, "subtotal": 5000, "tax": 0, "total": 5000, "notes": "", "payments": [{"id": "pay1", "date": "2026-10-10", "amount": 3500, "method": "ACH"}]},
    {"id": "i2", "number": "TST-0002", "clientId": "c3", "month": "2026-10", "issueDate": "2026-11-01", "dueDate": "2026-11-16", "status": "draft",
     "lines": [{"type": "time", "projectId": "p3", "desc": "Advisory", "qty": 2.5, "rate": 200, "amount": 500}], "entryIds": [], "taxRate": 0, "subtotal": 500, "tax": 0, "total": 500, "notes": "Draft"},
]
meta = [{"id": "settings", "bizName": "Example Consulting", "email": "billing@example.com", "address": "100 Example Street\nSpringfield, ST 00000", "prefix": "TST-", "terms": 15, "rate": 225,
         "payInfo": "Pay by ACH to Example Bank, account name Example Consulting LLC, account ending 0000. (Fake sample data.)"},
        {"id": "timer", "running": False}, {"id": "backup", "lastExport": "2026-11-01T10:00:00.000Z", "lastFile": "x.json"}]
b = {"format": "timebilling-backup", "version": 1, "exportedAt": "2026-11-03T18:00:00.000Z",
     "clients": clients, "projects": projects, "retainers": retainers, "entries": entries, "invoices": invoices, "meta": meta}
p = pathlib.Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "sample-backup.json"
p.write_text(json.dumps(b, ensure_ascii=False, indent=2), encoding="utf-8")
print("wrote", p)

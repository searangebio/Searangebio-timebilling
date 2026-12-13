"""Versioned record store, change history, sent-invoice locking, import/export."""
import json
from datetime import datetime, timezone

from .db import tx, kv_get, kv_set

COLLS = ["clients", "projects", "retainers", "entries", "invoices", "meta"]
# Fields of a sent/paid invoice that define what the client received. Changing any of
# them (or deleting the invoice) requires an explicit "new revision".
LOCKED_FIELDS = ["number", "clientId", "month", "issueDate", "dueDate", "lines", "entryIds",
                 "taxRate", "subtotal", "tax", "total", "notes", "currency", "discount", "carryIn"]


class Conflict(Exception):
    def __init__(self, current):
        self.current = current


class Locked(Exception):
    def __init__(self, current, fields):
        self.current, self.fields = current, fields


class BadRequest(Exception):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def dumps(o):
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"))


def _row(r):
    if r is None:
        return None
    return {"coll": r["coll"], "id": r["id"], "version": r["version"], "deleted": bool(r["deleted"]),
            "seq": r["seq"], "updatedAt": r["updated_at"], "data": json.loads(r["data"]) if r["data"] else None}


def get(con, coll, rid):
    return _row(con.execute("SELECT * FROM records WHERE coll=? AND id=?", (coll, rid)).fetchone())


def _next_seq(con):
    s = int(kv_get(con, "seq", "0")) + 1
    kv_set(con, "seq", str(s))
    return s


def current_seq(con):
    return int(kv_get(con, "seq", "0"))


def is_locked_invoice(data):
    return bool(data) and data.get("status", "draft") not in ("draft",)


def locked_changes(old, new):
    if new is None:
        return ["(delete)"]
    return [f for f in LOCKED_FIELDS if dumps(old.get(f)) != dumps(new.get(f))]


def _history(con, coll, rid, action, version, device, before, after):
    con.execute("INSERT INTO history(at,coll,rid,action,version,device,before,after) VALUES(?,?,?,?,?,?,?,?)",
                (now(), coll, rid, action, version, device,
                 dumps(before) if before is not None else None, dumps(after) if after is not None else None))


def _check_coll(coll):
    if coll not in COLLS:
        raise BadRequest("unknown collection")


def write(con, coll, rid, data, base_version, device="", revise=False, reason=""):
    """Create/update (data != None) or delete (data is None) one record.

    base_version: the version the client last saw (0 = it believes the record is new).
    Raises Conflict if the server copy changed since, Locked for sent-invoice edits
    without revise=True.
    """
    _check_coll(coll)
    if not isinstance(rid, str) or not rid or len(rid) > 200:
        raise BadRequest("bad id")
    if data is not None:
        if not isinstance(data, dict):
            raise BadRequest("record must be an object")
        data = dict(data)
        data.pop("id", None)
        data = {"id": rid, **data}
    with tx(con):
        cur = get(con, coll, rid)
        cur_ver = cur["version"] if cur else 0
        if int(base_version or 0) != cur_ver:
            if not (cur and cur["deleted"] and data is None):  # deleting something already deleted is fine
                if not (cur and cur["data"] == data):            # identical content: no real conflict
                    raise Conflict(cur)
        old = cur["data"] if cur and not cur["deleted"] else None
        if old is not None and data is not None and dumps(old) == dumps(data):
            return cur  # no-op
        if old is None and data is None:
            return cur
        if coll == "invoices" and old is not None and is_locked_invoice(old):
            changed = locked_changes(old, data)
            if changed:
                if not revise:
                    raise Locked(cur, changed)
                n = con.execute("SELECT COUNT(*) c FROM invoice_revisions WHERE invoice_id=?", (rid,)).fetchone()["c"]
                con.execute("INSERT INTO invoice_revisions(invoice_id,revision,at,device,reason,data) VALUES(?,?,?,?,?,?)",
                            (rid, n + 1, now(), device, reason or ("deleted" if data is None else "edited after sending"), dumps(old)))
        seq, ver = _next_seq(con), cur_ver + 1
        if cur:
            con.execute("UPDATE records SET data=?, version=?, deleted=?, seq=?, updated_at=?, device=? WHERE coll=? AND id=?",
                        (dumps(data) if data is not None else None, ver, 0 if data is not None else 1, seq, now(), device, coll, rid))
        else:
            pos = con.execute("SELECT COALESCE(MAX(pos),0)+1 p FROM records WHERE coll=?", (coll,)).fetchone()["p"]
            con.execute("INSERT INTO records(coll,id,data,version,deleted,seq,pos,updated_at,device) VALUES(?,?,?,?,?,?,?,?,?)",
                        (coll, rid, dumps(data), ver, 0, seq, pos, now(), device))
        action = "delete" if data is None else ("create" if old is None else "update")
        if revise and coll == "invoices" and old is not None and is_locked_invoice(old):
            action += "+revision"
        _history(con, coll, rid, action, ver, device, old, data)
        return get(con, coll, rid)


def changes_since(con, since):
    rows = con.execute("SELECT * FROM records WHERE seq>? ORDER BY seq", (int(since),)).fetchall()
    return {"seq": current_seq(con), "records": [_row(r) for r in rows]}


def snapshot(con):
    """Live data in the app's in-memory shape (S), in original order."""
    out = {k: [] for k in COLLS}
    for r in con.execute("SELECT coll,data FROM records WHERE deleted=0 ORDER BY coll,pos"):
        if r["coll"] in out:
            out[r["coll"]].append(json.loads(r["data"]))
    return out


def export_backup(con, exported_at=None):
    """Same format as the single-file app's 'Save backup file' (tbl.data.v1 / timebilling-backup v1)."""
    s = snapshot(con)
    out = {"format": "timebilling-backup", "version": 1,
           "exportedAt": exported_at or datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")}
    out.update(s)
    return out


def parse_backup(d):
    """Python port of the app's parseBackup(): accepts a backup file, a safety copy or raw S."""
    if isinstance(d, (str, bytes)):
        try:
            d = json.loads(d)
        except ValueError:
            raise BadRequest("That file is not valid JSON.")
    if not isinstance(d, dict):
        raise BadRequest("That file is not a searangebio-timebilling backup.")
    if isinstance(d.get("data"), dict) and "clients" not in d:
        d = d["data"]
    out, found = {}, 0
    for k in COLLS:
        v = d.get(k)
        if v is None:
            out[k] = []
            continue
        if not isinstance(v, list):
            raise BadRequest(f'"{k}" in the file is not a list.')
        for i, x in enumerate(v):
            if not isinstance(x, dict) or not isinstance(x.get("id"), str) or not x["id"]:
                raise BadRequest(f'Record {i + 1} in "{k}" has no id.')
        out[k] = v
        if k != "meta":
            found += 1
    if not found:
        raise BadRequest("No clients, projects, entries or invoices were found in that file.")
    import re
    bad = sum(1 for e in out["entries"] if not (isinstance(e.get("date"), str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", e["date"])))
    if bad:
        raise BadRequest(f"{bad} time entries in the file have no valid date.")
    return {"data": out, "exportedAt": d.get("exportedAt")}


def summary(data):
    """Counts and totals used to verify imports and restore tests."""
    hours = sum(float(e.get("hours") or 0) for e in data.get("entries", []))
    total = sum(float(i.get("total") or 0) for i in data.get("invoices", []))
    c = {k: len(data.get(k, [])) for k in COLLS}
    return {"counts": c, "hours": round(hours, 2), "invoiceTotal": round(total, 2)}


def import_backup(con, raw, mode="replace", device="import"):
    """Load a backup unchanged. mode='replace' wipes live data first (kept in history);
    'merge' only adds records whose id is missing. Bypasses invoice locking on purpose:
    the backup is the source of truth during migration."""
    if mode not in ("replace", "merge"):
        raise BadRequest("mode must be replace or merge")
    p = parse_backup(raw)
    data = p["data"]
    added = 0
    with tx(con):
        if mode == "replace":
            for r in con.execute("SELECT coll,id,data,version FROM records WHERE deleted=0").fetchall():
                seq = _next_seq(con)
                con.execute("UPDATE records SET deleted=1,data=NULL,version=version+1,seq=?,updated_at=?,device=? WHERE coll=? AND id=?",
                            (seq, now(), device, r["coll"], r["id"]))
                _history(con, r["coll"], r["id"], "delete(import)", r["version"] + 1, device, json.loads(r["data"]), None)
            con.execute("UPDATE records SET pos=0 WHERE deleted=1")
        for k in COLLS:
            pos = con.execute("SELECT COALESCE(MAX(pos),0) p FROM records WHERE coll=?", (k,)).fetchone()["p"]
            for rec in data[k]:
                cur = get(con, k, rec["id"])
                if mode == "merge" and cur and not cur["deleted"]:
                    continue
                pos += 1
                seq = _next_seq(con)
                ver = (cur["version"] if cur else 0) + 1
                con.execute("INSERT INTO records(coll,id,data,version,deleted,seq,pos,updated_at,device) VALUES(?,?,?,?,0,?,?,?,?) "
                            "ON CONFLICT(coll,id) DO UPDATE SET data=excluded.data,version=excluded.version,deleted=0,seq=excluded.seq,"
                            "pos=excluded.pos,updated_at=excluded.updated_at,device=excluded.device",
                            (k, rec["id"], dumps(rec), ver, seq, pos, now(), device))
                _history(con, k, rec["id"], "import", ver, device, None, rec)
                added += 1
    return {"added": added, "file": summary(data), "live": summary(snapshot(con))}


def history(con, coll=None, rid=None, limit=200):
    q, a = "SELECT * FROM history", []
    if coll:
        q += " WHERE coll=?" + (" AND rid=?" if rid else "")
        a = [coll] + ([rid] if rid else [])
    q += " ORDER BY hid DESC LIMIT ?"
    a.append(int(limit))
    return [dict(r) for r in con.execute(q, a).fetchall()]


def revisions(con, invoice_id):
    return [dict(r, data=json.loads(r["data"])) for r in
            con.execute("SELECT * FROM invoice_revisions WHERE invoice_id=? ORDER BY revision", (invoice_id,))]

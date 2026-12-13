"""Nightly encrypted backups to Google Drive, retention, and the monthly restore test.

File format (".tbb"): b"TBB1" | 12-byte nonce | AES-256-GCM( gzip( JSON ) ), with the
header as associated data. JSON = {"manifest": {...}, "backup": <timebilling-backup v1>}.
The inner "backup" is exactly what "Save backup file" produces, so a decrypted file can be
loaded into the single-file app or re-imported here.
"""
import base64
import gzip
import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone, date

import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import store
from .db import SCHEMA

MAGIC = b"TBB1"
NAME_RE = re.compile(r"^tb-backup-(\d{4}-\d{2}-\d{2})T(\d{6})Z\.json\.gz\.tbb$")


class BackupError(Exception):
    pass


def load_key(b64):
    try:
        k = base64.b64decode(b64, validate=True)
    except Exception:
        raise BackupError("BACKUP_KEY is not valid base64")
    if len(k) != 32:
        raise BackupError("BACKUP_KEY must decode to 32 bytes (use: openssl rand -base64 32)")
    return k


def encrypt(key, payload: bytes) -> bytes:
    nonce = os.urandom(12)
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, gzip.compress(payload), MAGIC)


def decrypt(key, blob: bytes) -> bytes:
    if blob[:4] != MAGIC:
        raise BackupError("Not a searangebio-timebilling encrypted backup")
    try:
        return gzip.decompress(AESGCM(key).decrypt(blob[4:16], blob[16:], MAGIC))
    except Exception:
        raise BackupError("Backup could not be decrypted (wrong BACKUP_KEY or damaged file)")


def build_payload(con):
    b = store.export_backup(con)
    body = store.dumps(b).encode()
    manifest = {"createdAt": datetime.now(timezone.utc).isoformat(timespec="seconds"), "schemaVersion": 1,
                "seq": store.current_seq(con), "sha256": hashlib.sha256(body).hexdigest(), **store.summary(b)}
    return manifest, json.dumps({"manifest": manifest, "backup": b}, ensure_ascii=False).encode()


def file_name(at=None):
    at = at or datetime.now(timezone.utc)
    return at.strftime("tb-backup-%Y-%m-%dT%H%M%SZ.json.gz.tbb")


# ---------------------------------------------------------------- Google Drive
class DriveClient:
    """Minimal Drive v3 client using the drive.file scope (it can only see files it created)."""
    API = "https://www.googleapis.com/drive/v3"
    UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"

    def __init__(self, client_id, client_secret, refresh_token, session=None):
        self.cid, self.secret, self.refresh = client_id, client_secret, refresh_token
        self.s = session or requests.Session()
        self._tok = None

    def _token(self):
        if not self._tok:
            r = self.s.post("https://oauth2.googleapis.com/token", data={
                "client_id": self.cid, "client_secret": self.secret, "refresh_token": self.refresh,
                "grant_type": "refresh_token"}, timeout=20)
            if r.status_code != 200:
                raise BackupError("Google Drive authorization failed; reconnect Drive in /admin")
            self._tok = r.json()["access_token"]
        return self._tok

    def _req(self, method, url, **kw):
        h = kw.pop("headers", {})
        h["Authorization"] = "Bearer " + self._token()
        r = self.s.request(method, url, headers=h, timeout=60, **kw)
        if r.status_code >= 400:
            raise BackupError(f"Drive API {method} failed: HTTP {r.status_code}")
        return r

    def ensure_folder(self, name):
        q = f"name = '{name}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        f = self._req("GET", self.API + "/files", params={"q": q, "fields": "files(id,name)", "spaces": "drive"}).json()["files"]
        if f:
            return f[0]["id"]
        return self._req("POST", self.API + "/files", json={"name": name, "mimeType": "application/vnd.google-apps.folder"},
                         params={"fields": "id"}).json()["id"]

    def upload(self, folder_id, name, blob):
        meta = json.dumps({"name": name, "parents": [folder_id], "mimeType": "application/octet-stream"})
        boundary = "tb" + os.urandom(8).hex()
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
                f"--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n").encode() + blob + f"\r\n--{boundary}--".encode()
        return self._req("POST", self.UPLOAD, params={"uploadType": "multipart", "fields": "id,name,size"}, data=body,
                         headers={"Content-Type": f"multipart/related; boundary={boundary}"}).json()

    def list(self, folder_id):
        out, page = [], None
        while True:
            p = {"q": f"'{folder_id}' in parents and trashed = false", "fields": "nextPageToken,files(id,name,size)", "pageSize": 1000}
            if page:
                p["pageToken"] = page
            j = self._req("GET", self.API + "/files", params=p).json()
            out += j.get("files", [])
            page = j.get("nextPageToken")
            if not page:
                return out

    def download(self, file_id):
        return self._req("GET", f"{self.API}/files/{file_id}", params={"alt": "media"}).content

    def delete(self, file_id):
        self._req("DELETE", f"{self.API}/files/{file_id}")


# ---------------------------------------------------------------- retention
def plan_retention(names, keep_daily=30, keep_monthly=12):
    """Return the backup file names to delete. Keeps the newest file of each of the
    newest `keep_daily` days and the newest file of each of the newest `keep_monthly`
    months. Files not matching our naming pattern are never touched."""
    ours = sorted([n for n in names if NAME_RE.match(n)], reverse=True)  # newest first
    keep, days, months = set(), [], []
    for n in ours:
        d = NAME_RE.match(n).group(1)
        if d not in days:
            days.append(d)
            if len(days) <= keep_daily:
                keep.add(n)
        m = d[:7]
        if m not in months:
            months.append(m)
            if len(months) <= keep_monthly:
                keep.add(n)
    return [n for n in ours if n not in keep]


# ---------------------------------------------------------------- jobs
def record_job(con, kind, ok, detail):
    con.execute("INSERT INTO jobs(kind,at,ok,detail) VALUES(?,?,?,?)",
                (kind, datetime.now(timezone.utc).isoformat(timespec="seconds"), 1 if ok else 0, json.dumps(detail)))


def last_job(con, kind, ok_only=False):
    r = con.execute("SELECT * FROM jobs WHERE kind=?" + (" AND ok=1" if ok_only else "") + " ORDER BY jid DESC LIMIT 1", (kind,)).fetchone()
    return dict(r, detail=json.loads(r["detail"])) if r else None


def save_local_copy(data_dir, name, blob, keep=7):
    d = os.path.join(data_dir, "backups")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, name), "wb") as f:
        f.write(blob)
    for n in plan_retention(os.listdir(d), keep_daily=keep, keep_monthly=0):
        os.remove(os.path.join(d, n))


def run_backup(con, cfg, drive):
    """Encrypt the current data, upload to Drive, apply retention. Returns details."""
    try:
        key = load_key(cfg.BACKUP_KEY)
        manifest, payload = build_payload(con)
        blob = encrypt(key, payload)
        name = file_name()
        save_local_copy(cfg.DATA_DIR, name, blob)
        if drive is None:
            raise BackupError("Google Drive is not connected (open /admin and click Connect Google Drive)")
        folder = drive.ensure_folder(cfg.GDRIVE_FOLDER_NAME)
        up = drive.upload(folder, name, blob)
        files = drive.list(folder)
        doomed = set(plan_retention([f["name"] for f in files], cfg.KEEP_DAILY, cfg.KEEP_MONTHLY))
        for f in files:
            if f["name"] in doomed:
                drive.delete(f["id"])
        detail = {"name": name, "fileId": up.get("id"), "bytes": len(blob), "deleted": sorted(doomed), "manifest": manifest}
        record_job(con, "backup", True, detail)
        return detail
    except Exception as e:
        record_job(con, "backup", False, {"error": str(e)})
        raise


def validate_restored(payload: bytes):
    """Load a decrypted backup into a scratch in-memory database through the normal import
    path and check it against the manifest written at backup time."""
    doc = json.loads(payload)
    manifest, b = doc["manifest"], doc["backup"]
    problems = []
    if hashlib.sha256(store.dumps(b).encode()).hexdigest() != manifest["sha256"]:
        problems.append("checksum mismatch")
    scratch = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    scratch.row_factory = sqlite3.Row
    scratch.executescript(SCHEMA)
    store.import_backup(scratch, b, "replace", device="restore-test")
    got = store.summary(store.snapshot(scratch))
    for k in ("counts", "hours", "invoiceTotal"):
        if got[k] != manifest[k]:
            problems.append(f"{k}: backup says {manifest[k]}, restored {got[k]}")
    scratch.close()
    return {"ok": not problems, "problems": problems, "restored": got, "manifest": manifest}


def run_restore_test(con, cfg, drive):
    try:
        key = load_key(cfg.BACKUP_KEY)
        if drive is None:
            raise BackupError("Google Drive is not connected")
        folder = drive.ensure_folder(cfg.GDRIVE_FOLDER_NAME)
        files = sorted([f for f in drive.list(folder) if NAME_RE.match(f["name"])], key=lambda f: f["name"], reverse=True)
        if not files:
            raise BackupError("No backups found in Drive")
        latest = files[0]
        res = validate_restored(decrypt(key, drive.download(latest["id"])))
        res["file"] = latest["name"]
        record_job(con, "restore_test", res["ok"], res)
        return res
    except Exception as e:
        record_job(con, "restore_test", False, {"error": str(e)})
        raise


def due(con, kind, local_now, hour):
    """Nightly backup after `hour` local time once per local day; restore test once per
    calendar month (on/after the 1st, after the backup)."""
    last = last_job(con, kind, ok_only=False)
    last_ok = last_job(con, kind, ok_only=True)
    if kind == "backup":
        if local_now.hour < hour:
            return False
        stamp = local_now.date().isoformat()
        tried = last and last["at"] and _local_day(last["at"], local_now.tzinfo) == stamp
        # retry failed backups at most hourly
        if last_ok and _local_day(last_ok["at"], local_now.tzinfo) == stamp:
            return False
        if tried and not last["ok"]:
            return (local_now - datetime.fromisoformat(last["at"]).astimezone(local_now.tzinfo)).total_seconds() > 3600
        return True
    if kind == "restore_test":
        if not last_job(con, "backup", ok_only=True):
            return False
        month = local_now.strftime("%Y-%m")
        if last_ok and _local_day(last_ok["at"], local_now.tzinfo)[:7] == month:
            return False
        if last and not last["ok"]:
            return (local_now - datetime.fromisoformat(last["at"]).astimezone(local_now.tzinfo)).total_seconds() > 86400
        return local_now.hour >= hour + 1
    return False


def _local_day(iso, tz):
    return datetime.fromisoformat(iso).astimezone(tz).date().isoformat()

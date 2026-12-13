import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from timebilling import backup as bk


def load(authed, sample_text):
    authed.post("/api/import", data=sample_text, headers={**authed.h, "Content-Type": "application/json"})


def test_encrypt_roundtrip_and_wrong_key():
    k1, k2 = b"a" * 32, b"b" * 32
    blob = bk.encrypt(k1, b"hello")
    assert b"hello" not in blob and bk.decrypt(k1, blob) == b"hello"
    with pytest.raises(bk.BackupError):
        bk.decrypt(k2, blob)
    with pytest.raises(bk.BackupError):
        bk.decrypt(k1, blob[:-1] + bytes([blob[-1] ^ 1]))


def test_drive_connect_flow_stores_token(app, authed, google):
    from conftest import GOOD, do_login
    google.next_scope, google.refresh_token = "openid email https://www.googleapis.com/auth/drive.file", "rt-123"
    r = do_login(authed, google, GOOD, path="/admin/drive/connect")
    assert "Drive+connected" in r.location
    assert authed.get("/api/status").get_json()["driveConnected"]
    from timebilling.db import kv_get
    assert "rt-123" not in (kv_get(app.tb["con"], "drive_refresh") or "")  # stored encrypted


def test_backup_upload_and_restore_test(app, authed, sample_text, drive, cfg):
    app.tb["save_refresh_token"]("rt")
    load(authed, sample_text)
    r = authed.post("/api/admin/backup", headers=authed.h).get_json()
    assert r["ok"] and len(drive.files) == 1
    f = next(iter(drive.files.values()))
    assert f["parent"] == "folder-" + cfg.GDRIVE_FOLDER_NAME and bk.NAME_RE.match(f["name"])
    assert b"Acme" not in f["blob"]                                    # encrypted
    inner = json.loads(bk.decrypt(bk.load_key(cfg.BACKUP_KEY), f["blob"]))
    orig = json.loads(sample_text)
    inner["backup"]["exportedAt"] = orig["exportedAt"]
    assert inner["backup"] == orig                                     # same format as the app's backup file
    t = authed.post("/api/admin/restore-test", headers=authed.h).get_json()
    assert t["ok"] and t["restored"]["counts"]["entries"] == 60 and t["file"] == f["name"]
    st = authed.get("/api/status").get_json()
    assert st["backupOk"] and st["restoreTest"]["ok"]


def test_restore_test_detects_tampering(app, authed, sample_text, drive, cfg):
    app.tb["save_refresh_token"]("rt")
    load(authed, sample_text)
    authed.post("/api/admin/backup", headers=authed.h)
    f = next(iter(drive.files.values()))
    key = bk.load_key(cfg.BACKUP_KEY)
    doc = json.loads(bk.decrypt(key, f["blob"]))
    doc["backup"]["entries"].pop()
    f["blob"] = bk.encrypt(key, json.dumps(doc).encode())
    t = authed.post("/api/admin/restore-test", headers=authed.h).get_json()
    assert not t["ok"] and any("checksum" in p for p in t["problems"])


def test_backup_fails_loudly_without_drive(authed, sample_text, cfg):
    load(authed, sample_text)
    r = authed.post("/api/admin/backup", headers=authed.h)
    assert r.status_code == 500 and "not connected" in r.get_json()["error"]
    assert authed.get("/api/status").get_json()["backup"]["ok"] == 0


def test_retention_30_daily_12_monthly():
    names = []
    from datetime import date, timedelta
    d = date(2026, 11, 4)
    for i in range(500):
        day = d - timedelta(days=i)
        names += [day.strftime("tb-backup-%Y-%m-%dT020000Z.json.gz.tbb"), day.strftime("tb-backup-%Y-%m-%dT010000Z.json.gz.tbb")]
    names.append("someone-elses-file.pdf")
    doomed = set(bk.plan_retention(names, 30, 12))
    kept = [n for n in names if n not in doomed]
    assert "someone-elses-file.pdf" in kept
    ours = [n for n in kept if n.startswith("tb")]
    days = {n[10:20] for n in ours}
    assert len(ours) == len(days)                                     # one per day
    assert all((d - timedelta(days=i)).isoformat() in days for i in range(30))
    months = {x[:7] for x in days}
    assert len(months) == 12 and len(ours) <= 30 + 12


def test_scheduler_nightly_and_monthly(app, authed, sample_text, drive):
    app.tb["save_refresh_token"]("rt")
    load(authed, sample_text)
    tz, tick = ZoneInfo("America/Los_Angeles"), app.tb["tick"]
    assert tick(datetime(2026, 11, 5, 1, 0, tzinfo=tz)) == []                      # before 2 AM
    assert tick(datetime.now(tz).replace(hour=23)) == ["backup", "restore_test"]  # first run
    assert tick(datetime.now(tz).replace(hour=23)) == []                          # once per day / month
    assert len(drive.files) == 1


def test_drive_client_multipart(monkeypatch):
    calls = []

    class S:
        def post(self, url, data=None, timeout=None):
            class R: status_code = 200; json = staticmethod(lambda: {"access_token": "AT"})
            return R

        def request(self, method, url, headers=None, timeout=None, **kw):
            calls.append((method, url, headers, kw))

            class R:
                status_code = 200
                content = b"blob"
                json = staticmethod(lambda: {"id": "F1", "files": []})
            return R

    c = bk.DriveClient("id", "sec", "rt", session=S())
    c.upload("FOLDER", "tb-backup-2026-11-04T020000Z.json.gz.tbb", b"\x00\x01")
    m, url, h, kw = calls[0]
    assert m == "POST" and "uploadType" in kw["params"] and h["Authorization"] == "Bearer AT"
    assert b'"parents": ["FOLDER"]' in kw["data"] and h["Content-Type"].startswith("multipart/related")

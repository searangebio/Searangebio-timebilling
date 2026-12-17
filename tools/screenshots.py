"""Take the README screenshots from a throw-away local server loaded with the FAKE sample data.
Usage: .venv/bin/pip install playwright && .venv/bin/python tools/screenshots.py
Needs Chrome/Chromium (Playwright `channel="chrome"`). Touches no real accounts."""
import base64, json, os, pathlib, sys, tempfile, threading, time

for _k in list(os.environ):  # never pick up real settings/secrets from the developer's shell
    if _k.startswith(("MERCURY_", "GOOGLE_", "GDRIVE_", "ALLOWED_", "TIP_JAR")) or _k in ("SECRET_KEY", "BACKUP_KEY", "BASE_URL"):
        del os.environ[_k]
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))
from flask import session
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from conftest import FakeDrive, FIX
from timebilling import create_app, terms
from timebilling.config import Config
from timebilling.db import kv_set

OUT = ROOT / "docs" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)
PORT = 18790
B = f"http://127.0.0.1:{PORT}"
tmp = tempfile.mkdtemp()
cfg = Config(TESTING=True, DATA_DIR=tmp, DB_PATH=tmp + "/shots.sqlite3", SECRET_KEY="s" * 40, BASE_URL=B, GOOGLE_CLIENT_ID="x",
             GOOGLE_CLIENT_SECRET="y", ALLOWED_EMAILS=["you@example.com"], COOKIE_SECURE=False,
             BACKUP_KEY=base64.b64encode(os.urandom(32)).decode(), SCHEDULER=False, TIP_JAR_URL="")
app = create_app(cfg, drive_factory=lambda t: FakeDrive())

# Fake, throw-away state only: pretend Google Drive is connected and a nightly backup and restore test
# succeeded just now, so the screenshots show the normal healthy status ("Nightly backup: today").
from datetime import datetime, timezone
from timebilling import backup as bk
app.tb["save_refresh_token"]("fake-refresh-token-for-screenshots")
_now = datetime.now(timezone.utc).isoformat(timespec="seconds")
for _kind in ("backup", "restore_test"):
    app.tb["con"].execute("INSERT INTO jobs(kind,at,ok,detail) VALUES(?,?,1,?)", (_kind, _now, json.dumps({"name": "sample-backup.tbb"})))
app.tb["con"].commit()


@app.get("/__login/<accepted>")  # exists only in this throw-away server
def _login(accepted):
    if accepted == "1":
        kv_set(app.tb["con"], "terms:you@example.com", json.dumps({"version": terms.terms_version()}))
    session.update(user={"email": "you@example.com", "name": "You", "hd": ""}, exp=time.time() + 3600, csrf="tok")
    return "ok"


srv = make_server("127.0.0.1", PORT, app, threaded=True)
threading.Thread(target=srv.serve_forever, daemon=True).start()


def wait_synced(p):
    p.wait_for_function("document.getElementById('timebilling-badge') && /Synced|No server backup|Drive not/.test(document.getElementById('timebilling-badge').textContent)", timeout=15000)


with sync_playwright() as pw:
    br = pw.chromium.launch(channel="chrome", headless=True)
    # 1. terms screen (signed in, not yet accepted)
    ctx = br.new_context(viewport={"width": 1100, "height": 900}); p = ctx.new_page()
    p.goto(B + "/__login/0"); p.goto(B + "/")
    p.wait_for_selector("#agree"); p.check("#agree")
    p.screenshot(path=str(OUT / "01-terms.png")); ctx.close()
    # 2. the app, with fake data
    ctx = br.new_context(viewport={"width": 1280, "height": 860}, bypass_csp=True); p = ctx.new_page()
    p.goto(B + "/__login/1"); p.goto(B + "/"); wait_synced(p)
    p.wait_for_function("document.getElementById('bk') && document.getElementById('bk').textContent === 'Nightly backup: today'", timeout=15000)
    st = p.evaluate("fetch('/api/import',{method:'POST',headers:{'X-CSRF-Token':'tok','Content-Type':'application/json'},body:%s}).then(r=>r.status)" % json.dumps(FIX.read_text()))
    assert st == 200
    p.reload(); wait_synced(p)
    p.wait_for_function("document.getElementById('bk') && document.getElementById('bk').textContent === 'Nightly backup: today'", timeout=15000)
    for _ in range(24):
        if p.inner_text("#mlabel").strip() == "November 2026":
            break
        p.click("#mprev")
    p.click("[data-act=tab][data-t=time]"); p.wait_for_selector("text=Acme Labs"); p.wait_for_timeout(500)
    p.screenshot(path=str(OUT / "02-time.png"))
    p.click("[data-act=tab][data-t=clients]"); p.wait_for_selector("#clients-total-row"); p.wait_for_timeout(300)
    p.screenshot(path=str(OUT / "03-clients-total.png"))
    p.click("[data-act=tab][data-t=invoices]"); p.wait_for_selector("[data-act=view-invoice]")
    p.click("[data-act=view-invoice]"); p.wait_for_selector(".paper"); p.wait_for_timeout(300)
    p.screenshot(path=str(OUT / "04-invoice.png"))
    ctx.close(); br.close()
srv.shutdown()
print("saved:", *sorted(x.name for x in OUT.iterdir()))

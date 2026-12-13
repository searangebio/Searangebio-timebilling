"""Optional end-to-end check in a real browser (Chrome via Playwright), with mocked Google.
Run: .venv/bin/pip install playwright && .venv/bin/python tests_e2e/e2e_browser.py
Starts a throw-away local server; touches no real accounts."""
import base64, os, sys, tempfile, threading, time, json
for _k in list(os.environ):  # never pick up real settings/secrets from the developer's shell
    if _k.startswith(("MERCURY_", "GOOGLE_", "GDRIVE_", "ALLOWED_", "TIP_JAR")) or _k in ("SECRET_KEY", "BACKUP_KEY", "BASE_URL"):
        del os.environ[_k]
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..")); sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tests"))
from flask import session
from werkzeug.serving import make_server
from playwright.sync_api import sync_playwright
from timebilling import create_app
from timebilling.config import Config
from conftest import FakeDrive, FIX

tmp = tempfile.mkdtemp()
cfg = Config(TESTING=True, DATA_DIR=tmp, DB_PATH=tmp + "/e2e.sqlite3", SECRET_KEY="e" * 40, BASE_URL="http://127.0.0.1:18765",
             GOOGLE_CLIENT_ID="x", GOOGLE_CLIENT_SECRET="y", ALLOWED_DOMAIN="example-allowed.com", COOKIE_SECURE=False,
             BACKUP_KEY=base64.b64encode(os.urandom(32)).decode(), SCHEDULER=False)
app = create_app(cfg, drive_factory=lambda t: FakeDrive())


@app.get("/__e2e_login")  # exists only in this throw-away test server
def _login():
    from timebilling import terms as _t
    from timebilling.db import kv_set
    kv_set(app.tb["con"], "terms:owner@example-allowed.com", '{"version": "%s"}' % _t.terms_version())  # terms already accepted
    session.update(user={"email": "owner@example-allowed.com", "name": "O", "hd": "example-allowed.com"}, exp=time.time() + 3600, csrf="tok")
    return "ok"


srv = make_server("127.0.0.1", 18765, app, threaded=True)
threading.Thread(target=srv.serve_forever, daemon=True).start()
B = "http://127.0.0.1:18765"
errors = []


def device(br):
    ctx = br.new_context(bypass_csp=True)  # Playwright waits use eval; the real CSP is checked separately
    p = ctx.new_page()
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.goto(B + "/__e2e_login"); p.goto(B + "/")
    p.wait_for_function("document.getElementById('timebilling-badge') && /Synced|No server backup|Drive not/.test(document.getElementById('timebilling-badge').textContent)", timeout=15000)
    return ctx, p


def setdoc(p, coll, id, data):
    p.evaluate("([c,i,d]) => window.claude.use('db').then(db => db.collection(c).doc(i).set(d))", [coll, id, data])


with sync_playwright() as pw:
    br = pw.chromium.launch(channel="chrome", headless=True)
    ctxA, A = device(br)
    r = A.evaluate("fetch('/api/import',{method:'POST',headers:{'X-CSRF-Token':'tok','Content-Type':'application/json'},body:%s}).then(r=>r.status)" % json.dumps(FIX.read_text()))
    assert r == 200, r
    ctxB, Bp = device(br)
    Bp.click("[data-act=tab][data-t=clients]")
    Bp.wait_for_selector("text=Acme Labs"); print("B shows imported data")
    Bp.wait_for_selector("#clients-total-row")
    tot = Bp.inner_text("#clients-total-row")
    assert tot.startswith("Total"), tot
    assert "$" in tot and "£" in tot, tot  # USD + GBP unbilled kept separate
    print("clients totals row present")
    A.reload(); A.wait_for_function("document.body.innerText.includes('Acme Labs') || true")
    # A renames a client; B picks it up by polling
    setdoc(A, "clients", "c2", {**json.loads(FIX.read_text())["clients"][1], "name": "Globex Renamed"})
    Bp.wait_for_selector("text=Globex Renamed", timeout=20000); print("change propagated A -> B")
    # shared timer
    setdoc(A, "meta", "timer", {"running": True, "projectId": "p1", "notes": "", "startedAt": int(time.time() * 1000)})
    Bp.click("[data-act=tab][data-t=time]")
    Bp.wait_for_function("JSON.parse(localStorage.getItem('timebilling.cache.v1')).meta.timer.data.running === true", timeout=20000); print("timer shared A -> B")
    # offline edits on both -> conflict prompt on the second
    ctxA.set_offline(True); ctxB.set_offline(True)
    base = json.loads(FIX.read_text())["clients"][0]
    setdoc(A, "clients", "c1", {**base, "name": "Acme (A)"}); setdoc(Bp, "clients", "c1", {**base, "name": "Acme (B)"})
    A.wait_for_function("document.getElementById('timebilling-badge').textContent.includes('Offline') || window.TB.queue().length===1")
    ctxA.set_offline(False); A.evaluate("window.TB.pull()"); A.wait_for_function("window.TB.queue().length===0", timeout=15000)
    ctxB.set_offline(False); Bp.evaluate("window.TB.pull()")
    Bp.wait_for_selector("text=Changed on another device", timeout=15000); print("conflict prompt shown")
    Bp.click("text=Keep this device's version"); Bp.wait_for_function("window.TB.queue().length===0", timeout=15000)
    srvname = A.evaluate("fetch('/api/changes?since=0').then(r=>r.json()).then(j=>j.records.find(r=>r.id==='c1').data.name)")
    assert srvname == "Acme (B)", srvname; print("kept B's version after explicit choice")
    # sent invoice locking
    inv = json.loads(FIX.read_text())["invoices"][0]
    setdoc(A, "invoices", "i1", {**inv, "total": 1})
    A.wait_for_selector("text=was already sent", timeout=15000); A.click("text=Cancel the change")
    A.wait_for_function("window.TB.queue().length===0")
    assert A.evaluate("JSON.parse(localStorage.getItem('timebilling.cache.v1')).invoices.i1.data.total") == 5000; print("sent invoice lock prompt works; change reverted")
    br.close()
srv.shutdown()
print("page errors:", errors)
assert not errors
print("E2E OK")

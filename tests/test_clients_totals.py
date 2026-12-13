"""Clients tab totals row: structure in the source, and live sums against the sample fixture."""
import base64
import os
import re
import tempfile
import threading
import time
from pathlib import Path

import pytest

from timebilling import create_app
from timebilling.config import Config
from conftest import FakeDrive, FIX

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "source-v3.html"
BUILT = ROOT / "timebilling" / "static" / "index.html"


def _render_clients(text):
    m = re.search(r"function renderClients\(\) \{.*?\nfunction ", text, re.S)
    assert m, "renderClients not found"
    return m.group(0)


@pytest.mark.parametrize("path", [SRC, BUILT], ids=["source", "built"])
def test_render_clients_includes_totals_row(path):
    fn = _render_clients(path.read_text(encoding="utf-8"))
    assert 'id="clients-total-row"' in fn
    assert 'class="total"' in fn
    assert ">Total<" in fn
    # Money totals stay per-currency; do not add GBP into USD.
    assert "moneyMap(unbilledBy)" in fn
    assert "moneyMap(owedBy)" in fn
    assert 'Total</td><td class="r num hide-sm"></td><td class="r num hide-sm"></td>' in fn
    assert "fmtH(totH)" in fn
    assert "totN" in fn


def test_total_row_has_top_border():
    css = SRC.read_text(encoding="utf-8")
    assert re.search(r"tr\.total td \{[^}]*border-top:\s*1px solid var\(--ink\);", css)
    assert "border-top: 1px solid var(--ink)" in BUILT.read_text(encoding="utf-8")


COLLECT_JS = """
() => {
  const parseMoney = (text) => {
    const line = (text || '').split('\\n')[0].trim();
    const out = {};
    if (!line || line === '–' || line === '-') return out;
    const re = /(-)?(CA\\$|A\\$|£|€|\\$)\\s*([0-9,]+(?:\\.[0-9]+)?)/g;
    let m;
    while ((m = re.exec(line))) {
      const cur = {'$':'USD','£':'GBP','€':'EUR','CA$':'CAD','A$':'AUD'}[m[2]];
      const signed = parseFloat(m[3].replace(/,/g, '')) * (m[1] ? -1 : 1);
      out[cur] = Math.round(((out[cur] || 0) + signed) * 100) / 100;
    }
    return out;
  };
  const addMaps = (a, b) => {
    const out = Object.assign({}, a);
    Object.keys(b).forEach(k => { out[k] = Math.round(((out[k] || 0) + b[k]) * 100) / 100; });
    return out;
  };
  const row = document.getElementById('clients-total-row');
  const table = document.querySelector('.tablewrap table');
  const data = [...table.querySelectorAll('tbody tr:not(.total)')].map(tr => {
    const td = tr.children;
    return {
      name: td[0].innerText.split('\\n')[0].trim(),
      rate: td[1].innerText.trim(),
      terms: td[2].innerText.trim(),
      projects: Number(td[3].innerText.trim() || 0),
      hours: parseFloat(td[4].innerText.trim() || 0),
      unbilled: parseMoney(td[5].innerText),
      unbilledHours: (td[5].innerText.match(/([0-9.]+)\\s*h/) || [0, 0])[1] * 1,
      owed: parseMoney(td[6].innerText)
    };
  });
  const tot = row ? [...row.children].map(td => td.innerText.trim()) : null;
  const summed = data.reduce((acc, r) => ({
    projects: acc.projects + r.projects,
    hours: Math.round((acc.hours + r.hours) * 100) / 100,
    unbilled: addMaps(acc.unbilled, r.unbilled),
    unbilledHours: Math.round((acc.unbilledHours + r.unbilledHours) * 100) / 100,
    owed: addMaps(acc.owed, r.owed)
  }), {projects: 0, hours: 0, unbilled: {}, unbilledHours: 0, owed: {}});
  return {
    month: document.getElementById('mlabel').textContent.trim(),
    label: tot && tot[0],
    rate: tot && tot[1],
    terms: tot && tot[2],
    projects: tot && Number(tot[3]),
    hours: tot && parseFloat(tot[4]),
    unbilledText: tot && tot[5].split('\\n')[0],
    unbilled: tot && parseMoney(tot[5]),
    unbilledHours: tot && ((tot[5].match(/([0-9.]+)\\s*h/) || [0, 0])[1] * 1),
    owedText: tot && tot[6].split('\\n')[0],
    owed: tot && parseMoney(tot[6]),
    actions: tot && tot[7],
    summed,
    currenciesUnbilled: Object.keys((tot && parseMoney(tot[5])) || {}),
    dataCount: data.length,
    hasTopBorder: row ? getComputedStyle(row.querySelector('td')).borderTopWidth : null,
    fontWeight: row ? getComputedStyle(row.querySelector('td')).fontWeight : null
  };
}
"""


def _start_app(tmp):
    cfg = Config(
        TESTING=True,
        DATA_DIR=str(tmp),
        DB_PATH=str(tmp / "totals.sqlite3"),
        SECRET_KEY="e" * 40,
        BASE_URL="http://127.0.0.1:18771",
        GOOGLE_CLIENT_ID="x",
        GOOGLE_CLIENT_SECRET="y",
        ALLOWED_DOMAIN="example-allowed.com",
        COOKIE_SECURE=False,
        BACKUP_KEY=base64.b64encode(os.urandom(32)).decode(),
        SCHEDULER=False,
    )
    app = create_app(cfg, drive_factory=lambda t: FakeDrive())

    @app.get("/__e2e_login")
    def _login():
        from flask import session
        from timebilling import terms as _t
        from timebilling.db import kv_set
        kv_set(app.tb["con"], "terms:owner@example-allowed.com", '{"version": "%s"}' % _t.terms_version())  # terms already accepted
        session.update(
            user={"email": "owner@example-allowed.com", "name": "O", "hd": "example-allowed.com"},
            exp=time.time() + 3600,
            csrf="tok",
        )
        return "ok"

    from werkzeug.serving import make_server
    srv = make_server("127.0.0.1", 18771, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_clients_tab_totals_match_rows_and_keep_currencies_separate():
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright
    import json

    tmp = Path(tempfile.mkdtemp())
    srv = _start_app(tmp)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, bypass_csp=True)
            page = ctx.new_page()
            page.goto("http://127.0.0.1:18771/__e2e_login")
            page.goto("http://127.0.0.1:18771/")
            page.wait_for_function(
                "document.getElementById('timebilling-badge') && /Synced|No server backup|Drive not/.test(document.getElementById('timebilling-badge').textContent)",
                timeout=15000,
            )
            status = page.evaluate(
                "fetch('/api/import',{method:'POST',headers:{'X-CSRF-Token':'tok','Content-Type':'application/json'},body:%s}).then(r=>r.status)"
                % json.dumps(FIX.read_text())
            )
            assert status == 200, status
            page.reload()
            page.wait_for_function(
                "document.getElementById('timebilling-badge') && /Synced|No server backup|Drive not/.test(document.getElementById('timebilling-badge').textContent)",
                timeout=15000,
            )
            page.click("[data-act=tab][data-t=clients]")
            page.wait_for_selector("text=Acme Labs")
            page.wait_for_selector("#clients-total-row")
            # Month nav is in the chrome (setMonth is inside an IIFE, not global).
            for _ in range(24):
                if page.inner_text("#mlabel").strip() == "November 2026":
                    break
                page.click("#mprev")
            else:
                raise AssertionError("did not reach November 2026, at " + page.inner_text("#mlabel"))
            page.wait_for_selector("#clients-total-row")
            info = page.evaluate(COLLECT_JS)

            assert info["label"] == "Total"
            assert info["rate"] == ""
            assert info["terms"] == ""
            assert info["actions"] == ""
            assert info["dataCount"] == 4
            assert info["projects"] == info["summed"]["projects"] == 8
            assert info["hours"] == info["summed"]["hours"]
            assert info["hours"] > 0
            assert info["unbilled"] == info["summed"]["unbilled"]
            assert info["owed"] == info["summed"]["owed"]
            assert info["unbilledHours"] == info["summed"]["unbilledHours"]
            # Sample fixture has USD and GBP clients; totals must list both, not one combined figure.
            assert "USD" in info["currenciesUnbilled"]
            assert "GBP" in info["currenciesUnbilled"]
            assert "+" in info["unbilledText"]
            assert "$" in info["unbilledText"] and "£" in info["unbilledText"]
            assert float(info["fontWeight"]) >= 600
            assert float(info["hasTopBorder"].replace("px", "")) >= 1

            # Changing the month changes the hours total (fixture has no December time).
            nov_hours = info["hours"]
            page.click("#mnext")
            page.wait_for_function("document.getElementById('mlabel').textContent.includes('December 2026')")
            page.wait_for_selector("#clients-total-row")
            dec = page.evaluate(COLLECT_JS)
            assert dec["hours"] == 0
            assert dec["hours"] != nov_hours
            assert dec["unbilled"] == dec["summed"]["unbilled"]
            assert dec["owed"] == dec["summed"]["owed"]
            browser.close()
    finally:
        srv.shutdown()

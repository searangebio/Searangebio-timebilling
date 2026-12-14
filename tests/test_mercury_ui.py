"""Mercury UI in the main app is gated by the server flag window.TB_CONFIG.mercury (MERCURY_ON)."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCES = [ROOT / "frontend" / "source-v3.html", ROOT / "timebilling" / "static" / "index.html"]


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_mercury_ui_is_gated_on_server_flag(path):
    src = path.read_text(encoding="utf-8")
    assert "const MERCURY_ON = !!CFG.mercury;" in src
    # reconciliation panel on the Invoices tab
    recon = src[src.index("function mercuryReconHtml()"):]
    assert recon.split("\n")[1].strip() == "if (!MERCURY_ON) return '';"
    # per-invoice Mercury panel
    panel = src[src.index("function mercuryPanel(i)"):]
    assert panel.split("\n")[1].strip() == "if (!MERCURY_ON) return '';"
    # Mercury badges on invoice rows
    assert "const mPill = i => MERCURY_ON && inMercury(i)" in src
    # Settings buttons
    assert "(MERCURY_ON ? '<button class=\"btn\" data-act=\"mercury-sync\">Sync from Mercury</button>" in src


def test_server_flag_follows_mercury_token(app, authed, monkeypatch):
    monkeypatch.setattr(app.tb["cfg"], "MERCURY_API_TOKEN", "")
    monkeypatch.setattr(app.tb["cfg"], "MERCURY_WRITE_ENABLED", False)
    app.tb["mercury_client"] = None
    app.tb["mercury_write_client"] = None
    assert '"mercury": false' in authed.get("/").get_data(as_text=True)
    monkeypatch.setattr(app.tb["cfg"], "MERCURY_API_TOKEN", "t")
    assert '"mercury": true' in authed.get("/").get_data(as_text=True)

"""Public pages: formatted terms, favicon, admin without Mercury, sample data field names."""
import json

import pytest

from conftest import FIX


@pytest.fixture
def client_anon(app):
    return app.test_client()


def test_terms_md_url_serves_formatted_html(client_anon):
    r = client_anon.get("/terms.md")
    assert r.status_code == 200 and r.mimetype == "text/html"
    html = r.get_data(as_text=True)
    assert "<h2>" in html and "<b>Terms version:</b>" in html and "**" not in html and "## " not in html
    assert "draft" not in html.lower()
    raw = client_anon.get("/terms.md?raw=1")
    assert raw.mimetype == "text/markdown" and raw.get_data(as_text=True).lstrip().startswith("# searangebio-timebilling")


def test_favicon_and_icon_exist(client_anon):
    r = client_anon.get("/favicon.ico")
    assert r.status_code == 200 and len(r.get_data()) > 100
    assert client_anon.get("/static/icon.svg").status_code == 200
    assert b"/favicon.ico" in client_anon.get("/login").get_data()


def test_admin_hides_mercury_unless_configured(authed):
    html = authed.get("/admin").get_data(as_text=True)
    assert "Mercury" not in html and "<!--MERCURY-->" not in html
    authed.application.tb["cfg"].MERCURY_API_TOKEN = "t"
    html = authed.get("/admin").get_data(as_text=True)
    assert "Sync from Mercury" in html


def test_no_leftover_wording(authed):
    assert "single-file" not in authed.get("/admin").get_data(as_text=True)
    page = authed.get("/").get_data(as_text=True)
    assert "shared database" not in page and "edit access" not in page
    assert 'id="tb-badge-slot"' in page and 'rel="icon"' in page


def test_sample_retainer_uses_fee_field():
    d = json.loads(FIX.read_text())
    assert d["retainers"][0]["fee"] == 5000 and "amount" not in d["retainers"][0]

"""Click-through terms: must accept before using the app; acceptance is stored with a timestamp and version."""
import json
import re

from timebilling import terms as terms_mod
from timebilling.db import kv_get

from conftest import GOOD, accept_terms, do_login


def test_terms_file_has_draft_banner_filled_details_and_version():
    text = terms_mod.load_terms()
    assert text.lstrip().startswith("> **Draft, have counsel review before publishing.**")
    for detail in ("4444 Enterprises, LLC (dba Sea Range Bio)", "jason@searangebio.com", "State of California", "searangebio-timebilling"):
        assert detail in text, detail
    assert "[" not in text and "]" not in text
    assert terms_mod.terms_version(text) != "unversioned"
    low = text.lower()
    for needle in ("as is", "not legal, tax, or accounting advice", "backups", "mercury, google, or fly.io",
                   "limitation of liability", "voluntary gift", "non-refundable"):
        assert needle in low, needle
    assert "attorney" not in low and "lawyer" not in low.replace("has not been reviewed by a lawyer", "")


def test_signed_in_user_is_sent_to_terms_before_anything_else(signed_in_no_terms):
    c = signed_in_no_terms
    r = c.get("/")
    assert r.status_code == 302 and r.location.endswith("/terms")
    assert c.get("/admin").location.endswith("/terms")
    r = c.get("/api/changes")
    assert r.status_code == 403 and r.get_json()["error"] == "terms_required"
    me = c.get("/api/me").get_json()
    assert me["termsAccepted"] is False and me["terms"] is None


def test_terms_screen_has_checkbox_continue_and_link(signed_in_no_terms):
    html = signed_in_no_terms.get("/terms").get_data(as_text=True)
    assert 'type="checkbox"' in html and 'name="agree"' in html
    assert ">Continue<" in html and "disabled" in html
    assert "/terms.md" in html and "Draft, have counsel review before publishing." in html
    assert signed_in_no_terms.get("/terms.md").status_code == 200


def test_continue_without_ticking_box_is_refused(signed_in_no_terms):
    c = signed_in_no_terms
    csrf = c.get("/api/me").get_json()["csrf"]
    r = c.post("/terms", data={"csrf": csrf})
    assert r.status_code == 302 and "/terms" in r.location
    assert c.get("/api/changes").status_code == 403


def test_accept_requires_csrf(signed_in_no_terms):
    r = signed_in_no_terms.post("/terms", data={"agree": "on"})
    assert r.status_code == 403
    assert signed_in_no_terms.get("/api/me").get_json()["termsAccepted"] is False


def test_accepting_stores_timestamp_and_version_and_unlocks_app(app, signed_in_no_terms):
    c = signed_in_no_terms
    accept_terms(c)
    assert c.get("/").status_code == 200
    assert c.get("/api/changes").status_code == 200
    rec = json.loads(kv_get(app.tb["con"], "terms:" + GOOD["email"]))
    assert rec["version"] == terms_mod.terms_version()
    assert re.match(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", rec["acceptedAt"])
    assert c.get("/api/me").get_json()["termsAccepted"] is True


def test_acceptance_survives_new_sign_in(app, google, signed_in_no_terms):
    accept_terms(signed_in_no_terms)
    c2 = app.test_client()
    do_login(c2, google, GOOD)
    assert c2.get("/").status_code == 200


def test_new_terms_version_reprompts(app, authed, monkeypatch):
    assert authed.get("/").status_code == 200
    monkeypatch.setattr(terms_mod, "terms_version", lambda text=None: "2099-new")
    r = authed.get("/")
    assert r.status_code == 302 and r.location.endswith("/terms")
    assert authed.get("/api/changes").status_code == 403
    assert authed.get("/api/me").get_json()["termsAccepted"] is False
    accept_terms(authed)
    assert authed.get("/").status_code == 200
    assert authed.get("/api/changes").status_code == 200


def test_terms_html_is_escaped():
    out = terms_mod.render_html("# Hi <script>alert(1)</script>\n\n- a & b\n")
    assert "<script>" not in out and "&lt;script&gt;" in out

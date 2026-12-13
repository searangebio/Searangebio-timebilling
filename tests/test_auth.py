from urllib.parse import parse_qs, urlparse

from conftest import GOOD, do_login


def test_allowed_account_signs_in(authed):
    assert authed.get("/api/me").status_code == 200
    assert authed.get("/").status_code == 200


def test_unauthenticated_blocked(app):
    c = app.test_client()
    assert c.get("/api/changes").status_code == 401
    assert c.get("/api/export").status_code == 401
    assert c.get("/").status_code == 302
    assert c.get("/admin").status_code == 302


import pytest


@pytest.mark.parametrize("claims", [
    {**GOOD, "email": "someone@gmail.com", "hd": None},                 # other domain
    {**GOOD, "email_verified": False},                                  # unverified
    {**GOOD, "hd": None},                                               # consumer account using the domain address
    {**GOOD, "email": "owner@evil-example-allowed.com", "hd": "evil-example-allowed.com"},
    {**GOOD, "email": "owner@example-allowed.com.evil.io", "hd": "example-allowed.com"},
    {**GOOD, "aud": "someone-elses-client"},                            # token for another app
    {**GOOD, "iss": "https://evil.example"},                            # wrong issuer
    {**GOOD, "exp": 1000},                                              # expired
])
def test_rejects_non_allowed(app, google, claims):
    c = app.test_client()
    r = do_login(c, google, claims)
    assert "/login" in r.location
    assert c.get("/api/me").status_code == 401


def test_explicit_email_allowlist(app, google, cfg):
    cfg.ALLOWED_DOMAIN, cfg.ALLOWED_EMAILS = "", ["solo@example-allowed.com"]
    c = app.test_client()
    assert "/login" in do_login(c, google, GOOD).location
    r = do_login(c, google, {**GOOD, "email": "Solo@example-allowed.com"})
    assert r.location.endswith("/") and c.get("/api/me").status_code == 200


def test_bad_state_and_nonce(app, google):
    c = app.test_client()
    r = c.get("/auth/google")
    q = parse_qs(urlparse(r.location).query)
    google.codes["c1"] = {"nonce": q["nonce"][0], "challenge": q["code_challenge"][0]}
    google.next_claims = GOOD
    assert "/login" in c.get("/auth/callback?state=WRONG&code=c1").location
    # state was consumed; replay with the right state also fails now
    assert "/login" in c.get(f"/auth/callback?state={q['state'][0]}&code=c1").location
    # nonce mismatch
    c2 = app.test_client()
    r = c2.get("/auth/google")
    q = parse_qs(urlparse(r.location).query)
    google.codes["c2"] = {"nonce": "other-nonce", "challenge": q["code_challenge"][0]}
    assert "/login" in c2.get(f"/auth/callback?state={q['state'][0]}&code=c2").location
    assert c2.get("/api/me").status_code == 401


def test_csrf_required_for_writes(authed):
    r = authed.put("/api/records/clients/c1", json={"data": {"name": "X"}, "baseVersion": 0})
    assert r.status_code == 403
    r = authed.put("/api/records/clients/c1", json={"data": {"name": "X"}, "baseVersion": 0}, headers=authed.h)
    assert r.status_code == 200


def test_allowlist_rechecked_each_request(authed, cfg):
    cfg.ALLOWED_DOMAIN = "other.com"
    assert authed.get("/api/me").status_code == 401


def test_rate_limit(app, google):
    c = app.test_client()
    for _ in range(10):
        do_login(c, google, {**GOOD, "email_verified": False})
    assert c.get("/auth/google").status_code == 429


def test_session_cookie_flags(cfg, google, drive):
    from timebilling import create_app
    cfg.COOKIE_SECURE = True
    a = create_app(cfg)
    assert a.config["SESSION_COOKIE_SECURE"] and a.config["SESSION_COOKIE_HTTPONLY"]
    assert a.config["SESSION_COOKIE_SAMESITE"] == "Lax" and a.config["SESSION_COOKIE_NAME"].startswith("__Host-")


def test_security_headers(app):
    r = app.test_client().get("/login")
    assert r.headers["X-Frame-Options"] == "DENY" and "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]

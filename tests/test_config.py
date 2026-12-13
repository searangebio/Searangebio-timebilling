from timebilling.config import Config


def test_allowed_emails_come_from_env(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", "A@Example.com, b@example.com")
    c = Config()
    assert c.ALLOWED_EMAILS == ["a@example.com", "b@example.com"]


def test_no_hardcoded_allowlist_or_domain(monkeypatch):
    for k in ("ALLOWED_EMAILS", "ALLOWED_DOMAIN"):
        monkeypatch.delenv(k, raising=False)
    c = Config()
    assert c.ALLOWED_EMAILS == [] and c.ALLOWED_DOMAIN == ""
    assert any("ALLOWED_EMAILS" in p for p in c.problems())


def test_mercury_off_by_default(monkeypatch):
    for k in ("MERCURY_API_TOKEN", "MERCURY_WRITE_TOKEN", "MERCURY_WRITE_ENABLED"):
        monkeypatch.delenv(k, raising=False)
    c = Config()
    assert c.mercury_enabled is False and c.MERCURY_WRITE_ENABLED is False
    monkeypatch.setenv("MERCURY_API_TOKEN", "x")
    assert Config().mercury_enabled is True


def test_ui_exposes_mercury_flag_only_when_enabled(app, authed):
    assert '"mercury": false' in authed.get("/").get_data(as_text=True)
    app.tb["cfg"].MERCURY_API_TOKEN = "t"
    assert '"mercury": true' in authed.get("/").get_data(as_text=True)


def test_external_billing_marker_is_neutral():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    src = (root / "frontend" / "source-v3.html").read_text(encoding="utf-8")
    assert "const EXTERNAL = 'external'" in src and "Billed elsewhere" in src
    import json
    fx = json.loads((root / "tests" / "fixtures" / "sample-backup.json").read_text(encoding="utf-8"))
    assert all(e.get("source") in (None, "external") for e in fx["entries"])

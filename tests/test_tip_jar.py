"""The 'Support this project' link is driven by TIP_JAR_URL and hidden when unset."""
import re

from timebilling.config import Config


def _config_of(html):
    m = re.search(r"window\.TB_CONFIG=(\{.*?\});</script>", html)
    assert m, "TB_CONFIG not injected"
    import json
    return json.loads(m.group(1))


def test_config_empty_by_default(monkeypatch):
    monkeypatch.delenv("TIP_JAR_URL", raising=False)
    assert Config().TIP_JAR_URL == ""


def test_only_https_urls_accepted(monkeypatch):
    for bad in ("javascript:alert(1)", "http://insecure.example/tip", "ftp://x", '"><script>', "https://a b"):
        monkeypatch.setenv("TIP_JAR_URL", bad)
        assert Config().TIP_JAR_URL == "", bad
    monkeypatch.setenv("TIP_JAR_URL", "https://tips.example/me")
    assert Config().TIP_JAR_URL == "https://tips.example/me"


def test_hidden_when_unset(authed):
    html = authed.get("/").get_data(as_text=True)
    assert _config_of(html)["tipJarUrl"] == ""
    assert "tips.example" not in html


def test_shown_when_set(app, authed):
    app.tb["cfg"].TIP_JAR_URL = "https://tips.example/me"
    html = authed.get("/").get_data(as_text=True)
    assert _config_of(html)["tipJarUrl"] == "https://tips.example/me"


def test_frontend_only_renders_link_when_url_present():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "frontend" / "source-v3.html").read_text(encoding="utf-8")
    assert "(TIP_URL ? '<a id=\"tip-link\"" in src          # footer link is conditional
    assert "(TIP_URL ? '<div class=\"panel\">" in src        # Settings note is conditional
    assert "Support this project" in src

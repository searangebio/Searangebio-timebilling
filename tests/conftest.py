import base64, json, os, pathlib, time
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from timebilling import create_app
from timebilling.auth import GoogleOIDC
from timebilling.config import Config

FIX = pathlib.Path(__file__).parent / "fixtures" / "sample-backup.json"
CLIENT_ID = "test-client.apps.googleusercontent.com"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeResp:
    def __init__(self, status, j=None, content=b""):
        self.status_code, self._j, self.content = status, j, content

    def json(self):
        return self._j


class FakeJWKS:
    def get_signing_key_from_jwt(self, tok):
        class K: key = KEY.public_key()
        return K


class FakeGoogle:
    """Plays Google's token endpoint. `next_claims` is what the next ID token will say."""

    def __init__(self):
        self.next_claims, self.next_scope, self.refresh_token, self.codes = {}, "openid email profile", None, {}

    def issue(self, nonce, claims):
        base = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "sub": "123", "iat": int(time.time()),
                "exp": int(time.time()) + 600, "nonce": nonce}
        base.update(claims)
        return jwt.encode(base, KEY, algorithm="RS256")

    def post(self, url, data=None, timeout=None):
        code = data["code"]
        info = self.codes.get(code)
        if not info or data.get("code_verifier") is None:
            return FakeResp(400, {"error": "invalid_grant"})
        # PKCE check like Google does
        import hashlib
        ch = base64.urlsafe_b64encode(hashlib.sha256(data["code_verifier"].encode()).digest()).rstrip(b"=").decode()
        if ch != info["challenge"]:
            return FakeResp(400, {"error": "invalid_grant"})
        out = {"access_token": "at", "id_token": self.issue(info["nonce"], self.next_claims), "scope": self.next_scope}
        if self.refresh_token:
            out["refresh_token"] = self.refresh_token
        return FakeResp(200, out)


class FakeDrive:
    def __init__(self):
        self.files, self.folders, self.n = {}, {}, 0

    def ensure_folder(self, name):
        return self.folders.setdefault(name, "folder-" + name)

    def upload(self, folder, name, blob):
        self.n += 1
        fid = f"f{self.n}"
        self.files[fid] = {"id": fid, "name": name, "parent": folder, "blob": blob}
        return {"id": fid, "name": name}

    def list(self, folder):
        return [{"id": f["id"], "name": f["name"]} for f in self.files.values() if f["parent"] == folder]

    def download(self, fid):
        return self.files[fid]["blob"]

    def delete(self, fid):
        del self.files[fid]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Tests must never pick up real settings from the developer's environment."""
    for k in list(os.environ):
        if k.startswith(("MERCURY_", "GOOGLE_", "GDRIVE_", "ALLOWED_", "TIP_JAR")) or k in ("SECRET_KEY", "BACKUP_KEY", "BASE_URL"):
            monkeypatch.delenv(k, raising=False)


@pytest.fixture
def google():
    return FakeGoogle()


@pytest.fixture
def drive():
    return FakeDrive()


@pytest.fixture
def cfg(tmp_path):
    return Config(TESTING=True, DATA_DIR=str(tmp_path), DB_PATH=str(tmp_path / "t.sqlite3"), SECRET_KEY="x" * 40,
                  BASE_URL="https://billing.example.test", GOOGLE_CLIENT_ID=CLIENT_ID, GOOGLE_CLIENT_SECRET="sec",
                  ALLOWED_EMAILS=[], ALLOWED_DOMAIN="example-allowed.com", COOKIE_SECURE=False,
                  BACKUP_KEY=base64.b64encode(os.urandom(32)).decode(), SCHEDULER=False)


@pytest.fixture
def app(cfg, google, drive):
    o = GoogleOIDC(CLIENT_ID, "sec", cfg.BASE_URL + "/auth/callback")
    o.http_post, o.jwks_client = google.post, FakeJWKS()
    a = create_app(cfg, oidc=o, drive_factory=lambda tok: drive)
    a.testing = True
    return a


def do_login(client, google, claims, path="/auth/google"):
    r = client.get(path)
    assert r.status_code == 302, r.data
    q = parse_qs(urlparse(r.location).query)
    assert q["code_challenge_method"] == ["S256"] and q["state"][0] and q["nonce"][0]
    code = "code-" + q["state"][0][:8]
    google.codes[code] = {"nonce": q["nonce"][0], "challenge": q["code_challenge"][0]}
    google.next_claims = claims
    return client.get(f"/auth/callback?state={q['state'][0]}&code={code}")


GOOD = {"email": "owner@example-allowed.com", "email_verified": True, "hd": "example-allowed.com", "name": "Owner"}


def accept_terms(c):
    """Click through the terms screen like a user would (checkbox ticked, Continue pressed)."""
    me = c.get("/api/me").get_json()
    r = c.post("/terms", data={"agree": "on", "csrf": me["csrf"]})
    assert r.status_code == 302 and r.location.endswith("/"), r.data
    return me


@pytest.fixture
def signed_in_no_terms(app, google):
    """Signed in but has not accepted the terms yet."""
    c = app.test_client()
    r = do_login(c, google, GOOD)
    assert r.status_code == 302 and r.location.endswith("/"), r.location
    return c


@pytest.fixture
def authed(app, google):
    c = app.test_client()
    r = do_login(c, google, GOOD)
    assert r.status_code == 302 and r.location.endswith("/"), r.location
    accept_terms(c)
    me = c.get("/api/me").get_json()
    c.h = {"X-CSRF-Token": me["csrf"], "X-Device": "test"}
    return c


@pytest.fixture
def sample_text():
    return FIX.read_text(encoding="utf-8")

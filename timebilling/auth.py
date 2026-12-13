"""Google sign-in (OpenID Connect, authorization-code flow with state, nonce and PKCE).

Only accounts listed in ALLOWED_EMAILS, or in ALLOWED_DOMAIN (checked against both the
email suffix and Google's `hd` claim), with email_verified=true, are let in.
"""
import base64
import hashlib
import secrets
import time
from urllib.parse import urlencode

import jwt
import requests

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
SIGNIN_SCOPE = "openid email profile"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"


class AuthError(Exception):
    pass


def pkce_pair():
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


class GoogleOIDC:
    """Thin client; tests replace `http_post` and `jwks_client`."""

    def __init__(self, client_id, client_secret, redirect_uri):
        self.client_id, self.client_secret, self.redirect_uri = client_id, client_secret, redirect_uri
        self.http_post = requests.post
        self.jwks_client = jwt.PyJWKClient(JWKS_URL, cache_keys=True)

    def auth_url(self, state, nonce, challenge, scope=SIGNIN_SCOPE, login_hint=None, offline=False, hd=None):
        q = {"client_id": self.client_id, "redirect_uri": self.redirect_uri, "response_type": "code", "scope": scope,
             "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256",
             "prompt": "select_account"}
        if hd:
            q["hd"] = hd  # UI hint only; enforced server-side below
        if login_hint:
            q["login_hint"] = login_hint
        if offline:
            q.update(access_type="offline", prompt="consent", include_granted_scopes="false")
        return AUTH_URL + "?" + urlencode(q)

    def exchange(self, code, verifier):
        r = self.http_post(TOKEN_URL, data={"code": code, "client_id": self.client_id, "client_secret": self.client_secret,
                                            "redirect_uri": self.redirect_uri, "grant_type": "authorization_code",
                                            "code_verifier": verifier}, timeout=15)
        if r.status_code != 200:
            raise AuthError("Google rejected the sign-in code")
        return r.json()

    def verify_id_token(self, token, nonce):
        try:
            key = self.jwks_client.get_signing_key_from_jwt(token).key
            claims = jwt.decode(token, key, algorithms=["RS256"], audience=self.client_id,
                                options={"require": ["exp", "iat", "iss", "aud", "sub"]}, leeway=60)
        except jwt.PyJWTError as e:
            raise AuthError(f"Invalid ID token: {e}")
        if claims.get("iss") not in ISSUERS:
            raise AuthError("Wrong token issuer")
        if not nonce or claims.get("nonce") != nonce:
            raise AuthError("Nonce mismatch")
        return claims


def is_allowed(claims, allowed_emails, allowed_domain):
    email = str(claims.get("email") or "").strip().lower()
    if not email or claims.get("email_verified") is not True:
        return False
    if email in allowed_emails:
        return True
    if allowed_domain:
        # Domain accounts must be Google Workspace accounts of that domain (hd claim), not
        # e.g. a personal Google account registered with that address.
        return email.endswith("@" + allowed_domain) and str(claims.get("hd") or "").lower() == allowed_domain
    return False


class RateLimiter:
    """Failed sign-ins per IP: max `n` in `window` seconds."""

    def __init__(self, n=10, window=900):
        self.n, self.window, self.hits = n, window, {}

    def blocked(self, ip):
        t = time.time()
        self.hits[ip] = [x for x in self.hits.get(ip, []) if t - x < self.window]
        return len(self.hits[ip]) >= self.n

    def fail(self, ip):
        self.hits.setdefault(ip, []).append(time.time())

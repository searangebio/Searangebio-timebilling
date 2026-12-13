import base64
import hashlib
import hmac
import json
import re
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo

from flask import Flask, Response, abort, g, jsonify, redirect, request, send_from_directory, session
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import backup as bk
from . import mercury
from . import mercury_push
from . import store
from . import terms as terms_mod
from .auth import DRIVE_SCOPE, SIGNIN_SCOPE, AuthError, GoogleOIDC, RateLimiter, is_allowed, pkce_pair
from .config import Config
from .db import connect, kv_get, kv_set

STATIC = os.path.join(os.path.dirname(__file__), "static")
TERMS_ACCEPT_PREFIX = "terms:"


def create_app(cfg=None, oidc=None, drive_factory=None, mercury_client=None, mercury_write_client=None):
    cfg = cfg or Config()
    if not cfg.TESTING:
        bad = [p for p in cfg.problems() if "BACKUP_KEY" not in p]
        if bad:
            raise RuntimeError("Configuration incomplete: " + "; ".join(bad))
    os.makedirs(os.path.dirname(cfg.DB_PATH) or ".", exist_ok=True)
    app = Flask(__name__, static_folder=None)
    app.config.update(SECRET_KEY=cfg.SECRET_KEY, SESSION_COOKIE_NAME="__Host-timebilling" if cfg.COOKIE_SECURE else "timebilling",
                      SESSION_COOKIE_SECURE=cfg.COOKIE_SECURE, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=timedelta(days=cfg.SESSION_DAYS), MAX_CONTENT_LENGTH=25 * 1024 * 1024)
    con = connect(cfg.DB_PATH)
    app.tb = {"cfg": cfg, "con": con, "mercury_client": mercury_client, "mercury_write_client": mercury_write_client}
    oidc = oidc or GoogleOIDC(cfg.GOOGLE_CLIENT_ID, cfg.GOOGLE_CLIENT_SECRET, cfg.BASE_URL + "/auth/callback")
    limiter = RateLimiter()
    tz = ZoneInfo(cfg.TZ)

    # ------------------------------------------------ Drive token (stored encrypted)
    def _tok_key():
        return hashlib.sha256(("drive-token:" + cfg.SECRET_KEY).encode()).digest()

    def save_refresh_token(tok):
        n = os.urandom(12)
        kv_set(con, "drive_refresh", base64.b64encode(n + AESGCM(_tok_key()).encrypt(n, tok.encode(), None)).decode())

    def get_refresh_token():
        if cfg.GDRIVE_REFRESH_TOKEN:
            return cfg.GDRIVE_REFRESH_TOKEN
        v = kv_get(con, "drive_refresh")
        if not v:
            return None
        raw = base64.b64decode(v)
        try:
            return AESGCM(_tok_key()).decrypt(raw[:12], raw[12:], None).decode()
        except Exception:
            return None

    def make_drive():
        tok = get_refresh_token()
        if not tok:
            return None
        if drive_factory:
            return drive_factory(tok)
        return bk.DriveClient(cfg.GOOGLE_CLIENT_ID, cfg.GOOGLE_CLIENT_SECRET, tok)

    app.tb.update(make_drive=make_drive, save_refresh_token=save_refresh_token)

    # ------------------------------------------------ security headers
    @app.after_request
    def headers(r):
        r.headers["X-Frame-Options"] = "DENY"
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "same-origin"
        r.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        r.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob:; connect-src 'self'; "
            "frame-src 'self' blob:; object-src 'none'; base-uri 'none'; form-action 'self' https://accounts.google.com; "
            "frame-ancestors 'none'")
        if cfg.COOKIE_SECURE:
            r.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.path.startswith("/api/") or request.path.startswith("/admin"):
            r.headers["Cache-Control"] = "no-store"
        return r

    # ------------------------------------------------ auth helpers
    def signed_in():
        u = session.get("user")
        if not u:
            return None
        if time.time() > session.get("exp", 0):
            session.clear()
            return None
        # re-check on every request so removing an address from the allow-list takes effect at once
        e = u["email"]
        if not (e in cfg.ALLOWED_EMAILS or (cfg.ALLOWED_DOMAIN and e.endswith("@" + cfg.ALLOWED_DOMAIN) and u.get("hd") == cfg.ALLOWED_DOMAIN)):
            session.clear()
            return None
        return u

    def terms_record(email):
        try:
            return json.loads(kv_get(con, TERMS_ACCEPT_PREFIX + email) or "null")
        except ValueError:
            return None

    def terms_ok(u):
        rec = terms_record(u["email"])
        return bool(rec) and rec.get("version") == terms_mod.terms_version()

    def login_required(api=True, needs_terms=True):
        def deco(f):
            @wraps(f)
            def w(*a, **k):
                if not signed_in():
                    if api:
                        return jsonify(error="signed_out"), 401
                    return redirect("/login")
                if needs_terms and not terms_ok(signed_in()):
                    if api:
                        return jsonify(error="terms_required"), 403
                    return redirect("/terms")
                if request.method not in ("GET", "HEAD", "OPTIONS"):
                    tok = request.headers.get("X-CSRF-Token", "") or request.form.get("csrf", "")
                    if not tok or not hmac.compare_digest(tok, session.get("csrf", "")):
                        return jsonify(error="csrf"), 403
                g.device = (request.headers.get("X-Device") or "")[:120]
                return f(*a, **k)
            return w
        return deco

    def client_ip():
        return (request.headers.get("Fly-Client-IP") or request.remote_addr or "?")

    # ------------------------------------------------ sign-in
    @app.get("/login")
    def login():
        if limiter.blocked(client_ip()):
            return Response("Too many failed sign-ins. Try again in 15 minutes.", 429)
        return Response(LOGIN_HTML.replace("{{msg}}", _esc(request.args.get("m", ""))), mimetype="text/html")

    def start_flow(purpose, scope, offline=False):
        verifier, challenge = pkce_pair()
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        session["oauth"] = {"state": state, "nonce": nonce, "verifier": verifier, "purpose": purpose, "t": time.time()}
        hint = session.get("user", {}).get("email") if purpose == "drive" else None
        return redirect(oidc.auth_url(state, nonce, challenge, scope=scope, login_hint=hint, offline=offline,
                                      hd=cfg.ALLOWED_DOMAIN or None))

    @app.get("/auth/google")
    def auth_google():
        if limiter.blocked(client_ip()):
            return Response("Too many failed sign-ins.", 429)
        return start_flow("signin", SIGNIN_SCOPE)

    @app.get("/auth/callback")
    def auth_callback():
        ip = client_ip()
        if limiter.blocked(ip):
            return Response("Too many failed sign-ins.", 429)
        st = session.pop("oauth", None)

        def fail(msg):
            limiter.fail(ip)
            app.logger.warning("sign-in rejected: %s", msg)
            return redirect("/login?m=" + msg.replace(" ", "+")), 302

        if not st or not hmac.compare_digest(request.args.get("state", ""), st["state"]) or time.time() - st["t"] > 600:
            return fail("Sign-in expired or invalid, please try again")
        if request.args.get("error") or not request.args.get("code"):
            return fail("Sign-in was cancelled")
        try:
            tok = oidc.exchange(request.args["code"], st["verifier"])
            claims = oidc.verify_id_token(tok.get("id_token", ""), st["nonce"])
        except AuthError:
            return fail("Google sign-in could not be verified")
        if not is_allowed(claims, cfg.ALLOWED_EMAILS, cfg.ALLOWED_DOMAIN):
            return fail("This Google account is not allowed")
        email = claims["email"].lower()
        if st["purpose"] == "drive":
            u = signed_in()
            if not u or u["email"] != email:
                return fail("Connect Drive with the same account you signed in with")
            if DRIVE_SCOPE not in (tok.get("scope") or "").split() or not tok.get("refresh_token"):
                return redirect("/admin?m=Drive+access+was+not+granted"), 302
            save_refresh_token(tok["refresh_token"])
            return redirect("/admin?m=Google+Drive+connected"), 302
        session.clear()
        session.permanent = True
        session["user"] = {"email": email, "name": claims.get("name", ""), "hd": (claims.get("hd") or "").lower()}
        session["exp"] = time.time() + cfg.SESSION_DAYS * 86400
        session["csrf"] = secrets.token_urlsafe(32)
        return redirect("/"), 302

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect("/login")

    # ------------------------------------------------ app shell
    @app.get("/")
    def index():
        if not signed_in():
            return redirect("/login")
        if not terms_ok(signed_in()):
            return redirect("/terms")
        page = open(os.path.join(STATIC, "index.html"), encoding="utf-8").read()
        conf = {"mercury": bool(cfg.mercury_enabled or app.tb.get("mercury_client") or app.tb.get("mercury_write_client")),
                "tipJarUrl": cfg.TIP_JAR_URL, "termsVersion": terms_mod.terms_version()}
        tag = "<script>window.TB_CONFIG=" + json.dumps(conf).replace("<", "\\u003c") + ";</script>"
        r = Response(page.replace("<!--TB_CONFIG-->", tag), mimetype="text/html")
        r.headers["Cache-Control"] = "no-cache"
        return r

    # ------------------------------------------------ terms (click-through)
    @app.get("/terms.md")
    def terms_public():
        """Public, formatted copy of TERMS.md (the URL stays /terms.md). ?raw=1 returns the Markdown source."""
        text = terms_mod.load_terms()
        if request.args.get("raw"):
            return Response(text, mimetype="text/markdown; charset=utf-8")
        return Response(TERMS_PUBLIC_HTML.replace("{{terms}}", terms_mod.render_html(text)), mimetype="text/html")

    @app.get("/favicon.ico")
    def favicon():
        r = send_from_directory(STATIC, "favicon.ico", max_age=86400)
        return r

    @app.get("/terms")
    @login_required(api=False, needs_terms=False)
    def terms_page():
        text = terms_mod.load_terms()
        return Response(TERMS_HTML.replace("{{terms}}", terms_mod.render_html(text)).replace("{{csrf}}", session["csrf"])
                        .replace("{{version}}", _esc(terms_mod.terms_version())).replace("{{msg}}", _esc(request.args.get("m", ""))),
                        mimetype="text/html")

    @app.post("/terms")
    @login_required(api=False, needs_terms=False)
    def terms_accept():
        if request.form.get("agree") != "on":
            return redirect("/terms?m=Please+tick+the+box+to+continue")
        kv_set(con, TERMS_ACCEPT_PREFIX + signed_in()["email"],
               json.dumps({"version": terms_mod.terms_version(), "acceptedAt": datetime.now(timezone.utc).isoformat(timespec="seconds")}))
        return redirect("/")

    @app.get("/static/<path:p>")
    def static_files(p):
        if p not in ("sync.js", "sw.js", "icon.svg"):
            abort(404)
        return send_from_directory(STATIC, p, max_age=0)

    @app.get("/sw.js")
    def sw():
        r = send_from_directory(STATIC, "sw.js", max_age=0)
        r.headers["Service-Worker-Allowed"] = "/"
        return r

    @app.get("/healthz")
    def healthz():
        con.execute("SELECT 1")
        return jsonify(ok=True)

    # ------------------------------------------------ data API
    @app.get("/api/me")
    @login_required(needs_terms=False)
    def me():
        u = signed_in()
        return jsonify(email=u["email"], name=u["name"], csrf=session["csrf"], seq=store.current_seq(con),
                       termsAccepted=terms_ok(u), termsVersion=terms_mod.terms_version(), terms=terms_record(u["email"]))

    @app.get("/api/changes")
    @login_required()
    def changes():
        try:
            since = int(request.args.get("since", "0"))
        except ValueError:
            since = 0
        return jsonify(store.changes_since(con, since))

    def _write(coll, rid, data):
        body = request.get_json(silent=True) or {}
        try:
            rec = store.write(con, coll, rid, data if data is not None else None, body.get("baseVersion", 0),
                              device=g.device, revise=bool(body.get("revise")), reason=str(body.get("reason", ""))[:200])
            return jsonify(rec)
        except store.Conflict as c:
            return jsonify(error="conflict", current=c.current), 409
        except store.Locked as l:
            return jsonify(error="locked", fields=l.fields, current=l.current), 423
        except store.BadRequest as e:
            return jsonify(error=str(e)), 400

    @app.put("/api/records/<coll>/<rid>")
    @login_required()
    def put_record(coll, rid):
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not isinstance(body.get("data"), dict):
            return jsonify(error="body must be {data, baseVersion}"), 400
        return _write(coll, rid, body["data"])

    @app.delete("/api/records/<coll>/<rid>")
    @login_required()
    def delete_record(coll, rid):
        return _write(coll, rid, None)

    @app.get("/api/export")
    @login_required()
    def export():
        b = store.export_backup(con)
        name = "timebilling-backup-" + datetime.now(tz).strftime("%Y-%m-%d") + ".json"
        return Response(json.dumps(b, ensure_ascii=False, indent=2), mimetype="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.post("/api/import")
    @login_required()
    def do_import():
        mode = request.args.get("mode", "replace")
        raw = request.get_data(as_text=True)
        try:
            pre = store.summary(store.snapshot(con))
            if mode == "replace" and pre["counts"]["entries"] + pre["counts"]["invoices"] > 0 and request.args.get("confirm") != "1":
                return jsonify(error="needs_confirm", live=pre), 409
            return jsonify(store.import_backup(con, raw, mode, device=g.device or "import"))
        except store.BadRequest as e:
            return jsonify(error=str(e)), 400

    @app.get("/api/history")
    @login_required()
    def hist():
        return jsonify(store.history(con, request.args.get("coll"), request.args.get("id"), min(int(request.args.get("limit", 200)), 2000)))

    @app.get("/api/invoices/<rid>/revisions")
    @login_required()
    def revs(rid):
        return jsonify(store.revisions(con, rid))

    @app.get("/api/status")
    @login_required()
    def status():
        return jsonify(backup=bk.last_job(con, "backup"), backupOk=bk.last_job(con, "backup", True),
                       restoreTest=bk.last_job(con, "restore_test"), driveConnected=bool(get_refresh_token()),
                       backupKey=bool(cfg.BACKUP_KEY), summary=store.summary(store.snapshot(con)),
                       mercuryConfigured=bool((cfg.MERCURY_API_TOKEN or "").strip() or app.tb.get("mercury_client")),
                       mercury=bk.last_job(con, mercury.KIND),
                       mercuryWrite=mercury_push.write_status(cfg, app.tb.get("mercury_write_client")),
                       mercuryPush=bk.last_job(con, mercury_push.KIND))

    # ------------------------------------------------ admin
    @app.get("/admin")
    @login_required(api=False)
    def admin():
        page = ADMIN_HTML
        if not mercury_on():  # nothing Mercury-related is shown unless Mercury is configured
            page = re.sub(r"<!--MERCURY-->.*?<!--/MERCURY-->", "", page, flags=re.S)
        return Response(page.replace("{{csrf}}", session["csrf"]).replace("{{msg}}", _esc(request.args.get("m", ""))),
                        mimetype="text/html")

    @app.get("/admin/drive/connect")
    @login_required(api=False)
    def drive_connect():
        return start_flow("drive", SIGNIN_SCOPE + " " + DRIVE_SCOPE, offline=True)

    @app.post("/api/admin/backup")
    @login_required()
    def backup_now():
        try:
            return jsonify(ok=True, detail=bk.run_backup(con, cfg, make_drive()))
        except Exception as e:
            return jsonify(ok=False, error=str(e)), 500

    @app.post("/api/admin/restore-test")
    @login_required()
    def restore_now():
        try:
            return jsonify(bk.run_restore_test(con, cfg, make_drive()))
        except Exception as e:
            return jsonify(ok=False, error=str(e)), 500

    def mercury_on():
        return bool(cfg.mercury_enabled or app.tb.get("mercury_client") or app.tb.get("mercury_write_client"))

    @app.post("/api/mercury/sync")
    @login_required()
    def mercury_sync():
        if not mercury_on():
            return jsonify(ok=False, error="Mercury integration is not enabled (set MERCURY_API_TOKEN)."), 404
        result = mercury.run_sync(con, cfg, client=app.tb.get("mercury_client"))
        if result.get("ok"):
            return jsonify(result)
        return jsonify(result), 502

    @app.get("/api/mercury/invoices/<rid>/preview")
    @login_required()
    def mercury_push_preview(rid):
        """What would be sent to Mercury for this invoice. Makes no Mercury call."""
        if not mercury_on():
            return jsonify(ok=False, error="Mercury integration is not enabled."), 404
        rec = store.get(con, "invoices", rid)
        if not rec or rec["deleted"] or not rec["data"]:
            return jsonify(error="not_found"), 404
        inv = rec["data"]
        crec = store.get(con, "clients", inv.get("clientId") or "")
        cl = crec["data"] if crec and not crec["deleted"] else {}
        try:
            body = mercury_push.build_payload(inv, cl or {}, cfg, cl.get("mercuryCustomerId") or "(created or matched at push)")
        except mercury_push.PushError as e:
            return jsonify(ok=False, error=str(e), code=e.code), e.status
        return jsonify(ok=True, payload=body, write=mercury_push.write_status(cfg, app.tb.get("mercury_write_client")),
                       alreadyLinked=bool(inv.get("mercuryId")))

    @app.post("/api/mercury/invoices/<rid>/push")
    @login_required()
    def mercury_push_invoice(rid):
        if not mercury_on():
            return jsonify(ok=False, error="Mercury integration is not enabled."), 404
        try:
            return jsonify(mercury_push.push_invoice(con, cfg, rid, client=app.tb.get("mercury_write_client")))
        except mercury_push.PushError as e:
            return jsonify(ok=False, error=str(e), code=e.code), e.status

    # ------------------------------------------------ scheduler
    def tick(local_now=None):
        local_now = local_now or datetime.now(tz)
        did = []
        for kind, fn in (("backup", bk.run_backup), ("restore_test", bk.run_restore_test)):
            if cfg.BACKUP_KEY and bk.due(con, kind, local_now, cfg.BACKUP_HOUR):
                try:
                    fn(con, cfg, make_drive())
                except Exception as e:
                    # a fresh install has no Drive yet: say so plainly instead of logging an error
                    (app.logger.warning if "not connected" in str(e) else app.logger.error)("%s skipped or failed: %s", kind, e)
                did.append(kind)
        if mercury.sync_due(con, cfg, local_now):
            try:
                mercury.run_sync(con, cfg, client=app.tb.get("mercury_client"))
            except Exception as e:
                app.logger.error("mercury_sync failed: %s", e)
            did.append("mercury_sync")
        return did

    app.tb["tick"] = tick
    if cfg.SCHEDULER and not cfg.TESTING:
        def loop():
            while True:
                try:
                    tick()
                except Exception as e:  # never let the loop die
                    app.logger.error("scheduler: %s", e)
                time.sleep(600)
        threading.Thread(target=loop, daemon=True, name="scheduler").start()
    return app


def _esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")[:200]


LOGIN_HTML = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in · searangebio-timebilling</title><link rel="icon" href="/favicon.ico" sizes="any"><link rel="icon" type="image/svg+xml" href="/static/icon.svg"><style>body{font-family:system-ui,sans-serif;background:#f5f6f8;color:#1e2430;display:grid;place-items:center;min-height:100vh;margin:0}
.c{background:#fff;padding:32px;border-radius:12px;box-shadow:0 2px 12px #0001;max-width:360px;text-align:center}a.b{display:inline-block;margin-top:16px;padding:12px 20px;background:#3b5bdb;color:#fff;border-radius:8px;text-decoration:none}.m{color:#a33;margin-top:12px}.s{font-size:12px;color:#5b6575;margin-top:16px}.s a{color:#5b6575}</style></head>
<body><div class="c"><h2>searangebio-timebilling</h2><p>Private. Sign in with an allowed Google account.</p>
<a class="b" href="/auth/google">Sign in with Google</a><div class="m">{{msg}}</div><div class="s">You will be asked to accept the <a href="/terms.md">terms</a> on first sign-in.</div></div></body></html>"""

TERMS_HTML = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Terms · searangebio-timebilling</title><link rel="icon" href="/favicon.ico" sizes="any"><link rel="icon" type="image/svg+xml" href="/static/icon.svg"><style>body{font-family:system-ui,sans-serif;background:#f5f6f8;color:#1e2430;margin:0;padding:24px 12px}
.c{background:#fff;max-width:760px;margin:0 auto;padding:24px 28px;border-radius:12px;box-shadow:0 2px 12px #0001}
.t{max-height:52vh;overflow:auto;border:1px solid #d6dae1;border-radius:8px;padding:4px 18px;margin:12px 0;background:#fafbfc;font-size:14px;line-height:1.5}
.t h2{font-size:18px}.t h3,.t h4{font-size:15px;margin-bottom:4px}
label{display:flex;gap:10px;align-items:flex-start;margin:14px 0}button{padding:10px 22px;border-radius:8px;border:0;background:#3b5bdb;color:#fff;font-size:15px;cursor:pointer}button:disabled{background:#a9b3d6;cursor:not-allowed}
.m{color:#a33;margin:8px 0}.v{font-size:12px;color:#5b6575}a{color:#3b5bdb}</style></head><body><div class="c">
<h1 style="margin-top:0">Before you start</h1><p>Please read and accept these terms to use searangebio-timebilling. <span class="v">Terms version {{version}}. Also available as <a href="/terms.md" target="_blank">TERMS.md</a>.</span></p>
<div class="m">{{msg}}</div><div class="t" id="terms-text" tabindex="0">{{terms}}</div>
<form method="post" action="/terms"><input type="hidden" name="csrf" value="{{csrf}}">
<label><input type="checkbox" name="agree" id="agree"> <span>I have read the Terms and Disclaimer and I agree to them.</span></label>
<button type="submit" id="go" disabled>Continue</button></form>
<script>var a=document.getElementById('agree'),g=document.getElementById('go');a.addEventListener('change',function(){g.disabled=!a.checked});</script>
<form method="post" action="/logout" style="margin-top:16px"><button style="background:none;color:#5b6575;padding:0;text-decoration:underline">Decline and sign out</button></form></div></body></html>"""

TERMS_PUBLIC_HTML = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Terms · searangebio-timebilling</title><link rel="icon" href="/favicon.ico" sizes="any"><link rel="icon" type="image/svg+xml" href="/static/icon.svg"><style>body{font-family:system-ui,sans-serif;background:#f5f6f8;color:#1e2430;margin:0;padding:24px 12px}
.c{background:#fff;max-width:760px;margin:0 auto;padding:12px 28px 24px;border-radius:12px;box-shadow:0 2px 12px #0001;line-height:1.55;font-size:15px}
h2{font-size:22px}h3,h4{font-size:17px;margin-bottom:4px}a{color:#3b5bdb}</style></head><body><div class="c">{{terms}}
<p><a href="/">Back to the app</a></p></div></body></html>"""

ADMIN_HTML = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Admin · searangebio-timebilling</title><link rel="icon" href="/favicon.ico" sizes="any"><link rel="icon" type="image/svg+xml" href="/static/icon.svg"><style>body{font-family:system-ui,sans-serif;max-width:860px;margin:24px auto;padding:0 16px;color:#1e2430}
button,a.b{padding:8px 14px;border-radius:6px;border:1px solid #1e2430;background:#fff;cursor:pointer;margin:4px 4px 4px 0;text-decoration:none;color:#1e2430;display:inline-block}
pre{background:#f5f6f8;padding:12px;border-radius:6px;overflow:auto;font-size:12px}.m{color:#265;font-weight:600}</style></head><body>
<p><a href="/">&larr; Back to the app</a></p><h1>Admin</h1><div class="m">{{msg}}</div>
<h2>Status</h2><pre id="st">Loading…</pre>
<h2>Backups (Google Drive)</h2>
<a class="b" href="/admin/drive/connect">Connect Google Drive</a><button onclick="run('/api/admin/backup')">Back up now</button><button onclick="run('/api/admin/restore-test')">Run restore test now</button>
<!--MERCURY--><h2>Mercury</h2>
<p>Sync reads invoice payment status from Mercury. <b>Push to Mercury (draft)</b> on an invoice creates it in Mercury without emailing it (Mercury's "DontSend"); it is off unless MERCURY_WRITE_ENABLED is set.</p>
<button onclick="run('/api/mercury/sync')">Sync from Mercury</button><!--/MERCURY-->
<h2>Import a backup file</h2><p>Use a backup JSON exported from this app (<i>Settings → Save backup file</i>, or the export link below). It is loaded unchanged.</p>
<input type="file" id="f" accept=".json,application/json"> <label><input type="radio" name="m" value="replace" checked> Replace</label> <label><input type="radio" name="m" value="merge"> Merge</label>
<button onclick="imp()">Import</button>
<h2>Export</h2><a class="b" href="/api/export">Download backup file (JSON)</a>
<h2>Recent changes</h2><pre id="h"></pre>
<form method="post" action="/logout"><button>Sign out</button></form>
<script>
const H={'X-CSRF-Token':'{{csrf}}','X-Device':'admin'};const out=t=>document.getElementById('st').textContent=typeof t==='string'?t:JSON.stringify(t,null,2);
async function load(){out(await (await fetch('/api/status')).json());const h=await (await fetch('/api/history?limit=50')).json();
document.getElementById('h').textContent=h.map(x=>x.at+'  '+x.action.padEnd(16)+x.coll+'/'+x.rid+'  v'+x.version+'  '+(x.device||'')).join('\\n')}
async function run(u){out('Working…');const r=await fetch(u,{method:'POST',headers:H});out(await r.json())}
async function imp(){const f=document.getElementById('f').files[0];if(!f)return alert('Choose a file');const m=document.querySelector('input[name=m]:checked').value;
let r=await fetch('/api/import?mode='+m,{method:'POST',headers:Object.assign({'Content-Type':'application/json'},H),body:await f.text()});let j=await r.json();
if(j.error==='needs_confirm'){if(!confirm('This replaces '+j.live.counts.entries+' entries and '+j.live.counts.invoices+' invoices already here. Everything replaced stays in the change history. Continue?'))return;
r=await fetch('/api/import?mode='+m+'&confirm=1',{method:'POST',headers:Object.assign({'Content-Type':'application/json'},H),body:await f.text()});j=await r.json()}
out(j);load()}
load();
</script></body></html>"""

# searangebio-timebilling

> Free, open-source, self-hosted time tracking and invoicing for independent consultants and small studios. Provided as is, with no warranty. Read [TERMS.md](TERMS.md) before use.

Track hours with a timer or manual entries, set up retainers and per-project rates, turn billable time into invoices (print or PDF), record payments, and keep an audit trail. Your data lives in a SQLite database on a small server **you** control, with nightly encrypted backups to **your** Google Drive.

**Not a developer? [Set it up with your AI assistant → SETUP-WITH-AI.md](SETUP-WITH-AI.md)**

![Time tab](docs/screenshots/02-time.png)

## What it does

- **Time:** start/stop timer, daily and weekly entry, quick-add buttons, monthly hour limits per project and retainer. A running timer shows on every device.
- **Clients, projects, retainers:** hourly or retainer-plus-overage billing, per-client currency (USD, GBP, EUR, CAD, AUD), payment terms.
- **Clients tab totals row:** projects, hours, unbilled amount and hours, and amount owed, with each currency totalled separately.
- **Invoices:** drafts, sent, paid and void. Sent invoices are locked (changes ask for a new revision and the sent version is kept). Payments, balances carried forward, CSV and PDF export.
- **Sync and history:** each record has a version number, offline edits queue and upload later, conflicts ask which version to keep, and every change is logged.
- **Backups:** nightly AES-256-GCM encrypted backups to a Google Drive folder, 30 daily plus 12 monthly kept, with a monthly automatic restore test. **They start only after a one-time setup:** set `BACKUP_KEY` and click **Connect Google Drive** in `/admin` (see [Nightly Google Drive backups](#nightly-google-drive-backups-one-time-setup)). The app shows the last nightly backup at the top of the page. Backup JSON can also be exported and imported from `/admin`.
- **Click-through terms:** first sign-in shows a terms screen you must accept; the acceptance, time and terms version are stored, and it re-prompts if the version changes.
- **Optional Mercury integration** (off by default): read-only invoice payment sync and an optional "push as draft" for Mercury users. See [Mercury](#optional-mercury).

| Terms screen | Clients tab with totals row | Invoice |
| --- | --- | --- |
| ![Terms](docs/screenshots/01-terms.png) | ![Clients](docs/screenshots/03-clients-total.png) | ![Invoice](docs/screenshots/04-invoice.png) |

Screenshots use fake sample data (Acme Labs, Globex Bio, Initech Ltd). Regenerate them with `.venv/bin/python tools/screenshots.py` (see Development).

## Self-hosting guide

You need: a terminal, Python 3.11+, a Google account, and (to deploy) a [Fly.io](https://fly.io) account. About an hour the first time.

### Run it locally

```bash
git clone https://github.com/searangebio/Searangebio-timebilling.git searangebio-timebilling && cd searangebio-timebilling
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # "python" works too on systems where it points to Python 3
cp .env.example .env
```

Now edit `.env`. These values are needed before anyone can sign in:

| Setting | What to put |
| --- | --- |
| `SECRET_KEY` | A random string. Generate one with `python3 -c "import secrets;print(secrets.token_hex(32))"` |
| `BACKUP_KEY` | Encrypts backups. Generate one with `python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"` and keep a copy in a password manager (lose it and backups are unreadable). Leave it empty to run without backups. |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | From your own Google OAuth client (see below). Until these are set, "Sign in with Google" ends at a Google "invalid_client" error. |
| `ALLOWED_EMAILS` | The Google account email(s) allowed to sign in. |
| `BASE_URL`, `COOKIE_SECURE` | Leave as `http://localhost:8080` and `0` for local http. |

Then start it:

```bash
set -a; . ./.env; set +a
.venv/bin/gunicorn --bind 127.0.0.1:8080 wsgi:app
```

Open <http://localhost:8080>. **Google sign-in is the only way in (there is no password login), so you need your own Google OAuth client first.** Creating one is free; sign-in needs no billing account. In the [Google Cloud Console](https://console.cloud.google.com/) go to *APIs & Services -> Credentials -> Create credentials -> OAuth client ID -> Web application*, and add `http://localhost:8080/auth/callback` (your `BASE_URL` plus `/auth/callback`) as an authorized redirect URI. Full steps are in the next section.

### Google OAuth setup

1. In <https://console.cloud.google.com/> create or pick a project and enable the **Google Drive API** (only needed for Drive backups).
2. **OAuth consent screen:** choose *Internal* if you have a Google Workspace organization (no expiry problem). Otherwise choose *External*.
   > **Warning: Testing mode silently stops your backups.** Google expires Drive refresh tokens after **7 days** while an External consent screen is in "Testing", so nightly backups would work for a week and then stop. After you finish setup, click **Publish app** on the consent screen (to "In production"; for personal use you do not need Google's verification, you just click through an "unverified app" notice when you connect Drive). If you stay in Testing, you must reconnect Drive in `/admin` every week.
   Scopes: `openid`, `email`, `profile`, and `.../auth/drive.file` (the app can only see files it created, not the rest of your Drive).
3. **Credentials -> Create credentials -> OAuth client ID -> Web application.** Authorized redirect URI: `https://<your-app>.fly.dev/auth/callback` (and `http://localhost:8080/auth/callback` for local use).
4. Put the client ID and secret in `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`.
5. Set `ALLOWED_EMAILS` to the Google account(s) allowed to sign in. Nobody else can get in. (`ALLOWED_DOMAIN` is an optional extra for Workspace domains.)

### Deploy on Fly.io

```bash
brew install flyctl             # or: curl -L https://fly.io/install.sh | sh
fly auth login
cp fly.toml.example fly.toml    # edit the app name, region, BASE_URL (fly.toml is git-ignored)
fly apps create <your-unique-app-name>
fly volumes create billing_data --app <your-unique-app-name> --region <region> --size 1

openssl rand -base64 32         # this is your BACKUP_KEY. Save it in a password manager NOW.
fly secrets set --app <your-unique-app-name> \
  SECRET_KEY="$(openssl rand -hex 32)" \
  GOOGLE_CLIENT_ID="..." GOOGLE_CLIENT_SECRET="..." \
  BACKUP_KEY="..." ALLOWED_EMAILS="you@example.com"

fly deploy
fly scale count 1               # exactly one machine: SQLite and the backup scheduler expect one
```

Then open the site, sign in, accept the terms, and click the status badge at the bottom of the page to reach `/admin`.

### Nightly Google Drive backups (one-time setup)

**Nightly backups do not start on their own.** They begin only after both of these are done: `BACKUP_KEY` is set as a Fly secret, and you have clicked **Connect Google Drive** in `/admin`. Until then the app shows "Nightly backups: Drive not connected" (or "none yet") at the top and in the footer badge. Once connected, a backup runs every night after 2 AM in your `APP_TZ` time zone.

1. Make sure the Drive API is enabled and the `drive.file` scope is on your consent screen.
2. In `/admin` click **Connect Google Drive** and approve. The refresh token is stored encrypted in your database.
3. Click **Back up now**, then **Run restore test now**. Both should report ok, and a "searangebio-timebilling Backups" folder appears in your Drive.
   Check back the next morning: the top of the app should say "Nightly backup: today". If it says Drive is not connected, or the last backup is more than 2 days old, reconnect Drive in `/admin` (the usual cause is a consent screen still in Testing mode).
4. To restore: download the `.tbb` file and run `BACKUP_KEY=... python tools/decrypt_backup.py file.tbb > restored.json`, then import `restored.json` in `/admin`.

Backups are encrypted with `BACKUP_KEY`. **Lose the key and the backups are unreadable.** Fly also takes daily volume snapshots (kept 5 days by default).

### Optional: Mercury

Off by default and configured only through environment variables. Nothing Mercury-related appears in the UI until a token is set.

- **Read-only sync:** create a *Read Only* token in your Mercury dashboard (Settings -> Tokens) and `fly secrets set MERCURY_API_TOKEN=...`. The app then pulls invoice status and payments from Mercury's Accounts Receivable API and applies them to matching local invoices (matched by stored ID, invoice number, number digits plus amount, or client plus amount). It never creates or changes invoices in Mercury in this mode.
- **Push as draft (extra opt-in):** set `MERCURY_WRITE_ENABLED=1`, `MERCURY_WRITE_TOKEN` and `MERCURY_DEPOSIT_ACCOUNT_ID`. The write token must be allowlisted to your server's egress IPs (`fly ips list`). Invoices are created with email turned off ("DontSend"), and the app never emails clients for you.
- Not affiliated with or endorsed by Mercury. You are responsible for your token, your account, and Mercury's terms.

### Environment variable reference

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `SECRET_KEY` | yes | | Session signing (32+ chars). |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | yes | | Google OAuth client. |
| `ALLOWED_EMAILS` | yes* | | Comma-separated Google emails allowed to sign in. |
| `ALLOWED_DOMAIN` | no | | Also allow all Google Workspace accounts of this domain. *You need `ALLOWED_EMAILS` and/or this. |
| `BASE_URL` | yes in prod | `http://localhost:8080` | Public URL; used for the OAuth redirect. |
| `BACKUP_KEY` | recommended | | Base64 of 32 random bytes; encrypts backups. Without it backups are disabled. |
| `GDRIVE_REFRESH_TOKEN` | no | | Alternative to connecting Drive from `/admin`. |
| `GDRIVE_FOLDER_NAME` | no | `searangebio-timebilling Backups` | Drive folder for backups. |
| `DATA_DIR` / `DB_PATH` | no | `/data` | Where the SQLite database lives (mount a volume). |
| `APP_TZ` | no | `UTC` | Time zone for the nightly backup hour. |
| `BACKUP_HOUR`, `KEEP_DAILY`, `KEEP_MONTHLY` | no | `2`, `30`, `12` | Backup schedule and retention. |
| `SCHEDULER` | no | `1` | Set `0` to disable background jobs. |
| `SESSION_DAYS` | no | `7` | Sign-in lifetime. |
| `COOKIE_SECURE` | no | `1` | Set `0` only for local http. |
| `MERCURY_API_TOKEN` | no | | Enables read-only Mercury sync. |
| `MERCURY_API_BASE`, `MERCURY_SYNC_MINUTES` | no | Mercury API, `15` | Sync settings. |
| `MERCURY_WRITE_ENABLED`, `MERCURY_WRITE_TOKEN`, `MERCURY_DEPOSIT_ACCOUNT_ID`, `MERCURY_CC_EMAILS`, `MERCURY_ACH_DEBIT`, `MERCURY_USE_REAL_ACCOUNT_NUMBER` | no | off | Push-as-draft settings; see `.env.example`. |

### Rough hosting costs

On [Fly.io's published pricing](https://fly.io/docs/about/pricing/) (checked 2026-12-07; prices vary by region and change, so check before you deploy), the default setup in `fly.toml.example` is roughly:

| Item | About |
| --- | --- |
| Always-on `shared-cpu-1x`, 512 MB machine | $3.69/month (lowest-cost regions) |
| 1 GB volume | $0.15/month |
| Volume snapshots (first 10 GB free), shared IPv4, TLS cert for a `.fly.dev` name | $0 |
| **Total** | **about $4/month**, plus a little for a custom-domain certificate ($0.10/month) or a dedicated IPv4 ($2/month) if you want one |

Google Drive backups use your own Drive storage (a few MB). You can also run it on any machine that can run Python and keeps one persistent folder.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt   # includes pytest and Playwright; install it before running anything below
.venv/bin/pytest -q                                # Google, Drive and Mercury are mocked
.venv/bin/python tests_e2e/e2e_browser.py          # optional browser test, needs Google Chrome installed
.venv/bin/python tools/screenshots.py              # regenerate docs/screenshots with fake data (needs Chrome)
python tools/build_frontend.py                     # after editing frontend/source-v3.html
```

Tests use synthetic data only (`tests/fixtures/sample-backup.json`, generated by `tools/make_sample_backup.py`). Never put real backups in this repository. See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

### API (all require sign-in and accepted terms; writes need the `X-CSRF-Token` header from `/api/me`)

`GET /api/changes?since=N` · `PUT /api/records/<coll>/<id>` `{data, baseVersion, revise?}` → 200 / 409 conflict / 423 locked · `DELETE /api/records/<coll>/<id>` · `GET /api/export` · `POST /api/import?mode=replace|merge[&confirm=1]` · `GET /api/history` · `GET /api/invoices/<id>/revisions` · `GET /api/status` · `POST /api/admin/backup` · `POST /api/admin/restore-test` · `GET /healthz` (public) · with Mercury enabled: `POST /api/mercury/sync`, `GET /api/mercury/invoices/<id>/preview`, `POST /api/mercury/invoices/<id>/push`.

## Disclaimer and license

Code: [MIT License](LICENSE). Use of the software is also subject to the [TERMS.md](TERMS.md): provided as is, not legal, tax or accounting advice, and not affiliated with or endorsed by Mercury, Google, or Fly.io.

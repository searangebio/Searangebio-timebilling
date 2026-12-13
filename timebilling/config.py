import os


def _list(v):
    return [x.strip().lower() for x in (v or "").split(",") if x.strip()]


def _https_url(v):
    v = (v or "").strip()
    return v if v.lower().startswith("https://") and " " not in v and "\"" not in v and "<" not in v else ""


class Config:
    """All settings come from environment variables (set with `fly secrets set`)."""

    def __init__(self, **overrides):
        e = os.environ.get
        self.DATA_DIR = e("DATA_DIR", "/data")
        self.DB_PATH = e("DB_PATH") or os.path.join(self.DATA_DIR, "billing.sqlite3")
        self.SECRET_KEY = e("SECRET_KEY", "")
        self.BASE_URL = e("BASE_URL", "http://localhost:8080").rstrip("/")
        self.GOOGLE_CLIENT_ID = e("GOOGLE_CLIENT_ID", "")
        self.GOOGLE_CLIENT_SECRET = e("GOOGLE_CLIENT_SECRET", "")
        self.ALLOWED_EMAILS = _list(e("ALLOWED_EMAILS", ""))
        self.ALLOWED_DOMAIN = (e("ALLOWED_DOMAIN", "") or "").strip().lower()
        self.BACKUP_KEY = e("BACKUP_KEY", "")  # base64 of 32 random bytes
        self.GDRIVE_REFRESH_TOKEN = e("GDRIVE_REFRESH_TOKEN", "")  # optional; normally stored via /admin
        self.GDRIVE_FOLDER_NAME = e("GDRIVE_FOLDER_NAME", "searangebio-timebilling Backups")
        self.BACKUP_HOUR = int(e("BACKUP_HOUR", "2"))  # local hour (TZ below)
        self.TZ = e("APP_TZ", "UTC")
        self.KEEP_DAILY = int(e("KEEP_DAILY", "30"))
        self.KEEP_MONTHLY = int(e("KEEP_MONTHLY", "12"))
        self.SCHEDULER = e("SCHEDULER", "1") == "1"
        self.SESSION_DAYS = int(e("SESSION_DAYS", "7"))
        self.COOKIE_SECURE = e("COOKIE_SECURE", "1") == "1"
        self.MERCURY_API_TOKEN = e("MERCURY_API_TOKEN", "")
        self.MERCURY_API_BASE = (e("MERCURY_API_BASE", "") or "https://api.mercury.com/api/v1").rstrip("/")
        self.MERCURY_SYNC_MINUTES = int(e("MERCURY_SYNC_MINUTES", "15"))
        # Phase 2 (push invoices to Mercury as un-emailed "DontSend" invoices). Off by default.
        self.MERCURY_WRITE_ENABLED = e("MERCURY_WRITE_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")
        self.MERCURY_WRITE_TOKEN = e("MERCURY_WRITE_TOKEN", "")  # read-write token, IP-allowlisted
        self.MERCURY_DEPOSIT_ACCOUNT_ID = (e("MERCURY_DEPOSIT_ACCOUNT_ID", "") or "").strip()
        self.MERCURY_CC_EMAILS = _list(e("MERCURY_CC_EMAILS", ""))
        self.MERCURY_ACH_DEBIT = e("MERCURY_ACH_DEBIT", "1").strip().lower() in ("1", "true", "yes", "on")
        self.MERCURY_USE_REAL_ACCOUNT_NUMBER = e("MERCURY_USE_REAL_ACCOUNT_NUMBER", "0").strip().lower() in ("1", "true", "yes", "on")
        # Optional "Support this project" link (https only). Hidden when empty.
        self.TIP_JAR_URL = _https_url(e("TIP_JAR_URL", ""))
        self.TESTING = False
        for k, v in overrides.items():
            setattr(self, k, v)

    @property
    def mercury_enabled(self):
        """The Mercury integration is off unless a token is configured."""
        return bool((self.MERCURY_API_TOKEN or "").strip()) or bool(self.MERCURY_WRITE_ENABLED)

    def problems(self):
        out = []
        if len(self.SECRET_KEY) < 32:
            out.append("SECRET_KEY must be at least 32 characters")
        if not (self.ALLOWED_EMAILS or self.ALLOWED_DOMAIN):
            out.append("Set ALLOWED_EMAILS and/or ALLOWED_DOMAIN")
        if not (self.GOOGLE_CLIENT_ID and self.GOOGLE_CLIENT_SECRET):
            out.append("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET missing")
        if not self.BACKUP_KEY:
            out.append("BACKUP_KEY missing (backups disabled)")
        return out

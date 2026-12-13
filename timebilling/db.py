import sqlite3
import threading

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS records (
  coll TEXT NOT NULL, id TEXT NOT NULL, data TEXT, version INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0, seq INTEGER NOT NULL, pos INTEGER NOT NULL,
  updated_at TEXT NOT NULL, device TEXT, PRIMARY KEY (coll, id));
CREATE INDEX IF NOT EXISTS records_seq ON records(seq);
CREATE TABLE IF NOT EXISTS history (
  hid INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, coll TEXT, rid TEXT, action TEXT,
  version INTEGER, device TEXT, before TEXT, after TEXT);
CREATE TABLE IF NOT EXISTS invoice_revisions (
  rev_id INTEGER PRIMARY KEY AUTOINCREMENT, invoice_id TEXT NOT NULL, revision INTEGER NOT NULL,
  at TEXT NOT NULL, device TEXT, reason TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
  jid INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, at TEXT, ok INTEGER, detail TEXT);
"""

_lock = threading.RLock()


def connect(path):
    con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(SCHEMA)
    if con.execute("SELECT v FROM kv WHERE k='schema_version'").fetchone() is None:
        con.execute("INSERT INTO kv VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    return con


class tx:
    """Serialised write transaction (single machine, single process)."""

    def __init__(self, con):
        self.con = con

    def __enter__(self):
        _lock.acquire()
        self.con.execute("BEGIN IMMEDIATE")
        return self.con

    def __exit__(self, et, ev, tb):
        try:
            self.con.execute("ROLLBACK" if et else "COMMIT")
        finally:
            _lock.release()
        return False


def kv_get(con, k, default=None):
    r = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def kv_set(con, k, v):
    con.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))

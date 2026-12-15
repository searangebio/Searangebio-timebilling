"""The hosted app's backup label/banner must reflect the server's nightly Drive backups,
not only manually downloaded backup files (otherwise it says "Never backed up" while nightly backups run)."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCES = [ROOT / "frontend" / "source-v3.html", ROOT / "timebilling" / "static" / "index.html"]


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_label_and_banner_use_server_backup_status(path):
    src = path.read_text(encoding="utf-8")
    assert "window.TB.backupStatus()" in src
    assert "'Nightly backup: '" in src
    assert "Nightly backups: Drive not connected" in src
    assert "if (serverBkFresh(serverBk())) return false;" in src  # no nag when nightly backups are fresh
    assert "addEventListener('tb-backup-status'" in src


def test_sync_js_publishes_backup_status():
    js = (ROOT / "timebilling" / "static" / "sync.js").read_text(encoding="utf-8")
    assert "backupStatus: () => serverBackup" in js
    assert "dispatchEvent(new Event('tb-backup-status'))" in js
    assert "lastOkAt: ok ? ok.at : null" in js

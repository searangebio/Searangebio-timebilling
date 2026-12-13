"""Decrypt a Drive backup (.tbb) to the app's normal backup JSON.
Usage: BACKUP_KEY=... python tools/decrypt_backup.py tb-backup-....tbb > timebilling-backup.json"""
import json, os, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from timebilling.backup import decrypt, load_key

doc = json.loads(decrypt(load_key(os.environ["BACKUP_KEY"]), pathlib.Path(sys.argv[1]).read_bytes()))
print(json.dumps(doc["backup"], ensure_ascii=False, indent=2))
print("manifest:", json.dumps(doc["manifest"]), file=sys.stderr)

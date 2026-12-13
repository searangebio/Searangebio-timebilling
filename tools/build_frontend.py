"""Build timebilling/static/index.html from the clean single-file app (frontend/source-v3.html).

Only change: load /static/sync.js before the app script, so the app's existing
`window.claude.use('db')` backend talks to the server instead of browser storage.
"""
import pathlib
import sys

root = pathlib.Path(__file__).resolve().parent.parent
src = (root / "frontend" / "source-v3.html").read_text(encoding="utf-8")
marker = "<script>\n"
i = src.find(marker, src.find("</style>"))
if i < 0 or "window.claude.use('db')" not in src:
    sys.exit("source layout changed; update build_frontend.py")
inject = ('<meta name="theme-color" content="#1e2430">\n'
          '<!--TB_CONFIG-->\n'
          '<script src="/static/sync.js"></script>\n')
out = src[:i] + inject + src[i:]
out = out.replace("<title>", "<title>(Hosted) ", 1) if "<title>" in out else out
(root / "timebilling" / "static" / "index.html").write_text(out, encoding="utf-8")
print("wrote timebilling/static/index.html", len(out), "bytes")

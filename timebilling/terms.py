"""Click-through terms: loads TERMS.md, exposes its version, renders it as safe HTML."""
import html
import os
import re

_PATHS = [os.path.join(os.path.dirname(__file__), "..", "TERMS.md"), os.path.join(os.path.dirname(__file__), "TERMS.md")]


def load_terms():
    for p in _PATHS:
        if os.path.exists(p):
            return open(p, encoding="utf-8").read()
    return "> **Draft, have counsel review before publishing.**\n\n**Terms version:** missing\n\nTERMS.md was not found."


def terms_version(text=None):
    m = re.search(r"\*\*Terms version:\*\*\s*([^\n]+)", text or load_terms())
    return m.group(1).strip() if m else "unversioned"


def _inline(s):
    s = html.escape(s, quote=True)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    return s


def render_html(md):
    """Tiny markdown subset (headings, paragraphs, bullets, blockquote, bold). Everything is escaped first."""
    out, para, items = [], [], []

    def flush():
        nonlocal para, items
        if para:
            out.append("<p>" + _inline(" ".join(para)) + "</p>")
            para = []
        if items:
            out.append("<ul>" + "".join("<li>" + _inline(i) + "</li>" for i in items) + "</ul>")
            items = []

    for line in md.splitlines():
        t = line.strip()
        if not t:
            flush()
        elif t.startswith("#"):
            flush()
            n = min(len(t) - len(t.lstrip("#")), 3)
            out.append(f"<h{n + 1}>" + _inline(t.lstrip("#").strip()) + f"</h{n + 1}>")
        elif t.startswith(">"):
            flush()
            out.append('<div class="draft">' + _inline(t.lstrip("> ").strip()) + "</div>")
        elif t.startswith("- "):
            if para:
                flush()
            items.append(t[2:])
        else:
            if items:
                flush()
            para.append(t)
    flush()
    return "\n".join(out)

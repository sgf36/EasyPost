"""Write site/sitemap.xml from the pages that are actually in site/.

Every indexable page is listed: the English pages at the root and each
translated copy under its language folder. A page that carries
<meta name="robots" content="noindex"> is left out. Each page already
declares its translations with <link rel="alternate" hreflang>, so the
sitemap only has to list them.

lastmod is the date of the last commit that touched the page, so run this
after committing page changes:

    python packaging/build_sitemap.py          # rewrite site/sitemap.xml
    python packaging/build_sitemap.py --check  # exit 1 if it is out of date
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
BASE = "https://easy-post.spencerfields.com/"
NOINDEX = re.compile(r'<meta\s+name="robots"\s+content="[^"]*noindex', re.I)


def last_commit_date(rel: str) -> str:
    out = subprocess.run(
        ["git", "log", "-1", "--format=%cs", "--", f"site/{rel}"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.strip()
    return out


def pages() -> list[str]:
    found = []
    for path in sorted(SITE.rglob("*.html")):
        rel = path.relative_to(SITE).as_posix()
        if rel.startswith("_") or "/_" in rel:
            continue
        if NOINDEX.search(path.read_text(encoding="utf-8", errors="replace")):
            continue
        found.append(rel)
    # English home first, then English pages, then the translations.
    return sorted(found, key=lambda r: (r != "index.html", "/" in r, r))


def build() -> str:
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for rel in pages():
        loc = BASE + ("" if rel == "index.html" else
                      rel[: -len("index.html")] if rel.endswith("/index.html") else rel)
        lines.append("  <url>")
        lines.append(f"    <loc>{loc}</loc>")
        date = last_commit_date(rel)
        if date:
            lines.append(f"    <lastmod>{date}</lastmod>")
        lines.append("  </url>")
    lines.append("</urlset>")
    return "\n".join(lines) + "\n"


def main() -> int:
    xml = build()
    target = SITE / "sitemap.xml"
    if "--check" in sys.argv:
        current = target.read_text(encoding="utf-8") if target.exists() else ""
        if current.replace("\r\n", "\n") != xml:
            print("site/sitemap.xml is out of date: run python packaging/build_sitemap.py")
            return 1
        print(f"site/sitemap.xml is current ({xml.count('<url>')} pages)")
        return 0
    target.write_text(xml, encoding="utf-8", newline="\n")
    print(f"wrote site/sitemap.xml ({xml.count('<url>')} pages)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

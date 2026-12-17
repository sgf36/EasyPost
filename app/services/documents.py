"""Load a label or other hosted file as bytes, without a browser.

Callers preview and save through the in-app document dialog. EasyPost signup,
Paddle checkout and store listings still have to leave the app: those are
other companies' sites, not something this app produces.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

import requests

FETCH_TIMEOUT = 30


@dataclass(frozen=True)
class DocumentBytes:
    data: bytes
    kind: str  # pdf, png, jpeg, zpl, text, bin
    suggested_name: str


def sniff_kind(data: bytes, hint: str = "", name: str = "") -> str:
    head = data.lstrip()[:8]
    if head.startswith(b"%PDF"):
        return "pdf"
    if data.startswith(b"\x89PNG"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    blob = f"{hint} {name}".lower()
    if "zpl" in blob or head.startswith((b"^XA", b"^xa")):
        return "zpl"
    if not data:
        return "bin"
    try:
        data.decode("utf-8")
        return "text"
    except UnicodeDecodeError:
        return "bin"


def _suggested_name(url_or_path: str, kind: str) -> str:
    raw = url_or_path
    if "://" in raw:
        raw = unquote(urlparse(raw).path)
    name = Path(raw).name or "document"
    if "." not in name:
        ext = {"pdf": ".pdf", "png": ".png", "jpeg": ".jpg", "zpl": ".zpl", "text": ".txt"}.get(kind)
        if ext:
            name += ext
    return name


def load_document(url_or_path: str, file_type: str | None = None) -> DocumentBytes:
    """Read a local path or download an http(s) URL. Never opens a browser."""
    path = url_or_path
    if path.startswith("file://"):
        path = url2pathname(urlparse(path).path)
    if path.startswith(("http://", "https://")):
        resp = requests.get(path, timeout=FETCH_TIMEOUT)
        resp.raise_for_status()
        data = resp.content
        hint = file_type or resp.headers.get("Content-Type", "")
    else:
        data = Path(path).read_bytes()
        hint = file_type or ""
    kind = sniff_kind(data, hint=hint, name=path)
    return DocumentBytes(data=data, kind=kind, suggested_name=_suggested_name(path, kind))

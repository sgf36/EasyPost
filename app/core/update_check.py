"""Notify direct-download users when a newer version has been released.

The Microsoft Store and the Mac App Store update their apps themselves, so this
only applies to the direct-download builds — the ``.zip`` and the ``.dmg`` a
user unpacks by hand, which have no auto-update channel. On launch the app asks
the GitHub Releases API for the latest tag and, if it is newer than the running
:data:`app.config.APP_VERSION`, the main window shows a dismissable banner.

Everything here is best-effort and fail-silent: a rate-limited API, no network,
or an unexpected payload simply yields "no update known" rather than an error —
a version check must never get between the user and their app.
"""

from __future__ import annotations

import json
import sys
import urllib.request
from typing import Optional, Tuple

from app.config import APP_VERSION, MAS_BUILD, STORE_BUILD

# The repository's "latest published release" endpoint. Returns the newest
# non-prerelease, non-draft release — exactly what a user should be nudged to.
RELEASES_API = "https://api.github.com/repos/sgf36/EasyPost/releases/latest"

def update_check_supported() -> bool:
    """True only for direct-download builds. The Store and Mac App Store builds
    update through their store, so nudging them to a GitHub download would be
    wrong (and, on the sandboxed MAS build, impossible)."""
    return not (STORE_BUILD or MAS_BUILD)


def _parse_version(text: str) -> Tuple[int, ...]:
    """Turn ``"v1.0.8"`` / ``"1.0.8"`` into ``(1, 0, 8)`` for ordering.

    Tolerant by design: a leading ``v`` is dropped, each dotted part is read up
    to its first non-digit, and anything unparseable in a part becomes 0. A
    malformed tag therefore compares low rather than raising.
    """
    cleaned = text.strip().lstrip("vV")
    parts: list[int] = []
    for chunk in cleaned.split("."):
        digits = ""
        for ch in chunk:
            if ch.isdigit():
                digits += ch
            else:
                break
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)


def _latest_release_payload(timeout: float = 6.0) -> Optional[dict]:
    request = urllib.request.Request(
        RELEASES_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "EasyPostDesktop-update-check",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def latest_release_tag(timeout: float = 6.0) -> Optional[str]:
    """The latest published release's tag (e.g. ``"v1.0.8"``), or None if the
    API could not be reached or returned nothing usable. Never raises."""
    payload = _latest_release_payload(timeout)
    if not payload:
        return None
    tag = payload.get("tag_name")
    return tag if isinstance(tag, str) and tag else None


def _preferred_asset(assets: list) -> Optional[dict]:
    """The zip or dmg for this OS, never the Store MSIX or MAS pkg."""
    named = [
        (str(a.get("name") or ""), a)
        for a in assets
        if isinstance(a, dict) and a.get("browser_download_url")
    ]
    if sys.platform.startswith("win"):
        for name, asset in named:
            lower = name.lower()
            if lower.endswith(".zip") and "windows" in lower:
                return asset
        for name, asset in named:
            if name.lower().endswith(".zip"):
                return asset
    elif sys.platform == "darwin":
        for name, asset in named:
            lower = name.lower()
            if lower.endswith(".dmg") and "mas" not in lower:
                return asset
    return None


def latest_release_asset(timeout: float = 12.0) -> Optional[Tuple[str, str]]:
    """``(filename, download_url)`` for this platform's direct-download build.

    None if the API failed or this OS has no matching asset. Never raises.
    """
    payload = _latest_release_payload(timeout)
    if not payload:
        return None
    asset = _preferred_asset(payload.get("assets") or [])
    if not asset:
        return None
    name = str(asset.get("name") or "EasyPostDesktop-update")
    url = str(asset.get("browser_download_url") or "")
    return (name, url) if url else None


def download_release_asset(url: str, dest: str, timeout: float = 120.0) -> None:
    """Write the GitHub asset at *url* to *dest*. Raises on HTTP errors."""
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "EasyPostDesktop-update-check"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read()
    with open(dest, "wb") as handle:
        handle.write(data)


def check_for_update() -> Optional[str]:
    """Return the latest release tag if it is newer than the running build, or
    None (no update, unsupported build, or the check could not complete).

    Safe to call from a worker thread; it does its own network I/O and swallows
    every failure.
    """
    if not update_check_supported():
        return None
    tag = latest_release_tag()
    if not tag:
        return None
    try:
        if _parse_version(tag) > _parse_version(APP_VERSION):
            return tag
    except Exception:
        return None
    return None

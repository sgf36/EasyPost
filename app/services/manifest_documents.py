"""Download Royal Mail ScanForm PDFs and combine them into one file.

Create Manifest can return two documents (domestic bag and international bag).
The in-app dialog shows those pages as a single PDF and saves that file to
disk, so nothing is opened in a browser.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO

import requests
from pypdf import PdfReader, PdfWriter

FETCH_TIMEOUT = 30


@dataclass(frozen=True)
class CombinedManifest:
    pdf: bytes
    documents: int
    pages: int
    failed: list[str]


def urls_from_scan_forms(scan_forms) -> list[str]:
    return [
        url
        for sf in scan_forms
        if (url := getattr(sf, "form_url", None))
    ]


def fetch_manifest_pdfs(urls: list[str]) -> tuple[list[bytes], list[str]]:
    """Download each ScanForm URL. Returns (pdf_bytes, failed_urls)."""
    pdfs: list[bytes] = []
    failed: list[str] = []
    for url in urls:
        if not url:
            continue
        try:
            resp = requests.get(url, timeout=FETCH_TIMEOUT)
            resp.raise_for_status()
            data = resp.content
        except Exception:
            failed.append(url)
            continue
        if data.lstrip().startswith(b"%PDF"):
            pdfs.append(data)
        else:
            failed.append(url)
    return pdfs, failed


def merge_pdfs(parts: list[bytes]) -> bytes:
    """Concatenate PDF documents in order. Later files append after earlier ones."""
    if not parts:
        raise ValueError("No manifest PDFs to combine.")
    writer = PdfWriter()
    for data in parts:
        writer.append(PdfReader(BytesIO(data)))
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def page_count(pdf: bytes) -> int:
    return len(PdfReader(BytesIO(pdf)).pages)


def combine_manifest_pdfs(urls: list[str]) -> CombinedManifest:
    """Fetch every URL and return one PDF that contains all of their pages."""
    pdfs, failed = fetch_manifest_pdfs(urls)
    if not pdfs:
        raise ValueError("None of the manifest documents could be downloaded.")
    merged = merge_pdfs(pdfs)
    return CombinedManifest(
        pdf=merged,
        documents=len(pdfs),
        pages=page_count(merged),
        failed=failed,
    )

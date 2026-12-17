"""Combining Royal Mail ScanForm PDFs into one in-app document."""

from io import BytesIO

import pytest
from pypdf import PdfReader, PdfWriter

from app.services import manifest_documents as md


def _blank_pdf(pages: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


class _FakeResp:
    def __init__(self, content: bytes, ok: bool = True) -> None:
        self.content = content
        self._ok = ok

    def raise_for_status(self) -> None:
        if not self._ok:
            raise RuntimeError("http 500")


def test_merge_concatenates_pages_in_order():
    a, b = _blank_pdf(1), _blank_pdf(2)
    merged = md.merge_pdfs([a, b])
    assert merged.startswith(b"%PDF")
    assert md.page_count(merged) == 3


def test_merge_empty_raises():
    with pytest.raises(ValueError):
        md.merge_pdfs([])


def test_fetch_splits_pdfs_from_failures(monkeypatch):
    pdf = _blank_pdf()

    def fake_get(url, timeout=None):
        if url == "notpdf":
            return _FakeResp(b"<html>no</html>")
        if url == "http500":
            return _FakeResp(b"", ok=False)
        return _FakeResp(pdf)

    monkeypatch.setattr(md.requests, "get", fake_get)
    pdfs, failed = md.fetch_manifest_pdfs(["ok1", "ok2", "notpdf", "http500", ""])
    assert len(pdfs) == 2
    assert set(failed) == {"notpdf", "http500"}


def test_combine_builds_one_file(monkeypatch):
    monkeypatch.setattr(
        md, "fetch_manifest_pdfs", lambda urls: ([_blank_pdf(), _blank_pdf(2)], [])
    )
    result = md.combine_manifest_pdfs(["dom", "intl"])
    assert result.documents == 2
    assert result.pages == 3
    assert result.failed == []
    assert result.pdf.startswith(b"%PDF")
    assert len(PdfReader(BytesIO(result.pdf)).pages) == 3


def test_combine_raises_when_nothing_fetched(monkeypatch):
    monkeypatch.setattr(md, "fetch_manifest_pdfs", lambda urls: ([], list(urls)))
    with pytest.raises(ValueError):
        md.combine_manifest_pdfs(["a", "b"])


def test_in_app_dialog_constructs_without_network(monkeypatch):
    pytest.importorskip("PySide6.QtPdfWidgets")
    from PySide6.QtWidgets import QApplication
    from app.ui.widgets import manifest_pdf_dialog as mpd

    QApplication.instance() or QApplication([])

    class _FakeTask:
        def __init__(self):
            self.succeeded = self
            self.failed = self

        def connect(self, _fn):
            return None

    monkeypatch.setattr(mpd, "run_async", lambda fn, parent: _FakeTask())
    dlg = mpd.ManifestPdfDialog(["https://example.com/a.pdf"])
    assert not dlg._save_btn.isEnabled()
    dlg.close()


def test_urls_from_scan_forms_skips_blank():
    from types import SimpleNamespace
    from app.services.manifest_documents import urls_from_scan_forms

    forms = [
        SimpleNamespace(form_url="https://a.pdf"),
        SimpleNamespace(form_url=None),
        SimpleNamespace(id="x"),
        SimpleNamespace(form_url="https://b.pdf"),
    ]
    assert urls_from_scan_forms(forms) == ["https://a.pdf", "https://b.pdf"]

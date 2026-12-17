"""In-app document load (labels and PDFs, no browser)."""

from io import BytesIO
from pathlib import Path

import pytest

from app.services import documents as docs


def _png() -> bytes:
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (8, 8), (1, 2, 3)).save(buf, format="PNG")
    return buf.getvalue()


def test_sniff_pdf_png_jpeg_zpl():
    assert docs.sniff_kind(b"%PDF-1.4\n") == "pdf"
    assert docs.sniff_kind(_png()) == "png"
    assert docs.sniff_kind(b"\xff\xd8\xff\xe0rest") == "jpeg"
    assert docs.sniff_kind(b"^XA^FO", name="label.zpl") == "zpl"
    assert docs.sniff_kind(b"hello") == "text"


def test_load_local_png(tmp_path: Path):
    path = tmp_path / "label.png"
    path.write_bytes(_png())
    result = docs.load_document(str(path))
    assert result.kind == "png"
    assert result.suggested_name == "label.png"
    assert result.data.startswith(b"\x89PNG")


def test_load_http_pdf(monkeypatch):
    class _Resp:
        content = b"%PDF-1.4 fake"
        headers = {"Content-Type": "application/pdf"}

        def raise_for_status(self):
            return None

    monkeypatch.setattr(docs.requests, "get", lambda *a, **k: _Resp())
    result = docs.load_document("https://example.com/forms/scan.pdf")
    assert result.kind == "pdf"
    assert result.suggested_name.endswith(".pdf")


def test_open_label_does_not_use_a_browser(monkeypatch):
    pytest.importorskip("PySide6")
    import app.ui.open_file as of

    seen = []
    monkeypatch.setattr(
        of, "show_document", lambda url, file_type=None: seen.append((url, file_type))
    )
    of.open_label("https://example.com/l.png", True)
    of.open_label("https://example.com/l.png", "image/png", False)
    assert seen == [
        ("https://example.com/l.png", None),
        ("https://example.com/l.png", "image/png"),
    ]

"""In-app viewer for Royal Mail manifest PDFs.

Mirrors Export print sheet: a modal dialog with a preview, every page of every
ScanForm in one PDF, and Save PDF… to disk. Nothing is opened in a browser.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.i18n import tr
from app.services.manifest_documents import combine_manifest_pdfs, urls_from_scan_forms
from app.ui.layout import fit_widget_to_screen
from app.ui.widgets.async_worker import run_async


def show_manifest_pdfs(urls: list[str], parent: QWidget | None = None) -> None:
    """Open the combined-manifest dialog. No-op when there is nothing to show."""
    clean = [u for u in urls if u]
    if not clean:
        return
    ManifestPdfDialog(clean, parent).exec()


class ManifestPdfDialog(QDialog):
    def __init__(self, urls: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("manifests.pdf_title"))
        self.setSizeGripEnabled(True)
        fit_widget_to_screen(self, 900, 720, min_w=640, min_h=480)
        self._urls = list(urls)
        self._pdf: bytes | None = None
        self._pages = 0
        self._documents = 0
        self._failed: list[str] = []
        self._pending_task = None
        self._temp_path: str | None = None

        self._info = QLabel(tr("manifests.pdf_loading", count=len(self._urls)))
        self._info.setWordWrap(True)

        self._save_btn = QPushButton(tr("print_sheet.save_button"))
        self._save_btn.setEnabled(False)
        self._save_btn.clicked.connect(self._on_save)
        close_btn = QPushButton(tr("print_sheet.close_button"))
        close_btn.clicked.connect(self.reject)
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_row.addWidget(self._save_btn)
        btn_row.addWidget(close_btn)

        self._document = QPdfDocument(self)
        self._view = QPdfView(self)
        self._view.setDocument(self._document)
        self._view.setPageMode(QPdfView.PageMode.MultiPage)
        self._view.setZoomMode(QPdfView.ZoomMode.FitToWidth)

        preview_group = QGroupBox(tr("manifests.pdf_preview_group"))
        pv = QVBoxLayout()
        pv.addWidget(self._view)
        preview_group.setLayout(pv)

        root = QVBoxLayout(self)
        root.addWidget(self._info)
        root.addWidget(preview_group, stretch=1)
        root.addLayout(btn_row)

        self._start_fetch()

    def _start_fetch(self) -> None:
        urls = list(self._urls)
        self._pending_task = run_async(lambda: combine_manifest_pdfs(urls), self)
        self._pending_task.succeeded.connect(self._on_fetched)
        self._pending_task.failed.connect(self._on_fetch_failed)

    def _on_fetched(self, result) -> None:
        self._pdf = result.pdf
        self._pages = result.pages
        self._documents = result.documents
        self._failed = result.failed
        info = tr(
            "manifests.pdf_info",
            documents=result.documents,
            pages=result.pages,
        )
        if result.failed:
            info += "\n" + tr("manifests.pdf_some_failed", failed=len(result.failed))
        self._info.setText(info)
        self._save_btn.setEnabled(True)
        self._load_preview(result.pdf)

    def _on_fetch_failed(self, exc: Exception) -> None:
        self._info.setText(tr("manifests.pdf_fetch_failed", error=str(exc)))

    def _load_preview(self, pdf: bytes) -> None:
        handle = tempfile.NamedTemporaryFile(
            prefix="easypost-manifest-", suffix=".pdf", delete=False
        )
        handle.write(pdf)
        handle.close()
        self._temp_path = handle.name
        err = self._document.load(self._temp_path)
        if err != QPdfDocument.Error.None_:
            self._info.setText(
                tr("manifests.pdf_fetch_failed", error=str(err))
            )
            self._save_btn.setEnabled(False)

    def _on_save(self) -> None:
        if not self._pdf:
            return
        suggested = "manifests.pdf" if self._documents > 1 else "manifest.pdf"
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("manifests.pdf_save_dialog_title"),
            suggested,
            tr("print_sheet.pdf_filter"),
        )
        if not path:
            return
        try:
            Path(path).write_bytes(self._pdf)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, tr("manifests.pdf_error_title"), str(exc))
            return
        QMessageBox.information(
            self,
            tr("manifests.pdf_saved_title"),
            tr("manifests.pdf_saved_body", pages=self._pages, path=path),
        )
        self.accept()

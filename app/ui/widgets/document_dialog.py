"""In-app preview for a label, PDF or other file the app produced.

Replaces opening the system browser (or Preview via a temp file) for EasyPost
label URLs and saved PDFs. Save PDF… / Save… writes to disk from here.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.i18n import tr
from app.services.documents import DocumentBytes, load_document
from app.ui.layout import fit_widget_to_screen
from app.ui.widgets.async_worker import run_async

_FILTERS = {
    "pdf": "PDF (*.pdf)",
    "png": "PNG (*.png)",
    "jpeg": "JPEG (*.jpg *.jpeg)",
    "zpl": "ZPL (*.zpl)",
    "text": "Text (*.txt)",
}


def show_document(
    url_or_path: str,
    file_type: str | None = None,
    parent: QWidget | None = None,
) -> None:
    if not url_or_path:
        return
    DocumentDialog(url_or_path, file_type=file_type, parent=parent).exec()


class DocumentDialog(QDialog):
    def __init__(
        self,
        url_or_path: str,
        file_type: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("document.title"))
        self.setSizeGripEnabled(True)
        fit_widget_to_screen(self, 880, 700, min_w=520, min_h=400)
        self._source = url_or_path
        self._file_type = file_type
        self._loaded: DocumentBytes | None = None
        self._temp_path: str | None = None
        self._pending_task = None

        self._info = QLabel(tr("document.loading"))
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

        self._stack = QStackedWidget()
        self._pdf_doc = QPdfDocument(self)
        self._pdf_view = QPdfView(self)
        self._pdf_view.setDocument(self._pdf_doc)
        self._pdf_view.setPageMode(QPdfView.PageMode.MultiPage)
        self._pdf_view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        self._image = QLabel()
        self._image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._image_scroll = QScrollArea()
        self._image_scroll.setWidgetResizable(True)
        self._image_scroll.setWidget(self._image)
        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)
        self._stack.addWidget(self._pdf_view)
        self._stack.addWidget(self._image_scroll)
        self._stack.addWidget(self._text)

        preview = QGroupBox(tr("document.preview_group"))
        pv = QVBoxLayout()
        pv.addWidget(self._stack)
        preview.setLayout(pv)

        root = QVBoxLayout(self)
        root.addWidget(self._info)
        root.addWidget(preview, stretch=1)
        root.addLayout(btn_row)

        self._start_load()

    def _start_load(self) -> None:
        source, hint = self._source, self._file_type
        self._pending_task = run_async(lambda: load_document(source, hint), self)
        self._pending_task.succeeded.connect(self._on_loaded)
        self._pending_task.failed.connect(self._on_failed)

    def _on_loaded(self, result: DocumentBytes) -> None:
        self._loaded = result
        self._info.setText(result.suggested_name)
        self._save_btn.setEnabled(True)
        if result.kind == "pdf":
            handle = tempfile.NamedTemporaryFile(
                prefix="easypost-doc-", suffix=".pdf", delete=False
            )
            handle.write(result.data)
            handle.close()
            self._temp_path = handle.name
            err = self._pdf_doc.load(self._temp_path)
            if err != QPdfDocument.Error.None_:
                self._info.setText(tr("document.fetch_failed", error=str(err)))
                self._save_btn.setEnabled(False)
                return
            self._stack.setCurrentWidget(self._pdf_view)
        elif result.kind in ("png", "jpeg"):
            pix = QPixmap()
            pix.loadFromData(result.data)
            self._image.setPixmap(pix)
            self._stack.setCurrentWidget(self._image_scroll)
        else:
            try:
                self._text.setPlainText(result.data.decode("utf-8", errors="replace"))
            except Exception:
                self._text.setPlainText(tr("document.binary_body"))
            self._stack.setCurrentWidget(self._text)

    def _on_failed(self, exc: Exception) -> None:
        self._info.setText(tr("document.fetch_failed", error=str(exc)))

    def _on_save(self) -> None:
        if not self._loaded:
            return
        filt = _FILTERS.get(self._loaded.kind, "")
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("document.save_dialog_title"),
            self._loaded.suggested_name,
            filt,
        )
        if not path:
            return
        try:
            Path(path).write_bytes(self._loaded.data)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, tr("document.error_title"), str(exc))
            return
        QMessageBox.information(
            self,
            tr("document.saved_title"),
            tr("document.saved_body", path=path),
        )
        self.accept()

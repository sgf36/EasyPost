"""Dismissable "a newer version is available" banner (direct-download builds).

Hidden until :meth:`show_update` is called with a release tag. Download saves
the GitHub zip/dmg through a Save dialog inside the app; the website is not
opened. Dismissing records the version in settings so the banner stays quiet
until something newer still ships.
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from app.core.settings import load_settings, save_settings
from app.core.update_check import download_release_asset, latest_release_asset
from app.i18n import tr
from app.ui.widgets.async_worker import run_async

_BANNER_STYLE = (
    "background-color: #2f855a; color: white; padding: 6px 12px;"
)
_LINK_STYLE = (
    "QPushButton { color: white; text-decoration: underline; font-weight: 600; "
    "border: none; background: transparent; padding: 0 6px; }"
)
_CLOSE_STYLE = (
    "QPushButton { color: white; font-weight: 700; border: none; "
    "background: transparent; padding: 0 6px; }"
)


class UpdateBanner(QWidget):
    """A slim green bar shown only when an update is available."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._version = ""
        self._pending_task = None

        self._label = QLabel()
        self._label.setWordWrap(True)

        self._download_btn = QPushButton()
        self._download_btn.setObjectName("updateDownloadButton")
        self._download_btn.setStyleSheet(_LINK_STYLE)
        self._download_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._download_btn.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._download_btn.clicked.connect(self._on_download)

        self._close_btn = QPushButton("×")  # ×
        self._close_btn.setStyleSheet(_CLOSE_STYLE)
        self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_btn.setFixedSize(28, 28)
        self._close_btn.clicked.connect(self._on_dismiss)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self._label, stretch=1)
        layout.addWidget(self._download_btn)
        layout.addWidget(self._close_btn)

        self.setStyleSheet(_BANNER_STYLE)
        self.hide()

    def show_update(self, version: str) -> None:
        """Reveal the banner for ``version`` (a release tag such as ``v1.0.8``),
        unless the user already dismissed this or a newer version."""
        dismissed = load_settings().update_dismissed_version
        if dismissed and not _is_newer(version, dismissed):
            return
        self._version = version
        self._label.setText(tr("update_banner.available", version=_display(version)))
        self._download_btn.setText(tr("update_banner.download"))
        self._close_btn.setToolTip(tr("update_banner.dismiss"))
        self.show()

    def _on_download(self) -> None:
        self._download_btn.setEnabled(False)
        self._pending_task = run_async(latest_release_asset, self)
        self._pending_task.succeeded.connect(self._on_asset_ready)
        self._pending_task.failed.connect(self._on_download_failed)

    def _on_asset_ready(self, asset) -> None:
        self._download_btn.setEnabled(True)
        if not asset:
            QMessageBox.warning(
                self.window(),
                tr("update_banner.error_title"),
                tr("update_banner.no_asset"),
            )
            return
        name, url = asset
        path, _ = QFileDialog.getSaveFileName(
            self.window(),
            tr("update_banner.save_dialog_title"),
            name,
        )
        if not path:
            return
        self._download_btn.setEnabled(False)
        self._pending_task = run_async(
            lambda: download_release_asset(url, path), self
        )
        self._pending_task.succeeded.connect(lambda _=None: self._on_saved(path))
        self._pending_task.failed.connect(self._on_download_failed)

    def _on_saved(self, path: str) -> None:
        self._download_btn.setEnabled(True)
        QMessageBox.information(
            self.window(),
            tr("update_banner.saved_title"),
            tr("update_banner.saved_body", path=path),
        )

    def _on_download_failed(self, exc: Exception) -> None:
        self._download_btn.setEnabled(True)
        QMessageBox.warning(
            self.window(),
            tr("update_banner.error_title"),
            tr("update_banner.download_failed", error=str(exc)),
        )

    def _on_dismiss(self) -> None:
        settings = load_settings()
        settings.update_dismissed_version = self._version
        save_settings(settings)
        self.hide()


def _display(tag: str) -> str:
    """A tag as shown to the user: drop a leading v so "v1.0.8" reads "1.0.8"."""
    return tag.strip().lstrip("vV") or tag


def _is_newer(candidate: str, baseline: str) -> bool:
    from app.core.update_check import _parse_version

    try:
        return _parse_version(candidate) > _parse_version(baseline)
    except Exception:
        return False

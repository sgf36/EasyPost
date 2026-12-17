"""Persistent banner showing the active EasyPost mode (test vs production)."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QSizePolicy, QWidget

from app.config import MODE_PRODUCTION, MODE_TEST
from app.core.client import client_manager
from app.core.credential_store import Credentials, save_credentials
from app.core.license import production_allowed
from app.i18n import tr

_TEST_STYLE = (
    "background-color: #2b6cb0; color: white; padding: 6px 12px; "
    "font-weight: 600;"
)
_PRODUCTION_STYLE = (
    "background-color: #c53030; color: white; padding: 6px 12px; "
    "font-weight: 600;"
)


class ModeBanner(QWidget):
    """Shows which mode is active and lets the user switch, provided a key
    exists for the target mode. Emits mode_changed(str) after a switch.
    """

    mode_changed = Signal(str)
    # Emitted when the user reaches for production but the build isn't licensed.
    # The main window shows the licence gate in response.
    production_locked = Signal()
    # Emitted when production is allowed but no production key is stored. The
    # main window opens Settings at the production key field in response.
    production_key_needed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self._label = QLabel()
        self._label.setWordWrap(True)
        self._selector = QComboBox()
        self._selector.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._selector.addItem(tr("mode_banner.test_mode_item"), MODE_TEST)
        self._selector.addItem(tr("mode_banner.production_mode_item"), MODE_PRODUCTION)
        self._selector.currentIndexChanged.connect(self._on_selection_changed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self._label, stretch=1)
        layout.addWidget(self._selector)

        self.refresh()

    def refresh(self) -> None:
        client_manager.reload()
        mode = client_manager.active_mode
        idx = self._selector.findData(mode)
        if idx >= 0:
            self._selector.blockSignals(True)
            self._selector.setCurrentIndex(idx)
            self._selector.blockSignals(False)
        self._apply_style(mode)

    def _apply_style(self, mode: str) -> None:
        if mode == MODE_PRODUCTION:
            self.setStyleSheet(_PRODUCTION_STYLE)
            self._label.setText(tr("mode_banner.production_label"))
        else:
            self.setStyleSheet(_TEST_STYLE)
            self._label.setText(tr("mode_banner.test_label"))

    def _on_selection_changed(self, _index: int) -> None:
        new_mode = self._selector.currentData()
        creds: Credentials = client_manager.credentials
        if new_mode == MODE_PRODUCTION and not production_allowed():
            # Production needs a licence in this build. Revert to the current
            # mode and let the window offer activation.
            self.refresh()
            self.production_locked.emit()
            return
        if not creds.has_mode(new_mode):
            # No key stored for that mode yet; revert selection, and say why:
            # a selector that silently snaps back reads as broken.
            self.refresh()
            if new_mode == MODE_PRODUCTION:
                self.production_key_needed.emit()
            return
        creds.active_mode = new_mode
        save_credentials(creds)
        client_manager.reload()
        self._apply_style(new_mode)
        self.mode_changed.emit(new_mode)

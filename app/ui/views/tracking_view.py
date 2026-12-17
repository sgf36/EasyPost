"""Tracking: add a tracking number, view status, poll for updates."""

from functools import partial

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.errors import format_api_error
from app.core.webhook_manager import webhook_manager
from app.i18n import tr
from app.services.formatting import display_carrier, display_status
from app.services.tracking import create_tracker, list_trackers, refresh_all_trackers, save_tracker_locally
from app.ui.layout import page_title
from app.ui.widgets.async_worker import run_async
from app.ui.widgets.carrier_combo import CarrierCombo

_COLUMN_KEYS = [
    "tracking.column_tracking_code",
    "tracking.column_carrier",
    "tracking.column_status",
    "tracking.column_est_delivery",
    "tracking.column_last_checked",
]
_POLL_INTERVAL_MS = 5 * 60 * 1000


class TrackingView(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pending_task = None

        # Where a failed background refresh is reported, in place rather than
        # as a modal over whatever the user is doing elsewhere.
        self._status_label = QLabel("")
        self._status_label.setWordWrap(True)
        self._status_label.setVisible(False)

        layout = QVBoxLayout(self)
        layout.addWidget(page_title(tr("tracking.title")))
        layout.addWidget(self._build_add_group())
        layout.addWidget(self._status_label)
        layout.addWidget(self._build_table_group(), stretch=1)

        self.refresh_table()

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._on_poll_tick)
        self._poll_timer.start(_POLL_INTERVAL_MS)

        # Instant refresh when a webhook push update lands (see
        # app/core/webhook_manager.py); polling above stays as the fallback.
        webhook_manager.tracker_updated.connect(lambda _tracking_id: self.refresh_table())

    def _build_add_group(self) -> QGroupBox:
        group = QGroupBox(tr("tracking.add_group_title"))
        self._tracking_code_input = QLineEdit()
        self._tracking_code_input.setPlaceholderText(tr("tracking.tracking_number_placeholder"))
        # Typeable, not a closed menu. EasyPost detects the carrier from the
        # tracking code when this is left blank, and a carrier the local
        # catalogue has not cached is still one the user may name — so the
        # dropdown offers the known names without making them the only ones.
        self._carrier_input = CarrierCombo(free_text=True)
        self._carrier_input.set_placeholder(tr("tracking.carrier_placeholder"))
        self._carrier_input.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._carrier_input.setMaximumWidth(220)
        self._carrier_input.load_catalogue()

        add_btn = QPushButton(tr("tracking.add_button"))
        add_btn.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        add_btn.clicked.connect(self._on_add_clicked)
        self._add_btn = add_btn

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self._tracking_code_input, stretch=1)
        row.addWidget(self._carrier_input)
        row.addWidget(add_btn)
        group.setLayout(row)
        return group

    def _build_table_group(self) -> QGroupBox:
        group = QGroupBox(tr("tracking.table_group_title"))
        columns = [tr(key) for key in _COLUMN_KEYS]
        self._table = QTableWidget(0, len(columns))
        self._table.setHorizontalHeaderLabels(columns)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setWordWrap(False)

        refresh_btn = QPushButton(tr("tracking.refresh_all_button"))
        refresh_btn.clicked.connect(self._refresh_all)
        self._refresh_btn = refresh_btn

        layout = QVBoxLayout()
        layout.addWidget(self._table)
        layout.addWidget(refresh_btn)
        group.setLayout(layout)
        return group

    def _on_add_clicked(self) -> None:
        code = self._tracking_code_input.text().strip()
        carrier = self._carrier_input.current_carrier()
        if not code:
            QMessageBox.warning(
                self,
                tr("tracking.missing_tracking_number_title"),
                tr("tracking.missing_tracking_number_body"),
            )
            return

        self._add_btn.setEnabled(False)
        self._pending_task = run_async(lambda: create_tracker(code, carrier), self)
        self._pending_task.succeeded.connect(self._on_tracker_created)
        self._pending_task.failed.connect(self._on_add_failed)

    def _on_tracker_created(self, tracker) -> None:
        self._add_btn.setEnabled(True)
        save_tracker_locally(tracker)
        self._tracking_code_input.clear()
        self._carrier_input.set_current_carrier("")
        self.refresh_table()

    def _on_add_failed(self, exc: Exception) -> None:
        self._add_btn.setEnabled(True)
        QMessageBox.critical(
            self, tr("tracking.error_title"), tr("tracking.create_tracker_failed", error=format_api_error(exc))
        )

    def _refresh_all(self, *, user_initiated: bool = True) -> None:
        self._refresh_btn.setEnabled(False)
        self._refresh_btn.setText(tr("tracking.refreshing_button"))
        self._pending_task = run_async(refresh_all_trackers, self)
        self._pending_task.succeeded.connect(self._on_refreshed)
        self._pending_task.failed.connect(
            partial(self._on_refresh_failed, user_initiated=user_initiated)
        )

    def _on_poll_tick(self) -> None:
        """The five-minute background refresh. Distinguished from the button so
        a network blip while the user is working in another part of the app does
        not throw a modal dialog over whatever they are doing."""
        self._refresh_all(user_initiated=False)

    def _on_refreshed(self, _trackers) -> None:
        self._refresh_btn.setEnabled(True)
        self._refresh_btn.setText(tr("tracking.refresh_all_button"))
        self._status_label.setVisible(False)
        self.refresh_table()

    def _on_refresh_failed(self, exc: Exception, *, user_initiated: bool = True) -> None:
        self._refresh_btn.setEnabled(True)
        self._refresh_btn.setText(tr("tracking.refresh_all_button"))
        message = tr("tracking.refresh_trackers_failed", error=format_api_error(exc))
        if user_initiated:
            QMessageBox.critical(self, tr("tracking.error_title"), message)
        else:
            # Reported quietly in place; the next tick simply tries again.
            self._status_label.setText(message)
            self._status_label.setVisible(True)

    def refresh_table(self) -> None:
        records = list_trackers()
        self._table.setRowCount(len(records))
        for row, rec in enumerate(records):
            values = [
                rec.tracking_code or "",
                # Trackers store the carrier as the API returns it
                # ("RoyalMailV3"); the shared lookup turns that into the name
                # EasyPost itself publishes.
                display_carrier(rec.carrier or ""),
                # A bare "failure" says a parcel is stuck without saying why;
                # status_detail carries the actual reason ("address_incorrect").
                # display_status translates the status, drops a detail that
                # says nothing, and never prints in_transit at a user.
                display_status(rec.status, rec.status_detail),
                rec.est_delivery_date or "",
                rec.last_checked_at or "",
            ]
            for col, value in enumerate(values):
                self._table.setItem(row, col, QTableWidgetItem(value))

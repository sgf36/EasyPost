"""Connect AI agents over MCP, and approve anything they want to spend.

Two halves. The top connects MCP clients; the bottom is the approval queue,
which is the only place a purchase an agent requested can actually happen.

In Store builds the whole feature is unavailable (see app/config.py:
MCP_SUPPORTED) and this page says so rather than silently hiding.
"""

from __future__ import annotations

import html
import json

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.config import MAS_BUILD, MCP_SUPPORTED
from app.core import mcp_approvals, mcp_clients
from app.core.mcp_relay_client import (
    STATE_CONNECTING,
    STATE_ERROR,
    STATE_RUNNING,
    ai_client_config_json,
    ai_client_url_path_form,
    get_or_create_token,
    regenerate_token,
    relay_client,
    relay_should_run,
)
from app.core.settings import load_settings, save_settings
from app.i18n import tr
from app.ui.layout import configure_form, page_title
from app.services.mcp_runner import (
    ABANDONED_AFTER_SECONDS,
    execute_approved,
    reconcile_unknown_outcomes,
)
from app.ui.theme import DANGER, TEXT_MUTED
from app.ui.widgets.async_worker import run_async

# Offered for the limit currency. Codes, not names: they read the same in every
# locale. A value saved outside this list is kept and added to it.
_LIMIT_CURRENCIES = ("USD", "GBP", "EUR", "CAD", "AUD")


class ConnectAgentsView(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pending_task = None
        self._reconcile_task = None
        self._client_rows: list[tuple] = []

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.addWidget(page_title(tr("connect_agents.title")))

        if not MCP_SUPPORTED:
            layout.addWidget(self._build_unsupported_notice())
            layout.addStretch(1)
        else:
            layout.addWidget(self._build_enable_group())
            if MAS_BUILD:
                # Sandboxed: no local helper and no writing another app's config.
                # AI clients reach the app through the outbound relay instead.
                layout.addWidget(self._build_relay_group())
            else:
                # The local stdio helper is the default here; the relay is an
                # additive opt-in for reaching the app from another machine.
                layout.addWidget(self._build_clients_group())
                layout.addWidget(self._build_manual_group())
                layout.addWidget(self._build_relay_group())
            layout.addWidget(self._build_unknown_group())
            layout.addWidget(self._build_approvals_group())
            layout.addStretch(1)

            # The queue is written by a separate process, so poll rather than
            # relying on a signal that cannot cross the process boundary.
            self._timer = QTimer(self)
            self._timer.setInterval(4000)
            self._timer.timeout.connect(self.refresh_approvals)
            self._timer.start()

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        if MCP_SUPPORTED:
            # No EasyPost call while the window is still being built: the mode
            # and key are not settled yet. The window checks once it has opened.
            self.refresh(check_easypost=False)

    # ------------------------------------------------------------ store build

    def _build_unsupported_notice(self) -> QGroupBox:
        group = QGroupBox(tr("connect_agents.unsupported_title"))
        body = QLabel(tr("connect_agents.unsupported_body"))
        body.setWordWrap(True)
        link = QLabel(tr("connect_agents.unsupported_link"))
        link.setOpenExternalLinks(True)
        link.setWordWrap(True)
        layout = QVBoxLayout()
        layout.addWidget(body)
        layout.addWidget(link)
        group.setLayout(layout)
        return group

    # -------------------------------------------------------- relay (MAS build)

    def _build_relay_group(self) -> QGroupBox:
        group = QGroupBox(tr("connect_agents.relay_group"))
        token = get_or_create_token()
        settings = load_settings()

        # MAS has no local helper, so the relay is the whole story; elsewhere it is
        # an optional remote path alongside the default local helper, framed as such.
        intro = QLabel(tr("connect_agents.relay_intro" if MAS_BUILD
                          else "connect_agents.relay_optin_intro"))
        intro.setWordWrap(True)

        # Non-MAS: a separate opt-in, so the app never opens an outbound relay
        # connection unless the user asks for it. On MAS the relay simply tracks
        # the master "Enable AI agent access" toggle, so no second checkbox.
        self._relay_enabled_check = None
        if not MAS_BUILD:
            self._relay_enabled_check = QCheckBox(tr("connect_agents.relay_enable_label"))
            self._relay_enabled_check.setChecked(settings.mcp_relay_enabled)
            self._relay_enabled_check.setEnabled(settings.mcp_enabled)
            self._relay_enabled_check.toggled.connect(self._on_relay_enable_toggled)

        self._relay_status = QLabel(tr("connect_agents.relay_status_stopped"))
        self._relay_status.setWordWrap(True)
        self._relay_status.setStyleSheet(f"color: {TEXT_MUTED};")
        relay_client.state_changed.connect(self._on_relay_state)

        config_label = QLabel(tr("connect_agents.relay_config_label"))
        config_label.setWordWrap(True)
        self._relay_snippet = QPlainTextEdit()
        self._relay_snippet.setReadOnly(True)
        self._relay_snippet.setPlainText(ai_client_config_json(token))
        self._relay_snippet.setFixedHeight(150)

        url_label = QLabel(tr("connect_agents.relay_url_form_label"))
        url_label.setWordWrap(True)
        self._relay_url = QPlainTextEdit()
        self._relay_url.setReadOnly(True)
        self._relay_url.setPlainText(ai_client_url_path_form(token))
        self._relay_url.setFixedHeight(56)

        warning = QLabel(tr("connect_agents.relay_token_warning"))
        warning.setWordWrap(True)
        warning.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px;")

        copy_btn = QPushButton(tr("connect_agents.copy_button"))
        copy_btn.clicked.connect(self._on_copy_relay)
        regen_btn = QPushButton(tr("connect_agents.relay_regenerate_button"))
        regen_btn.clicked.connect(self._on_regenerate_token)
        buttons = QHBoxLayout()
        buttons.addWidget(copy_btn)
        buttons.addWidget(regen_btn)
        buttons.addStretch(1)

        layout = QVBoxLayout()
        layout.addWidget(intro)
        if self._relay_enabled_check is not None:
            layout.addWidget(self._relay_enabled_check)
        layout.addWidget(self._relay_status)
        layout.addWidget(config_label)
        layout.addWidget(self._relay_snippet)
        layout.addWidget(url_label)
        layout.addWidget(self._relay_url)
        layout.addWidget(warning)
        layout.addLayout(buttons)
        group.setLayout(layout)

        # Bring the connection in line with the build + settings on open.
        self._sync_relay_running()
        return group

    def _on_relay_state(self, state: str, detail: str) -> None:
        if state == STATE_RUNNING:
            text = tr("connect_agents.relay_status_running")
        elif state == STATE_CONNECTING:
            text = tr("connect_agents.relay_status_connecting")
        elif state == STATE_ERROR:
            text = tr("connect_agents.relay_status_error", detail=detail or "")
        else:
            text = tr("connect_agents.relay_status_stopped")
        if hasattr(self, "_relay_status"):
            self._relay_status.setText(text)

    def _sync_relay_running(self) -> None:
        """Bring the outbound relay connection in line with the build + settings
        (see mcp_relay_client.relay_should_run): MAS follows the master AI toggle,
        elsewhere it also needs the remote-access opt-in."""
        if relay_should_run(load_settings()):
            relay_client.start()
        else:
            relay_client.stop()

    def _on_relay_enable_toggled(self, checked: bool) -> None:
        settings = load_settings()
        settings.mcp_relay_enabled = checked
        save_settings(settings)
        self._sync_relay_running()

    def _on_copy_relay(self) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(self._relay_snippet.toPlainText())

    def _on_regenerate_token(self) -> None:
        confirm = QMessageBox.question(
            self,
            tr("connect_agents.relay_regenerate_confirm_title"),
            tr("connect_agents.relay_regenerate_confirm_body"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        token = regenerate_token()
        self._relay_snippet.setPlainText(ai_client_config_json(token))
        self._relay_url.setPlainText(ai_client_url_path_form(token))
        # Reconnect so the relay uses the new token immediately (if running).
        if relay_should_run(load_settings()):
            relay_client.stop()
            relay_client.start()

    # ---------------------------------------------------------------- enable

    def _build_enable_group(self) -> QGroupBox:
        group = QGroupBox(tr("connect_agents.enable_group"))
        settings = load_settings()

        self._enabled_check = QCheckBox(tr("connect_agents.enable_label"))
        self._enabled_check.setChecked(settings.mcp_enabled)
        self._enabled_check.toggled.connect(self._on_settings_changed)

        self._spending_check = QCheckBox(tr("connect_agents.allow_spending_label"))
        self._spending_check.setChecked(settings.mcp_allow_spending)
        self._spending_check.toggled.connect(self._on_settings_changed)

        self._max_purchase = QDoubleSpinBox()
        self._max_purchase.setRange(0, 100000)
        self._max_purchase.setDecimals(2)
        self._max_purchase.setValue(settings.mcp_max_purchase)
        self._max_purchase.valueChanged.connect(self._on_settings_changed)

        self._daily_limit = QDoubleSpinBox()
        self._daily_limit.setRange(0, 1000000)
        self._daily_limit.setDecimals(2)
        self._daily_limit.setValue(settings.mcp_daily_limit)
        self._daily_limit.valueChanged.connect(self._on_settings_changed)

        self._limit_currency = QComboBox()
        current = mcp_approvals.limit_currency(settings)
        codes = list(_LIMIT_CURRENCIES)
        if current not in codes:
            codes.append(current)
        self._limit_currency.addItems(codes)
        self._limit_currency.setCurrentText(current)
        self._limit_currency.currentTextChanged.connect(self._on_settings_changed)

        limits = QFormLayout()
        configure_form(limits)
        limits.addRow(tr("connect_agents.max_purchase_label"), self._max_purchase)
        limits.addRow(tr("connect_agents.daily_limit_label"), self._daily_limit)
        limits.addRow(tr("connect_agents.limit_currency_label"), self._limit_currency)

        explain = QLabel(tr("connect_agents.safety_explainer"))
        explain.setWordWrap(True)
        explain.setStyleSheet(f"color: {TEXT_MUTED};")

        layout = QVBoxLayout()
        layout.addWidget(self._enabled_check)
        layout.addWidget(self._spending_check)
        layout.addLayout(limits)
        layout.addWidget(explain)
        group.setLayout(layout)
        return group

    def _on_settings_changed(self, *_args) -> None:
        settings = load_settings()
        settings.mcp_enabled = self._enabled_check.isChecked()
        settings.mcp_allow_spending = self._spending_check.isChecked()
        settings.mcp_max_purchase = self._max_purchase.value()
        settings.mcp_daily_limit = self._daily_limit.value()
        settings.mcp_limit_currency = self._limit_currency.currentText()
        save_settings(settings)
        self._spending_check.setEnabled(settings.mcp_enabled)
        # The remote-access opt-in only makes sense while AI access is on.
        if getattr(self, "_relay_enabled_check", None) is not None:
            self._relay_enabled_check.setEnabled(settings.mcp_enabled)
        # Bring the relay connection in line whenever the master toggle changes
        # (turning AI access off must also drop any relay connection).
        if hasattr(self, "_relay_status"):
            self._sync_relay_running()

    # --------------------------------------------------------------- clients

    def _build_clients_group(self) -> QGroupBox:
        group = QGroupBox(tr("connect_agents.clients_group"))
        self._clients_layout = QVBoxLayout()
        intro = QLabel(tr("connect_agents.clients_intro"))
        intro.setWordWrap(True)
        layout = QVBoxLayout()
        layout.addWidget(intro)
        layout.addLayout(self._clients_layout)
        group.setLayout(layout)
        return group

    def _populate_clients(self) -> None:
        while self._clients_layout.count():
            item = self._clients_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._client_rows = []

        detected = mcp_clients.detect()
        if not detected:
            none_found = QLabel(tr("connect_agents.no_clients"))
            none_found.setWordWrap(True)
            self._clients_layout.addWidget(none_found)
            return

        for client in detected:
            row = QWidget()
            hbox = QHBoxLayout(row)
            hbox.setContentsMargins(0, 4, 0, 4)

            configured = mcp_clients.is_configured(client)
            status = tr("connect_agents.client_connected") if configured else tr("connect_agents.client_not_connected")
            label = QLabel(f"<b>{client.label}</b> — {status}<br>"
                           f"<span style='color:{TEXT_MUTED};font-size:11px'>{client.config_path}</span>")
            label.setWordWrap(True)

            button = QPushButton(
                tr("connect_agents.disconnect_button") if configured else tr("connect_agents.connect_button")
            )
            button.clicked.connect(
                lambda _checked=False, c=client, was=configured: self._on_toggle_client(c, was)
            )

            hbox.addWidget(label, stretch=1)
            hbox.addWidget(button)
            self._clients_layout.addWidget(row)
            self._client_rows.append((client, button))

    def _on_toggle_client(self, client, was_configured: bool) -> None:
        if was_configured:
            ok, message = mcp_clients.uninstall(client)
        else:
            # Writing into another application's file is worth a beat of
            # deliberation, and the exact path is part of the question.
            confirm = QMessageBox.question(
                self,
                tr("connect_agents.confirm_write_title"),
                tr("connect_agents.confirm_write_body", client=client.label, path=str(client.config_path)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return
            ok, message = mcp_clients.install(client)

        QMessageBox.information(
            self,
            tr("connect_agents.result_title") if ok else tr("common.error"),
            message,
        )
        self._populate_clients()

    # ---------------------------------------------------------------- manual

    def _build_manual_group(self) -> QGroupBox:
        group = QGroupBox(tr("connect_agents.manual_group"))
        intro = QLabel(tr("connect_agents.manual_intro"))
        intro.setWordWrap(True)

        self._snippet = QPlainTextEdit()
        self._snippet.setReadOnly(True)
        self._snippet.setPlainText(mcp_clients.config_snippet())
        self._snippet.setFixedHeight(140)

        copy_btn = QPushButton(tr("connect_agents.copy_button"))
        copy_btn.clicked.connect(self._on_copy)
        save_btn = QPushButton(tr("connect_agents.save_md_button"))
        save_btn.clicked.connect(self._on_save_md)

        buttons = QHBoxLayout()
        buttons.addWidget(copy_btn)
        buttons.addWidget(save_btn)
        buttons.addStretch(1)

        layout = QVBoxLayout()
        layout.addWidget(intro)
        layout.addWidget(self._snippet)
        layout.addLayout(buttons)
        group.setLayout(layout)
        return group

    def _on_copy(self) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(self._snippet.toPlainText())

    def _on_save_md(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, tr("connect_agents.save_md_dialog"), "MCP-SETUP.md",
            tr("connect_agents.md_filter"),
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(mcp_clients.setup_markdown())
            QMessageBox.information(self, tr("connect_agents.result_title"),
                                    tr("connect_agents.saved_md", path=path))
        except OSError as exc:
            QMessageBox.critical(self, tr("common.error"), str(exc))

    # -------------------------------------------------------- unknown outcomes

    def _build_unknown_group(self) -> QGroupBox:
        """Purchases whose buy call failed without saying whether it charged.

        They count against the daily limit and are no longer pending, so they
        left the approval list; with nowhere else to appear, a possible charge
        was invisible. Shown in red, above the queue, until EasyPost settles it.
        """
        self._unknown_group = QGroupBox(tr("connect_agents.unknown_group"))
        intro = QLabel(tr("connect_agents.unknown_intro"))
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color: {DANGER};")
        self._unknown_layout = QVBoxLayout()
        self._unknown_status = QLabel()
        self._unknown_status.setWordWrap(True)
        self._unknown_status.setStyleSheet(f"color: {TEXT_MUTED};")
        self._unknown_status.hide()
        self._check_now = QPushButton(tr("connect_agents.check_now_button"))
        self._check_now.clicked.connect(self.check_unknown_outcomes)
        buttons = QHBoxLayout()
        buttons.addWidget(self._check_now)
        buttons.addStretch(1)

        layout = QVBoxLayout()
        layout.addWidget(intro)
        layout.addLayout(self._unknown_layout)
        layout.addWidget(self._unknown_status)
        layout.addLayout(buttons)
        self._unknown_group.setLayout(layout)
        self._unknown_group.hide()
        return self._unknown_group

    def _render_unknown(self) -> None:
        """Rebuilt from the local table only, so the poll never waits on EasyPost."""
        while self._unknown_layout.count():
            item = self._unknown_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        try:
            unknown = mcp_approvals.list_outcome_unknown(ABANDONED_AFTER_SECONDS)
        except Exception:  # noqa: BLE001 - never let the poller break the page
            unknown = []
        for request in unknown:
            self._unknown_layout.addWidget(self._build_unknown_card(request))
        self._unknown_group.setVisible(bool(unknown))

    def _build_unknown_card(self, request) -> QWidget:
        card = QGroupBox(tr("connect_agents.approval_card_title", action=request.action))
        summary = request.summary or {}
        if summary.get("account_billed"):
            amount_text = tr("create_shipment.billed_to_account")
        else:
            amount_text = f"{summary.get('price', request.amount or '—')} " \
                          f"{summary.get('currency', request.currency or '')}"
        lines = [
            f"<b>{tr('connect_agents.field_carrier')}:</b> {summary.get('carrier', '—')} "
            f"{summary.get('service', '')}",
            f"<b>{tr('connect_agents.field_amount')}:</b> {amount_text}",
            f"<b>{tr('connect_agents.field_to')}:</b> {summary.get('to', '—')}",
            f"<b>{tr('connect_agents.field_mode')}:</b> {request.mode}",
            # The ids are what a person searches their EasyPost account for.
            f"<span style='color:{TEXT_MUTED}'>"
            f"{html.escape(', '.join(str(v) for v in request.args.values()))}</span>",
            f"<b>{tr('connect_agents.field_problem')}:</b> "
            f"{html.escape(request.error or '—')}",
        ]
        detail = QLabel("<br>".join(lines))
        detail.setWordWrap(True)
        detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout = QVBoxLayout()
        layout.addWidget(detail)
        card.setLayout(layout)
        return card

    def check_unknown_outcomes(self) -> None:
        """Ask EasyPost about every unknown purchase, off the UI thread."""
        if self._reconcile_task is not None:
            return
        self._check_now.setEnabled(False)
        self._unknown_status.hide()
        task = run_async(reconcile_unknown_outcomes, self)
        self._reconcile_task = task
        task.succeeded.connect(self._on_reconciled)
        task.failed.connect(self._on_reconcile_failed)

    def _on_reconciled(self, _report) -> None:
        self._reconcile_task = None
        self._check_now.setEnabled(True)
        self.refresh_approvals()

    def _on_reconcile_failed(self, exc) -> None:
        # Nothing was settled, so the list stands; say why it did not change.
        self._reconcile_task = None
        self._check_now.setEnabled(True)
        self._unknown_status.setText(tr("connect_agents.check_failed", error=str(exc)))
        self._unknown_status.show()
        self.refresh_approvals()

    # -------------------------------------------------------------- approvals

    def _build_approvals_group(self) -> QGroupBox:
        group = QGroupBox(tr("connect_agents.approvals_group"))
        intro = QLabel(tr("connect_agents.approvals_intro"))
        intro.setWordWrap(True)
        self._approvals_layout = QVBoxLayout()
        layout = QVBoxLayout()
        layout.addWidget(intro)
        layout.addLayout(self._approvals_layout)
        group.setLayout(layout)
        return group

    def refresh_approvals(self) -> None:
        self._render_unknown()
        while self._approvals_layout.count():
            item = self._approvals_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        try:
            pending = mcp_approvals.list_pending()
        except Exception:  # noqa: BLE001 - never let the poller break the page
            pending = []

        if not pending:
            self._approvals_layout.addWidget(QLabel(tr("connect_agents.no_approvals")))
            return

        for request in pending:
            self._approvals_layout.addWidget(self._build_approval_card(request))

    def _build_approval_card(self, request) -> QWidget:
        card = QGroupBox(tr("connect_agents.approval_card_title", action=request.action))
        summary = request.summary or {}

        # Every value here came from EasyPost via mcp_verify, not from the
        # agent. That is the whole point of the dialog.
        if summary.get("account_billed"):
            # The 0.01 on the rate is a marker, not the price; showing it as an
            # amount is how a tired approver reads a Special Delivery label as
            # costing a penny.
            amount_text = tr("create_shipment.billed_to_account")
        else:
            amount_text = f"{summary.get('price', '—')} {summary.get('currency', '')}"
        lines = [
            f"<b>{tr('connect_agents.field_carrier')}:</b> {summary.get('carrier', '—')} "
            f"{summary.get('service', '')}",
            f"<b>{tr('connect_agents.field_amount')}:</b> {amount_text}",
            f"<b>{tr('connect_agents.field_to')}:</b> {summary.get('to', '—')}",
            f"<b>{tr('connect_agents.field_from')}:</b> {summary.get('from', '—')}",
            f"<b>{tr('connect_agents.field_mode')}:</b> {summary.get('mode', '—')}",
        ]
        detail = QLabel("<br>".join(lines))
        detail.setWordWrap(True)

        provenance = QLabel(tr("connect_agents.verified_note"))
        provenance.setWordWrap(True)
        provenance.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px;")

        unchecked = self._unchecked_reason_text(request, summary.get(mcp_approvals.UNCHECKED_KEY))
        unchecked_label = None
        if unchecked:
            unchecked_label = QLabel(unchecked)
            unchecked_label.setWordWrap(True)
            unchecked_label.setStyleSheet(f"color: {DANGER};")

        approve = QPushButton(tr("connect_agents.approve_button"))
        approve.setObjectName("primary")
        approve.clicked.connect(lambda _c=False, r=request: self._on_approve(r))
        reject = QPushButton(tr("connect_agents.reject_button"))
        reject.clicked.connect(lambda _c=False, r=request: self._on_reject(r))

        buttons = QHBoxLayout()
        buttons.addWidget(approve)
        buttons.addWidget(reject)
        buttons.addStretch(1)

        layout = QVBoxLayout()
        layout.addWidget(detail)
        if unchecked_label is not None:
            layout.addWidget(unchecked_label)
        layout.addWidget(provenance)
        layout.addLayout(buttons)
        card.setLayout(layout)
        return card

    def _unchecked_reason_text(self, request, reason) -> str:
        """Why the spending limits could not check this request, in words."""
        summary = request.summary or {}
        if reason == mcp_approvals.UNCHECKED_ACCOUNT_BILLED:
            return tr("connect_agents.unchecked_account_billed",
                      carrier=summary.get("carrier", "?"))
        if reason == mcp_approvals.UNCHECKED_CURRENCY:
            return tr("connect_agents.unchecked_currency",
                      currency=request.currency or summary.get("currency") or "?",
                      limit_currency=mcp_approvals.limit_currency(load_settings()))
        return ""

    def _on_approve(self, request) -> None:
        reason = (request.summary or {}).get(mcp_approvals.UNCHECKED_KEY)
        if not self._confirm_spend(request, reason):
            return
        self._run_approval(request, acknowledge_unchecked=bool(reason))

    def _confirm_spend(self, request, reason) -> bool:
        summary = request.summary or {}
        if reason:
            # A different question, not a footnote: the person is agreeing to
            # a purchase no limit has measured, and has to be told so.
            body = tr("connect_agents.confirm_unchecked_body",
                      carrier=summary.get("carrier", "?"),
                      mode=summary.get("mode", "?"),
                      reason=self._unchecked_reason_text(request, reason))
        else:
            body = tr("connect_agents.confirm_spend_body",
                      amount=summary.get("price", "?"),
                      currency=summary.get("currency", ""),
                      carrier=summary.get("carrier", "?"),
                      mode=summary.get("mode", "?"))
        confirm = QMessageBox.question(
            self,
            tr("connect_agents.confirm_spend_title"),
            body,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return confirm == QMessageBox.StandardButton.Yes

    def _run_approval(self, request, *, acknowledge_unchecked: bool) -> None:
        self._pending_task = run_async(
            lambda r=request, ack=acknowledge_unchecked: execute_approved(
                r.id, acknowledge_unchecked=ack
            ),
            self,
        )
        self._pending_task.succeeded.connect(self._on_approval_finished)
        self._pending_task.failed.connect(
            lambda exc, r=request: self._on_approval_failed(r, exc)
        )

    def _on_approval_finished(self, result) -> None:
        warning = (result or {}).get("warning")
        if warning:
            QMessageBox.warning(self, tr("connect_agents.result_title"),
                                tr("connect_agents.bought_not_saved", error=warning))
        self.refresh_approvals()

    def _on_approval_failed(self, request, exc) -> None:
        if isinstance(exc, mcp_approvals.CeilingNotChecked):
            # Queued before the reason was recorded on the request, or the
            # limit currency changed since. Nothing was bought; ask properly.
            self.refresh_approvals()
            if self._confirm_spend(request, exc.reason):
                self._run_approval(request, acknowledge_unchecked=True)
            return
        self.refresh_approvals()
        QMessageBox.critical(self, tr("common.error"), str(exc))

    def _on_reject(self, request) -> None:
        # Conditional, so a Reject clicked while that purchase is already
        # running cannot relabel a bought label as rejected.
        mcp_approvals.reject_if_pending(request.id)
        self.refresh_approvals()

    # ----------------------------------------------------------------- public

    def refresh(self, check_easypost: bool = True) -> None:
        if not MCP_SUPPORTED:
            return
        if not MAS_BUILD:
            self._populate_clients()
            self._snippet.setPlainText(mcp_clients.config_snippet())
        self.refresh_approvals()
        if check_easypost:
            # Opening the page is when someone is looking, so it is when an
            # unknown purchase is worth an EasyPost call. Not on the poll.
            self.check_unknown_outcomes()
        self._spending_check.setEnabled(self._enabled_check.isChecked())

"""Application shell: first-run gate, nav sidebar, mode banner, view stack."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import (
    APP_NAME,
    LICENSE_REQUIRED,
    MAS_BUILD,
    MCP_SUPPORTED,
    MODE_PRODUCTION,
    MODE_TEST,
    STORE_BUILD,
)
from app.core.client import client_manager
from app.core.activation import ensure_seat
from app.core.credential_store import load_credentials, save_credentials
from app.core.license import is_licensed, load_active_license, production_allowed
from app.core.settings import load_settings
from app.core.webhook_manager import webhook_manager
from app.i18n import current_locale, tr
from app.ui.views.address_book_view import AddressBookView
from app.ui.views.batch_view import BatchView
from app.ui.views.claims_view import ClaimsView
from app.ui.views.connect_agents_view import ConnectAgentsView
from app.ui.views.create_shipment_view import CreateShipmentView
from app.ui.views.dashboard_view import DashboardView
from app.ui.views.history_view import HistoryView
from app.ui.views.hts_lookup_view import HtsLookupView
from app.ui.views.insurance_view import InsuranceView
from app.ui.views.manifests_view import ManifestsView
from app.ui.views.license_gate import LicenseGate
from app.ui.views.manifests_view import ManifestsView
from app.ui.views.pair_mobile_view import PairMobileView
from app.ui.views.store_unlock import StoreUnlockGate
from app.ui.views.pickups_view import PickupsView
from app.ui.views.reports_view import ReportsView
from app.ui.views.settings_view import SettingsView
from app.ui.views.setup_wizard import SetupWizard
from app.ui.views.tracking_view import TrackingView
from app.ui.widgets.async_worker import run_async
from app.ui.widgets.mode_banner import ModeBanner
from app.ui.widgets.touch_scroll import enable_touch_scrolling_tree
from app.ui.widgets.update_banner import UpdateBanner


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self._size_to_screen()

        self._root_stack = QStackedWidget()
        self.setCentralWidget(self._root_stack)
        self._pending_webhook_task = None
        self._update_check_task = None
        # The update check runs once per launch, not every time the shell is
        # shown (it can be re-shown after the gate/wizard flows).
        self._update_checked = False
        # True while the licence gate is being shown to unlock production
        # (rather than as a first-run wall). Governs where activation returns to.
        self._pending_production = False

        # The Store build unlocks production by buying a Store add-on, not by
        # pasting a key, so it shows a different gate. Both expose the same
        # activated / use_test_requested signals, so nothing downstream changes.
        # Both store channels use the generic StoreUnlockGate (it resolves the
        # right entitlement backend itself); direct-download uses LicenseGate.
        self._license_gate = (
            StoreUnlockGate() if (STORE_BUILD or MAS_BUILD) else LicenseGate()
        )
        self._license_gate.activated.connect(self._on_license_activated)
        self._license_gate.use_test_requested.connect(self._on_use_test_mode)
        self._root_stack.addWidget(self._license_gate)

        self._setup_wizard = SetupWizard()
        # Through the same routing as a launch, not straight into the shell: a
        # production-only setup on a licensed build has to meet the licence gate
        # first, or every call it makes fails with "A licence is required".
        self._setup_wizard.setup_complete.connect(self._route_startup)
        self._root_stack.addWidget(self._setup_wizard)

        # The shell is built the first time it is shown, not here. Every page
        # reads its text once, when it is constructed, so a shell built before
        # the first-run wizard stayed in whatever language the wizard started
        # in, while the language picker on that wizard appeared not to work.
        self._app_shell: QWidget | None = None
        self._shell_locale: str | None = None
        # Shells replaced after a language change. Kept alive rather than
        # deleted: their pages may still own a running network task, and
        # destroying a QThread mid-run aborts the process.
        self._retired_shells: list[QWidget] = []

        client_manager.reload()
        self._route_startup()

        # Enable touchscreen/pen finger-drag scrolling on every scroll area and
        # table in the window built so far (the shell does its own when built).
        # Touch-only, so mouse and two-finger-touchpad scrolling are unchanged.
        enable_touch_scrolling_tree(self)

    def _size_to_screen(self) -> None:
        """Open at a comfortable size that still fits the current screen
        (important on the cloud Mac, whose desktop may be smaller than a
        typical Windows display), then centre the window."""
        preferred_w, preferred_h = 1100, 720
        screen = self.screen()
        if screen is not None:
            available = screen.availableGeometry()
            width = min(preferred_w, available.width() - 80)
            height = min(preferred_h, available.height() - 80)
            self.resize(max(880, width), max(600, height))
            frame = self.frameGeometry()
            frame.moveCenter(available.center())
            self.move(frame.topLeft())
        else:
            self.resize(preferred_w, preferred_h)

    def _ensure_app_shell(self) -> None:
        """Build the shell if it does not exist, or rebuild it if the language
        has changed since it was built (the wizard's picker can change it
        after a shell exists, e.g. when "Continue in test mode" leads back to
        setup)."""
        locale = current_locale()
        if self._app_shell is not None and self._shell_locale == locale:
            return
        old = self._app_shell
        self._app_shell = self._build_app_shell()
        self._shell_locale = locale
        self._root_stack.addWidget(self._app_shell)
        enable_touch_scrolling_tree(self._app_shell)
        if old is not None:
            self._root_stack.removeWidget(old)
            old.hide()
            # Its pages' poll timers would otherwise keep calling EasyPost for
            # screens nobody can see, alongside the new shell's own.
            for timer in old.findChildren(QTimer):
                timer.stop()
            self._retired_shells.append(old)
        # The gate was built with the rest of the window, in the old language.
        self._license_gate._apply_translations()

    def _build_app_shell(self) -> QWidget:
        shell = QWidget()
        outer = QVBoxLayout(shell)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Update-available banner (direct-download builds; hidden until a newer
        # release is found). Above the mode banner so it reads first.
        self._update_banner = UpdateBanner()
        outer.addWidget(self._update_banner)

        self._mode_banner = ModeBanner()
        self._mode_banner.production_locked.connect(self._on_production_locked)
        self._mode_banner.production_key_needed.connect(self._open_production_key_settings)
        self._mode_banner.mode_changed.connect(self._on_mode_changed)
        outer.addWidget(self._mode_banner)

        body = QWidget()
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        self._view_stack = QStackedWidget()
        self._view_stack.setContentsMargins(18, 14, 18, 14)
        self._dashboard_view = DashboardView()
        self._address_book_view = AddressBookView()
        self._create_shipment_view = CreateShipmentView()
        self._tracking_view = TrackingView()
        self._history_view = HistoryView()
        self._insurance_view = InsuranceView()
        self._pickups_view = PickupsView()
        self._claims_view = ClaimsView()
        self._manifests_view = ManifestsView()
        self._batch_view = BatchView()
        self._manifests_view = ManifestsView()
        self._reports_view = ReportsView()
        self._hts_lookup_view = HtsLookupView()
        self._pair_mobile_view = PairMobileView()
        self._connect_agents_view = ConnectAgentsView()
        self._settings_view = SettingsView()

        self._nav = QListWidget()
        self._nav.setObjectName("navSidebar")
        self._nav.setFixedWidth(196)
        self._nav_actions: dict[int, object] = {}
        self._build_nav()
        self._nav.currentRowChanged.connect(self._on_nav_changed)

        body_layout.addWidget(self._nav)
        body_layout.addWidget(self._view_stack, stretch=1)
        outer.addWidget(body, stretch=1)

        self._connect_dashboard()
        self._connect_create_shipment()
        self._select_first_nav_entry()
        return shell

    def _connect_create_shipment(self) -> None:
        # "Track parcel" on a label just bought: the page asks, the window navigates.
        self._create_shipment_view.tracking_requested.connect(
            lambda: self._show_view(self._tracking_view)
        )

    def _connect_dashboard(self) -> None:
        self._dashboard_view.create_shipment_requested.connect(
            lambda: self._show_view(self._create_shipment_view)
        )
        self._dashboard_view.tracking_requested.connect(
            lambda: self._show_view(self._tracking_view)
        )
        self._dashboard_view.history_requested.connect(
            lambda: self._show_view(self._history_view)
        )

    def _show_view(self, view: QWidget) -> None:
        """Open a page by selecting its sidebar entry, so the sidebar highlight
        follows and the page's on-show refresh runs exactly as for a click."""
        for row in range(self._nav.count()):
            index = self._nav.item(row).data(Qt.ItemDataRole.UserRole)
            if index is None:  # a section header
                continue
            holder = self._view_stack.widget(index)
            if (holder.widget() if hasattr(holder, "widget") else holder) is view:
                self._nav.setCurrentRow(row)
                return

    def _nav_sections(self):
        """Sidebar grouped by what the user is trying to do, so the everyday
        shipping flow isn't given the same visual weight as Claims or HTS
        Lookup. Each entry is (label key, view, refresh-on-show callable)."""

        def pickups_refresh() -> None:
            self._pickups_view.refresh_choices()
            self._pickups_view.refresh_scheduled()

        tools_entries = [
            ("main_window.nav_reports", self._reports_view, self._reports_view.refresh),
            ("main_window.nav_hts_lookup", self._hts_lookup_view, None),
            ("main_window.nav_pair_mobile", self._pair_mobile_view, self._pair_mobile_view.refresh),
        ]
        tools_entries += [
            (
                "main_window.nav_connect_agents",
                self._connect_agents_view,
                self._connect_agents_view.refresh,
            ),
            ("main_window.nav_settings", self._settings_view, self._settings_view.refresh),
        ]

        return [
            (
                "main_window.nav_section_shipping",
                [
                    ("main_window.nav_dashboard", self._dashboard_view, self._dashboard_view.refresh),
                    (
                        "main_window.nav_create_shipment",
                        self._create_shipment_view,
                        self._create_shipment_view.refresh_address_choices,
                    ),
                    (
                        "main_window.nav_batch_shipments",
                        self._batch_view,
                        self._batch_view.on_show,
                    ),
                    (
                        "main_window.nav_manifests",
                        self._manifests_view,
                        self._manifests_view.on_show,
                    ),
                    (
                        "main_window.nav_address_book",
                        self._address_book_view,
                        self._address_book_view.refresh_table,
                    ),
                ],
            ),
            (
                "main_window.nav_section_manage",
                [
                    ("main_window.nav_tracking", self._tracking_view, self._tracking_view.refresh_table),
                    ("main_window.nav_history", self._history_view, self._history_view.refresh_table),
                    ("main_window.nav_insurance", self._insurance_view, None),
                    ("main_window.nav_claims", self._claims_view, self._claims_view.refresh_table),
                    ("main_window.nav_manifests", self._manifests_view, self._manifests_view.on_show),
                    ("main_window.nav_pickups", self._pickups_view, pickups_refresh),
                ],
            ),
            (
                "main_window.nav_section_tools",
                tools_entries,
            ),
        ]

    def _build_nav(self) -> None:
        for header_key, entries in self._nav_sections():
            header = QListWidgetItem(tr(header_key))
            # NoItemFlags makes the header unselectable, so it reads as a
            # caption and arrow-key navigation skips straight over it.
            header.setFlags(Qt.ItemFlag.NoItemFlags)
            header.setData(Qt.ItemDataRole.UserRole, None)
            self._nav.addItem(header)
            for label_key, view, on_show in entries:
                # Wrap every page in a resizable scroll area so no view is ever
                # clipped when the window is small: the view expands to fill a
                # large window, and scrolls (rather than truncating) a small one.
                # Navigation stays index-based, so wrapping changes nothing else.
                scroller = QScrollArea()
                scroller.setWidgetResizable(True)
                scroller.setFrameShape(QFrame.Shape.NoFrame)
                scroller.setWidget(view)
                stack_index = self._view_stack.addWidget(scroller)
                item = QListWidgetItem(tr(label_key))
                item.setData(Qt.ItemDataRole.UserRole, stack_index)
                self._nav.addItem(item)
                self._nav_actions[stack_index] = on_show

    def _select_first_nav_entry(self) -> None:
        for row in range(self._nav.count()):
            if self._nav.item(row).data(Qt.ItemDataRole.UserRole) is not None:
                self._nav.setCurrentRow(row)
                return

    def _on_nav_changed(self, row: int) -> None:
        item = self._nav.item(row)
        if item is None:
            return
        stack_index = item.data(Qt.ItemDataRole.UserRole)
        if stack_index is None:  # a section header
            return
        self._view_stack.setCurrentIndex(stack_index)
        on_show = self._nav_actions.get(stack_index)
        if on_show is not None:
            on_show()

    def _on_mode_changed(self, _mode: str) -> None:
        """The mode selector is in the banner, so test/production can be flipped
        without leaving the current page — and every view loads its mode-scoped
        data (saved addresses, shipments, claims) in its on-show refresh. Views
        the user navigates to afterwards are therefore correct, but the one on
        screen at the moment of the switch would keep the previous mode's rows.
        That is not merely stale display: a saved address ID belongs to one
        EasyPost account, so a "Ship from" left over from test mode makes every
        shipment in a production batch fail at creation. Re-run the visible
        view's refresh so the switch takes effect where the user is looking.
        """
        on_show = self._nav_actions.get(self._view_stack.currentIndex())
        if on_show is not None:
            on_show()

    def _route_startup(self) -> None:
        """The app opens free in test mode. Production — real labels, real
        money — needs a licence in direct-download builds: if production is the
        active mode but not unlocked, fall back to free test mode so the app
        still opens, and only show the licence gate when there is no test key to
        fall back to. Then: EasyPost credentials, then the app shell."""
        client_manager.reload()
        creds = client_manager.credentials
        if creds.active_mode == MODE_PRODUCTION and not self._production_ok():
            if creds.has_mode(MODE_TEST):
                creds.active_mode = MODE_TEST
                save_credentials(creds)
                client_manager.reload()
            else:
                self._pending_production = True
                self._show_license_gate()
                return
        if client_manager.credentials.active_key():
            self._show_app_shell()
        else:
            self._root_stack.setCurrentWidget(self._setup_wizard)

    def _production_ok(self) -> bool:
        """Entitled to production right now: a valid licence with a seat
        (direct build), ownership of the Store unlock add-on OR a signed comp
        key (store builds), or no gate at all (dev/unflagged)."""
        if LICENSE_REQUIRED:
            return self._license_ok()
        if STORE_BUILD:
            from app.core.store_entitlement import production_unlocked

            # A signed comp key unlocks production without the Store add-on
            # (kept in step with license.production_allowed). is_licensed is a
            # pure offline signature check — no seat/activation, since a comp
            # key needs no server round-trip.
            return production_unlocked() or is_licensed()
        if MAS_BUILD:
            from app.core.mac_store_entitlement import production_unlocked

            return production_unlocked() or is_licensed()
        return True

    def _license_ok(self) -> bool:
        """A valid key, and a seat on this computer to go with it.

        Someone who bought before tiers existed has the first and not the
        second, so ensure_seat claims one rather than sending them back to the
        activation screen. It is a no-op once a receipt is stored.
        """
        info = load_active_license()
        if info is None:
            return False
        return ensure_seat(info)

    def _on_license_activated(self) -> None:
        """Activation succeeded in the gate. If the gate was shown to unlock
        production (not as a first-run wall), switch into production now."""
        wanted_production = self._pending_production
        if self._pending_production:
            self._pending_production = False
            creds = load_credentials()
            if creds.has_mode(MODE_PRODUCTION):
                creds.active_mode = MODE_PRODUCTION
                save_credentials(creds)
                client_manager.reload()
        self._route_startup()
        # Paid for production but has no production key: without this they
        # land back in test mode with nothing saying what is still missing.
        if (
            wanted_production
            and not load_credentials().has_mode(MODE_PRODUCTION)
            and self._app_shell is not None
            and self._root_stack.currentWidget() is self._app_shell
        ):
            self._open_production_key_settings()

    def _open_production_key_settings(self) -> None:
        """Production was chosen but no production key is stored: open Settings
        at the production key field, with a line saying what to add."""
        self._show_view(self._settings_view)
        self._settings_view.prompt_for_production_key()

    def _on_production_locked(self) -> None:
        """The user reached for production without a licence: offer the gate."""
        self._pending_production = True
        self._show_license_gate()

    def _show_license_gate(self) -> None:
        # Re-read its text: the language may have changed since it was built.
        self._license_gate._apply_translations()
        self._root_stack.setCurrentWidget(self._license_gate)

    def _on_use_test_mode(self) -> None:
        """"Continue in test mode" from the gate: stay free."""
        self._pending_production = False
        creds = load_credentials()
        if creds.has_mode(MODE_TEST):
            if creds.active_mode != MODE_TEST:
                creds.active_mode = MODE_TEST
                save_credentials(creds)
            client_manager.reload()
            self._show_app_shell()
        else:
            # No test key yet — let them add one.
            self._root_stack.setCurrentWidget(self._setup_wizard)

    def _show_app_shell(self) -> None:
        client_manager.reload()
        self._ensure_app_shell()
        self._mode_banner.refresh()
        # The shell's pages were filled when it was built, before _route_startup
        # settled which mode the app opens in, and the Dashboard is on screen
        # the moment this returns. That is a mode switch in all but name, so it
        # gets the same refresh.
        self._on_mode_changed(client_manager.active_mode)
        self._root_stack.setCurrentWidget(self._app_shell)
        self._maybe_resume_webhook()
        self._maybe_resume_relay()
        self._maybe_reconcile_agent_purchases()
        self._maybe_check_update()

    def _maybe_reconcile_agent_purchases(self) -> None:
        """Settle agent purchases whose outcome is unknown, once the mode and
        key are known, and tell the person about any EasyPost cannot settle.

        A purchase that may have been charged must not wait for someone to
        happen to open Connect AI Agents, which most sessions never do.
        """
        if not MCP_SUPPORTED:
            return
        from app.services.mcp_runner import reconcile_unknown_outcomes

        self._reconcile_task = run_async(reconcile_unknown_outcomes, self)
        self._reconcile_task.succeeded.connect(self._on_agent_purchases_reconciled)
        # A failed check settles nothing and leaves the rows as they were; the
        # page lists them and checks again when it is opened.

    def _on_agent_purchases_reconciled(self, report) -> None:
        if not getattr(report, "unresolved", None):
            return
        answer = QMessageBox.question(
            self,
            tr("main_window.unknown_purchases_title"),
            tr("main_window.unknown_purchases_body"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._show_view(self._connect_agents_view)

    def _maybe_check_update(self) -> None:
        """Ask GitHub (once per launch, in the background) whether a newer
        direct-download release exists, and surface the banner if so. Store and
        Mac App Store builds update themselves, so the check no-ops there
        (see app/core/update_check.update_check_supported)."""
        if self._update_checked:
            return
        from app.core.update_check import check_for_update, update_check_supported

        if not update_check_supported():
            return
        self._update_checked = True
        self._update_check_task = run_async(check_for_update, self)
        self._update_check_task.succeeded.connect(self._on_update_check_done)
        # A failed check is a non-event: the banner simply never appears.

    def _on_update_check_done(self, tag) -> None:
        if tag:
            self._update_banner.show_update(tag)

    def _maybe_resume_relay(self) -> None:
        """Reconnect the outbound MCP relay on launch when it should be running,
        so a paired AI client can reach the app without the user first opening
        the Connect-AI-agents view. The relay is outbound-only and opt-in: on the
        MAS build it follows AI access; elsewhere it needs the remote-access
        opt-in too (see mcp_relay_client.relay_should_run)."""
        if not MCP_SUPPORTED:
            return
        from app.core.mcp_relay_client import relay_client, relay_should_run

        if relay_should_run(load_settings()):
            self._pending_relay_task = run_async(relay_client.start, self)

    def ensure_active(self) -> None:
        """Force the window to become the key window and deliver keyboard
        focus to the visible input field.

        macOS Tahoe (26.x) and Golden Gate (27.x) silently prevent windows
        from becoming key on launch.  This method uses every available path:
        Qt-level activation, NSApplication activation, and direct
        NSWindow.makeKeyAndOrderFront to ensure keyboard events arrive.
        """
        self.activateWindow()
        self.raise_()
        handle = self.windowHandle()
        if handle:
            handle.requestActivate()
        try:
            import objc  # type: ignore[import-untyped]

            ns_app = objc.lookUpClass("NSApplication").sharedApplication()
            try:
                ns_app.activate()
            except AttributeError:
                ns_app.activateIgnoringOtherApps_(True)
            ns_window = ns_app.keyWindow() or ns_app.mainWindow()
            if not ns_window:
                windows = ns_app.orderedWindows()
                if windows and windows.count() > 0:
                    ns_window = windows.objectAtIndex_(0)
            if ns_window:
                ns_window.makeKeyAndOrderFront_(None)
        except Exception:
            pass
        current = self._root_stack.currentWidget()
        if current is self._setup_wizard:
            self._setup_wizard.focus_first_field()

    def _maybe_resume_webhook(self) -> None:
        """Re-starts the webhook push-update tunnel on launch if it was
        left enabled last session (see app/core/webhook_manager.py) —
        off by default, opt-in only."""
        # The MAS build never runs the tunnel: the App Sandbox forbids spawning
        # cloudflared / downloading a binary (guideline 2.5.2), so the feature is
        # disabled for MAS v1 and polling remains the fallback (brief §4a). The
        # Settings section that toggles it is hidden there too.
        if MAS_BUILD:
            return
        if load_settings().webhook_enabled:
            self._pending_webhook_task = run_async(webhook_manager.start, self)

"""Layout helpers: action columns, wrapping titles, sidebar width, screen fit.

These catch the class of bug History already documented: Stretch on a column
that holds buttons clips "Request refund" to "uest ref", and a non-wrapping
label sets the minimum width of a whole page.
"""

import pytest
from PySide6.QtWidgets import (
    QApplication,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QPushButton,
    QTableWidget,
    QWidget,
)

from app.ui.layout import (
    configure_action_table,
    configure_form,
    fit_nav_width,
    fit_widget_to_screen,
    page_title,
    size_action_column,
    wrapping_label,
)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_action_column_fits_two_buttons(qapp):
    table = QTableWidget(1, 3)
    table.setHorizontalHeaderLabels(["Tracking", "Status", ""])
    configure_action_table(table, action_col=2, stretch_cols=(1,))
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    refresh = QPushButton("Refresh status")
    cancel = QPushButton("Cancel")
    layout.addWidget(refresh)
    layout.addWidget(cancel)
    table.setCellWidget(0, 2, row)
    table.setColumnWidth(2, 4)
    size_action_column(table, 2)
    assert table.columnWidth(2) >= row.sizeHint().width()
    assert table.rowHeight(0) >= row.sizeHint().height()


def test_action_column_fits_copy_button(qapp):
    table = QTableWidget(1, 2)
    table.setHorizontalHeaderLabels(["HTS", ""])
    configure_action_table(table, action_col=1, stretch_cols=(0,))
    copy = QPushButton("Copy")
    table.setCellWidget(0, 1, copy)
    table.setColumnWidth(1, 4)
    size_action_column(table, 1)
    assert table.columnWidth(1) >= copy.sizeHint().width()


def test_page_title_wraps(qapp):
    label = page_title("Create shipment")
    assert label.wordWrap()
    assert "<h2>" in label.text()


def test_wrapping_label_does_not_force_page_width(qapp):
    label = wrapping_label("A filing window note that would otherwise set the page minimum width.")
    assert label.wordWrap()


def test_nav_grows_for_long_labels_but_caps(qapp):
    nav = QListWidget()
    nav.addItem("Dashboard")
    nav.addItem("Sendungen in einem Durchgang erstellen")
    fit_nav_width(nav)
    assert 196 <= nav.width() <= 280
    assert nav.item(1).toolTip() == nav.item(1).text()


def test_nav_never_narrower_than_minimum(qapp):
    nav = QListWidget()
    nav.addItem("Go")
    fit_nav_width(nav)
    assert nav.width() == 196


def test_fit_widget_to_screen_never_exceeds_the_display(qapp):
    """CI runners (and small laptops) have a short virtual desktop. The helper
    must shrink rather than hang chrome off the edge; on a large display it
    still uses the preferred size."""
    widget = QWidget()
    preferred_w, preferred_h = 900, 720
    margin = 40
    fit_widget_to_screen(widget, preferred_w, preferred_h, min_w=640, min_h=480, margin=margin)
    screen = widget.screen()
    if screen is None:
        assert widget.width() == preferred_w
        assert widget.height() == preferred_h
        return
    available = screen.availableGeometry()
    max_w = max(320, available.width() - margin)
    max_h = max(240, available.height() - margin)
    assert widget.width() == min(preferred_w, max_w)
    assert widget.height() == min(preferred_h, max_h)
    assert widget.width() <= available.width()
    assert widget.height() <= available.height()


def test_form_wraps_long_rows(qapp):
    form = QFormLayout()
    configure_form(form)
    form.addRow("A very long translated field label that should wrap", QLineEdit())
    assert form.rowWrapPolicy() == QFormLayout.RowWrapPolicy.WrapLongRows

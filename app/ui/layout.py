"""Shared layout helpers so buttons, labels and tables fit in every language.

Qt's Stretch / ResizeToContents modes do not measure cell *widgets*, so an
actions column that holds Refresh + Cancel is given the same share as a date
and clips the labels. A non-wrapping QLabel sets the minimum width of a whole
page because every view sits in a QScrollArea with setWidgetResizable(True).
These helpers are the same fixes History and Address Book already apply,
lifted so the rest of the app uses them.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFormLayout,
    QGridLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QSizePolicy,
    QWidget,
)


def page_title(text: str) -> QLabel:
    """An <h2> that wraps, so a long translation does not force a sideways scroll."""
    label = QLabel(f"<h2>{text}</h2>")
    label.setWordWrap(True)
    return label


def wrapping_label(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    return label


def configure_form(form: QFormLayout) -> QFormLayout:
    """Wrap a label onto its own row only when the pair will not fit."""
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
    form.setHorizontalSpacing(12)
    form.setVerticalSpacing(8)
    return form


def wrapping_button_grid(buttons, columns: int = 3) -> QGridLayout:
    """Buttons that wrap instead of setting the page's minimum width."""
    grid = QGridLayout()
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(8)
    grid.setVerticalSpacing(8)
    for index, button in enumerate(buttons):
        grid.addWidget(button, index // columns, index % columns)
    return grid


def configure_action_table(table, *, action_col: int, stretch_cols: tuple[int, ...] = ()) -> None:
    """Text columns size to their heading/content; the actions column is Fixed.

    Stretch on the action column was the defect: it gave Buy / View PDF the
    same share as a date and clipped them. History documents the same bug.
    """
    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    for index in range(table.columnCount()):
        header.setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)
    for index in stretch_cols:
        header.setSectionResizeMode(index, QHeaderView.ResizeMode.Stretch)
    header.setSectionResizeMode(action_col, QHeaderView.ResizeMode.Fixed)


def size_action_column(
    table, col: int, *, padding: int = 12, row_padding: int = 10
) -> None:
    """Widen ``col`` to the widest cell widget and make every row tall enough.

    Qt's ResizeToContents measures the item delegate, not widgets set via
    setCellWidget, so a column holding only buttons otherwise collapses.
    """
    width = 0
    height = 0
    for row in range(table.rowCount()):
        widget = table.cellWidget(row, col)
        if widget is None:
            continue
        widget.adjustSize()
        hint = widget.sizeHint()
        width = max(width, hint.width())
        height = max(height, hint.height())
    if width:
        table.setColumnWidth(col, width + padding)
    if height:
        row_height = height + row_padding
        for row in range(table.rowCount()):
            table.setRowHeight(row, row_height)


def fit_widget_to_screen(
    widget: QWidget,
    preferred_w: int,
    preferred_h: int,
    *,
    min_w: int = 0,
    min_h: int = 0,
    margin: int = 40,
) -> None:
    """Resize so the widget never exceeds the current screen.

    A floor such as 880×600 is applied only when that size still fits; on a
    smaller desktop (cloud Mac, small laptop) the window shrinks instead of
    hanging off the edge.
    """
    screen = widget.screen()
    if screen is None:
        widget.resize(preferred_w, preferred_h)
        if min_w and min_h:
            widget.setMinimumSize(min_w, min_h)
        return
    available = screen.availableGeometry()
    max_w = max(320, available.width() - margin)
    max_h = max(240, available.height() - margin)
    width = min(preferred_w, max_w)
    height = min(preferred_h, max_h)
    if min_w:
        widget.setMinimumWidth(min(min_w, max_w))
    if min_h:
        widget.setMinimumHeight(min(min_h, max_h))
    widget.resize(width, height)
    frame = widget.frameGeometry()
    frame.moveCenter(available.center())
    widget.move(frame.topLeft())


def fit_nav_width(
    nav: QListWidget, *, min_width: int = 196, max_width: int = 280
) -> None:
    """Widen the sidebar to the longest label, then elide anything still too long."""
    hint = nav.sizeHintForColumn(0)
    if hint < 0:
        hint = 0
    # Stylesheet: list padding 8+8, item padding 12+12.
    width = max(min_width, min(max_width, hint + 40))
    nav.setFixedWidth(width)
    nav.setTextElideMode(Qt.TextElideMode.ElideRight)
    nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    nav.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
    for row in range(nav.count()):
        item = nav.item(row)
        if item is not None:
            item.setToolTip(item.text())

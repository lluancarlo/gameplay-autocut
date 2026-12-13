"""The look of the window: dark palette, violet accent, one style sheet, icons, and the few shared pieces.

`apply(app)` sets it all up. Pages use the helpers below instead of style sheets of their own:

  Card(title)                   a boxed group; add to `card.body`
  page_header(title, subtitle)  the heading at the top of a page
  Section(title)                a group that folds away; add to `section.body`
  set_role(button, role)        "primary" (violet), "success" (green) or "danger" (red)
  muted(label)                  secondary text
  icon(name)                    a QtAwesome icon, e.g. icon("fa6s.gear")

The palette matters as much as the sheet: widgets that paint themselves (timeline, player) and sheets
written as palette(mid), palette(alternate-base)... read their colours from it. Item views are left
without `::item` rules on purpose: a rule there would override the colours items are given (yellow =
selected clip).
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_API", "pyside6")      # what qtawesome (through qtpy) binds to

import qtawesome
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QProxyStyle, QStyle, QToolButton, QVBoxLayout, QWidget,
)

WINDOW = "#15161c"        # behind everything
SIDEBAR = "#111218"
SURFACE = "#1e2029"       # cards
BASE = "#12131a"          # inputs, lists, tables
BUTTON = "#282b38"
BUTTON_HOVER = "#323647"
BORDER = "#424658"
BORDER_SOFT = "#2d303d"
TEXT = "#e8e9f0"
MUTED = "#9a9db0"
DISABLED = "#62657a"
ACCENT = "#8b5cf6"
ACCENT_HOVER = "#9d74f8"
ACCENT_PRESSED = "#7546dc"
SUCCESS, SUCCESS_HOVER = "#1f9d55", "#23b262"
DANGER, DANGER_HOVER = "#d63c47", "#e5525c"
ANALYZED = "#3d2a72"      # table rows of the videos in the coach's report


def palette() -> QPalette:
    result = QPalette()
    roles = QPalette.ColorRole
    for role, color in ((roles.Window, WINDOW), (roles.WindowText, TEXT), (roles.Base, BASE),
                        (roles.AlternateBase, SURFACE), (roles.Text, TEXT), (roles.Button, BUTTON),
                        (roles.ButtonText, TEXT), (roles.BrightText, "#ffffff"), (roles.ToolTipBase, SURFACE),
                        (roles.ToolTipText, TEXT), (roles.PlaceholderText, MUTED), (roles.Highlight, ACCENT),
                        (roles.HighlightedText, "#ffffff"), (roles.Link, ACCENT_HOVER),
                        (roles.LinkVisited, ACCENT_HOVER), (roles.Light, BORDER), (roles.Midlight, BORDER_SOFT),
                        (roles.Mid, BORDER), (roles.Dark, "#0c0d11"), (roles.Shadow, "#000000")):
        result.setColor(role, QColor(color))
    for role in (roles.WindowText, roles.Text, roles.ButtonText, roles.HighlightedText):
        result.setColor(QPalette.ColorGroup.Disabled, role, QColor(DISABLED))
    result.setColor(QPalette.ColorGroup.Disabled, roles.Highlight, QColor(BORDER))
    return result


def _role_sheet(role: str, color: str, hover: str) -> str:
    base = f'QPushButton[role="{role}"]'
    return (f"{base} {{ background: {color}; border: 1px solid {color}; color: white; font-weight: 600; }}"
            f"{base}:hover {{ background: {hover}; border-color: {hover}; }}"
            f"{base}:pressed {{ background: {color}; }}"
            f"{base}:disabled {{ background: {BORDER_SOFT}; border-color: {BORDER_SOFT}; color: {DISABLED}; }}")


STYLE = f"""
QToolTip {{ background: {SURFACE}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px 6px; }}

QPushButton {{ background: {BUTTON}; border: 1px solid {BORDER}; border-radius: 6px; padding: 5px 9px; }}
QPushButton:hover {{ background: {BUTTON_HOVER}; }}
QPushButton:pressed {{ background: {BORDER_SOFT}; }}
QPushButton:checked {{ background: {ACCENT_PRESSED}; border-color: {ACCENT}; color: white; }}
QPushButton:focus {{ border-color: {ACCENT}; }}
QPushButton:disabled {{ background: {SURFACE}; border-color: {BORDER_SOFT}; color: {DISABLED}; }}
{_role_sheet("primary", ACCENT, ACCENT_HOVER)}
{_role_sheet("success", SUCCESS, SUCCESS_HOVER)}
{_role_sheet("danger", DANGER, DANGER_HOVER)}

QLineEdit, QPlainTextEdit, QTextEdit {{ background: {BASE}; border: 1px solid {BORDER}; border-radius: 6px;
    padding: 3px 6px; selection-background-color: {ACCENT}; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus {{ border-color: {ACCENT}; }}
QLineEdit:disabled, QPlainTextEdit:disabled {{ color: {DISABLED}; border-color: {BORDER_SOFT}; }}

QLabel[muted="true"] {{ color: {MUTED}; }}
QLabel#pageTitle {{ font-size: 20px; font-weight: 700; }}

QFrame#card {{ background: {SURFACE}; border: 1px solid {BORDER_SOFT}; border-radius: 10px; }}
QLabel#cardTitle {{ font-weight: 700; }}
QLabel#score {{ border: 1px solid {BORDER}; border-radius: 6px; padding: 3px 8px; }}
QLabel#score[role="focus"] {{ border: 2px solid {ACCENT}; padding: 2px 7px; }}
QGroupBox {{ border: 1px solid {BORDER_SOFT}; border-radius: 8px; margin-top: 18px; padding-top: 4px; }}
QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top left; left: 8px; padding: 0 2px;
    font-weight: 700; }}
QToolButton#sectionHeader {{ background: transparent; border: 1px solid transparent; border-radius: 6px;
    padding: 4px 2px; font-weight: 700; }}
QToolButton#sectionHeader:hover {{ background: {BUTTON}; }}
QToolButton#sectionHeader:focus {{ border-color: {ACCENT}; }}

QListWidget, QTableWidget, QTableView, QTreeView {{ border: 1px solid {BORDER_SOFT}; border-radius: 6px;
    gridline-color: {BORDER_SOFT}; }}
QHeaderView::section {{ background: {SURFACE}; border: none; border-right: 1px solid {BORDER_SOFT};
    border-bottom: 1px solid {BORDER}; padding: 5px 6px; font-weight: 600; }}
QTableCornerButton::section {{ background: {SURFACE}; border: none; }}

QProgressBar {{ background: {BASE}; border: 1px solid {BORDER_SOFT}; border-radius: 6px; text-align: center; }}
QProgressBar::chunk {{ background: {ACCENT_PRESSED}; border-radius: 5px; }}

QSlider::groove:horizontal {{ height: 4px; background: {BORDER}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 14px; margin: -5px 0; border-radius: 7px; background: {TEXT}; }}
QSlider::handle:horizontal:disabled {{ background: {DISABLED}; }}
QSlider::sub-page:horizontal:disabled {{ background: {BORDER}; }}

QScrollBar:vertical {{ background: transparent; width: 12px; margin: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 0; }}
QScrollBar::handle {{ background: {BORDER}; border-radius: 4px; margin: 2px; }}
QScrollBar::handle:vertical {{ min-height: 28px; }}
QScrollBar::handle:horizontal {{ min-width: 28px; }}
QScrollBar::handle:hover {{ background: {DISABLED}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

QMenu {{ background: {SURFACE}; border: 1px solid {BORDER}; padding: 4px; }}
QMenu::item {{ padding: 5px 24px; border-radius: 4px; }}
QMenu::item:selected {{ background: {ACCENT_PRESSED}; color: white; }}
QMenu::item:disabled {{ color: {DISABLED}; }}
QMenu::separator {{ height: 1px; background: {BORDER_SOFT}; margin: 4px 6px; }}

QSplitter::handle {{ background: transparent; }}

QWidget#topBar {{ background: {SIDEBAR}; border-bottom: 1px solid {BORDER_SOFT}; }}
QPushButton#topTab {{ background: transparent; border: none; border-bottom: 3px solid transparent;
    border-radius: 0; padding: 9px 18px 6px; color: {MUTED}; font-size: 14px; font-weight: 600; }}
QPushButton#topTab:hover {{ color: {TEXT}; }}
QPushButton#topTab:checked {{ color: {TEXT}; border-bottom-color: {ACCENT}; }}
QWidget#sideBar {{ background: {SIDEBAR}; border-right: 1px solid {BORDER_SOFT}; }}
QPushButton#navItem, QPushButton#navGear {{ background: transparent; border: 1px solid transparent;
    border-radius: 8px; padding: 8px 10px; text-align: left; color: {MUTED}; font-weight: 600; }}
QPushButton#navItem:hover, QPushButton#navGear:hover {{ background: {BUTTON}; color: {TEXT}; }}
QPushButton#navItem:checked {{ background: {ACCENT_PRESSED}; color: white; }}
QPushButton#navItem:focus, QPushButton#navGear:focus {{ border-color: {ACCENT}; }}
QPushButton#navItem:disabled {{ background: transparent; border-color: transparent; color: {DISABLED}; }}
QPushButton#navGear::menu-indicator {{ image: none; width: 0; }}
QStatusBar {{ background: {SIDEBAR}; border-top: 1px solid {BORDER_SOFT}; }}
QStatusBar::item {{ border: none; }}
"""


class _Style(QProxyStyle):
    """Fusion, with check boxes that can be seen on a dark background (its own outline is darker than it)."""

    def drawPrimitive(self, element, option, painter, widget=None) -> None:
        if element not in (QStyle.PrimitiveElement.PE_IndicatorCheckBox,
                           QStyle.PrimitiveElement.PE_IndicatorItemViewItemCheck):
            super().drawPrimitive(element, option, painter, widget)
            return
        on = bool(option.state & QStyle.StateFlag.State_On)
        partly = bool(option.state & QStyle.StateFlag.State_NoChange)
        enabled = bool(option.state & QStyle.StateFlag.State_Enabled)
        fill = (ACCENT if enabled else BORDER) if on or partly else BASE
        side = min(option.rect.width(), option.rect.height()) - 1.0
        box = QRectF(0, 0, side, side)
        box.moveCenter(QRectF(option.rect).center())
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(fill if on or partly else (MUTED if enabled else BORDER)), 1.2))
        painter.setBrush(QColor(fill))
        painter.drawRoundedRect(box, 3, 3)
        painter.setPen(QPen(QColor("#ffffff" if enabled else MUTED), 1.8, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        at = lambda x, y: QPointF(box.left() + box.width() * x, box.top() + box.height() * y)  # noqa: E731
        if on:
            painter.drawPolyline([at(0.22, 0.52), at(0.42, 0.72), at(0.78, 0.3)])
        elif partly:
            painter.drawLine(at(0.25, 0.5), at(0.75, 0.5))
        painter.restore()


def apply(app: QApplication) -> None:
    """Dress the whole application. Safe to call more than once."""
    app.setStyle(_Style("Fusion"))
    app.setPalette(palette())
    app.setStyleSheet(STYLE)


def icon(name: str, color: str = TEXT, **options) -> QIcon:
    """A QtAwesome icon ("fa6s.gear"), greyed when its button is disabled. Needs a QApplication."""
    options.setdefault("color_disabled", DISABLED)
    return qtawesome.icon(name, color=color, **options)


def _restyle(widget: QWidget) -> None:
    widget.style().unpolish(widget)          # a property set after the widget was shown needs this
    widget.style().polish(widget)


def set_role(button: QWidget, role: str) -> QWidget:
    """Colour a button: "primary", "success", "danger", or "" for an ordinary one."""
    button.setProperty("role", role)
    _restyle(button)
    return button


def muted(label: QLabel) -> QLabel:
    label.setProperty("muted", True)
    _restyle(label)
    return label


class Card(QFrame):
    """A boxed group with an optional title. Add to `card.body` (a QVBoxLayout)."""

    def __init__(self, title: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(12, 10, 12, 12)
        self.body.setSpacing(8)
        self.title_label: QLabel | None = None
        if title:
            self.title_label = QLabel(title)
            self.title_label.setObjectName("cardTitle")
            self.body.addWidget(self.title_label)


def page_header(title: str, subtitle: str = "") -> QWidget:
    """A page's heading. `.title_label` and `.subtitle_label` are the labels; `.row` takes extra widgets."""
    header = QWidget()
    header.row = QHBoxLayout(header)
    header.row.setContentsMargins(0, 0, 0, 0)
    text = QVBoxLayout()
    text.setSpacing(2)
    header.title_label = QLabel(title)
    header.title_label.setObjectName("pageTitle")
    text.addWidget(header.title_label)
    header.subtitle_label = muted(QLabel(subtitle))
    header.subtitle_label.setWordWrap(True)
    text.addWidget(header.subtitle_label)
    header.row.addLayout(text, 1)
    header.subtitle_label.setVisible(bool(subtitle))      # once it has a parent: before, it would be a window
    return header


class Section(QWidget):
    """A titled group that folds away, for what is rarely touched. Add to `section.body`.

    Whether it is open is not saved. Never put progress, status or warnings inside one.
    """

    def __init__(self, title: str, expanded: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.header = QToolButton()
        self.header.setObjectName("sectionHeader")
        self.header.setText(title)
        self.header.setCheckable(True)
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        layout.addWidget(self.header)
        self.content = QWidget()
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(8)
        layout.addWidget(self.content)
        self.header.toggled.connect(self._show)
        self.header.setChecked(expanded)
        self._show(expanded)

    def set_expanded(self, on: bool) -> None:
        self.header.setChecked(on)

    def expanded(self) -> bool:
        return self.header.isChecked()

    def _show(self, on: bool) -> None:
        self.header.setIcon(icon("fa6s.chevron-down" if on else "fa6s.chevron-right", MUTED))
        self.content.setVisible(on)

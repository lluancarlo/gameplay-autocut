"""The window's navigation: the section tabs on top, the section's pages in a bar on the left.

Pages are numbered flat, in the order they are added, whatever section they sit in and wherever they
are listed there: the window talks to this like to a QTabWidget (currentIndex, setCurrentIndex,
setTabEnabled, isTabEnabled, currentChanged).
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QPushButton, QStackedWidget, QVBoxLayout, QWidget

from . import theme

SIDE_SHARE, SIDE_MIN, SIDE_MAX = 0.12, 150, 220       # the left bar: a share of the width, within limits


class Navigation(QWidget):
    currentChanged = Signal(int)

    def __init__(self, pages: list[tuple[QWidget, str, str, str]], sections: list[tuple[str, tuple[int, ...]]],
                 start: int, logo=None) -> None:
        """`pages`: (widget, label, icon name, tooltip) in index order. `sections`: (title, indexes as listed).

        `guard(index)`, when set, is asked before the current page is left; False keeps it.
        """
        super().__init__()
        self.guard: Callable[[int], bool] | None = None
        self._sections = [indexes for _title, indexes in sections]
        self._last = [indexes[0] for indexes in self._sections]     # the page last shown in each section
        self._current = start
        self._tips = [tip for _widget, _label, _icon, tip in pages]

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        top = QWidget()
        top.setObjectName("topBar")
        top.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row = QHBoxLayout(top)
        row.setContentsMargins(12, 0, 12, 0)
        row.setSpacing(4)
        if logo is not None:
            picture = QPixmap(str(logo))
            if not picture.isNull():
                mark = QLabel()
                mark.setPixmap(picture.scaledToHeight(26, Qt.TransformationMode.SmoothTransformation))
                row.addWidget(mark)
                row.addSpacing(8)
        self.section_buttons: list[QPushButton] = []
        for number, (title, _indexes) in enumerate(sections):
            button = QPushButton(title)
            button.setObjectName("topTab")
            button.setCheckable(True)
            button.clicked.connect(lambda _on=False, n=number: self._open_section(n))
            self.section_buttons.append(button)
            row.addWidget(button)
        row.addStretch(1)
        outer.addWidget(top)

        middle = QHBoxLayout()
        middle.setSpacing(0)
        self.side = QWidget()
        self.side.setObjectName("sideBar")
        self.side.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        side = QVBoxLayout(self.side)
        side.setContentsMargins(8, 10, 8, 8)
        self.menus = QStackedWidget()
        self.page_buttons: dict[int, QPushButton] = {}
        for indexes in self._sections:
            menu = QWidget()
            column = QVBoxLayout(menu)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(4)
            for index in indexes:
                _widget, label, name, tip = pages[index]
                button = QPushButton(label)
                button.setObjectName("navItem")
                button.setIcon(theme.icon(name))
                button.setIconSize(QSize(16, 16))
                button.setCheckable(True)
                button.setToolTip(tip)
                button.clicked.connect(lambda _on=False, i=index: self._clicked(i))
                self.page_buttons[index] = button
                column.addWidget(button)
            column.addStretch(1)
            self.menus.addWidget(menu)
        side.addWidget(self.menus, 1)
        self.gear = QPushButton("Settings")
        self.gear.setObjectName("navGear")
        self.gear.setIcon(theme.icon("fa6s.gear"))
        self.gear.setIconSize(QSize(16, 16))
        self.gear.setToolTip("Settings, clear cache, about, exit")
        self.gear_menu = QMenu(self.gear)
        self.gear.setMenu(self.gear_menu)
        side.addWidget(self.gear)
        middle.addWidget(self.side)

        self.pages = QStackedWidget()
        for widget, _label, _icon, _tip in pages:
            page = QWidget()                      # the margin around a page, so pages need none of their own
            frame = QVBoxLayout(page)
            frame.setContentsMargins(14, 12, 14, 8)
            frame.addWidget(widget)
            self.pages.addWidget(page)
        self._widgets = [widget for widget, _label, _icon, _tip in pages]
        middle.addWidget(self.pages, 1)
        outer.addLayout(middle, 1)
        self._show()

    # -- the QTabWidget-like face

    def count(self) -> int:
        return len(self._widgets)

    def widget(self, index: int) -> QWidget:
        return self._widgets[index]

    def currentIndex(self) -> int:
        return self._current

    def setCurrentIndex(self, index: int) -> None:
        if index == self._current or not 0 <= index < self.count() or not self.isTabEnabled(index):
            return
        if self.guard is not None and not self.guard(index):
            self._show()
            return
        self._current = index
        self._show()
        self.currentChanged.emit(index)

    def isTabEnabled(self, index: int) -> bool:
        return self.page_buttons[index].isEnabled()

    def setTabEnabled(self, index: int, on: bool, why: str = "") -> None:
        """Lock or unlock a page; `why` is the tooltip while it is locked."""
        button = self.page_buttons[index]
        button.setEnabled(on)
        button.setToolTip(self._tips[index] if on or not why else why)
        self._widgets[index].setEnabled(on)
        if not on and index == self._current:
            # The page on screen was locked: move to one that is open, as a QTabWidget does.
            for other in (i for indexes in self._sections for i in indexes):
                if self.page_buttons[other].isEnabled():
                    self._current = other
                    self._show()
                    self.currentChanged.emit(other)
                    return
        self._show_sections()

    # -- inside

    def _section_of(self, index: int) -> int:
        return next(n for n, indexes in enumerate(self._sections) if index in indexes)

    def _clicked(self, index: int) -> None:
        self._show()          # the click toggled the button: the highlight moves only when the page does
        self.setCurrentIndex(index)

    def _open_section(self, number: int) -> None:
        self._show()
        if number == self._section_of(self._current):
            return
        for index in (self._last[number], *self._sections[number]):
            if self.isTabEnabled(index):
                self.setCurrentIndex(index)
                return

    def _show(self) -> None:
        section = self._section_of(self._current)
        self._last[section] = self._current
        self.menus.setCurrentIndex(section)
        self.pages.setCurrentIndex(self._current)
        for index, button in self.page_buttons.items():
            button.setChecked(index == self._current)
        self._show_sections()

    def _show_sections(self) -> None:
        section = self._section_of(self._current)
        for number, button in enumerate(self.section_buttons):
            button.setChecked(number == section)

    def keyPressEvent(self, event) -> None:
        """Ctrl+Tab and Ctrl+Shift+Tab walk the open pages, as they did with a tab bar."""
        key = event.key()
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier and key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            order = [i for indexes in self._sections for i in indexes]
            step = -1 if key == Qt.Key.Key_Backtab else 1
            at = order.index(self._current)
            for n in range(1, len(order)):
                index = order[(at + step * n) % len(order)]
                if self.isTabEnabled(index):
                    self.setCurrentIndex(index)
                    break
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.side.setFixedWidth(max(SIDE_MIN, min(SIDE_MAX, round(self.width() * SIDE_SHARE))))

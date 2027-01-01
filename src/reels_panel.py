"""The right-hand panel of Edit: framing, the reel's elements, and the properties of one element.

Framing: prefs framing/*, applied live; the tab keeps it with the selected reel (and puts a reel's own back
into the prefs when it is selected), so the next new reel starts from the last one set. Elements (Teaser,
Caption, Title) and all their properties belong to the selected reel and go to its own reel.json (cuts.py);
a reel has none until the user adds them. Every change is saved at once and announced by a signal; the tab
updates the player.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QColorDialog, QComboBox, QDoubleSpinBox, QFontComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QPushButton, QSpinBox, QStackedWidget, QVBoxLayout, QWidget,
)

from . import games, pipeline, reel_elements, theme
from .gui import ZoomBar
from .reel_elements import ReelEdits

KINDS = ("teaser", "caption", "title")
KIND_NAMES = {"teaser": "Teaser", "caption": "Subtitles", "title": "Title"}
DEFAULT_CAM = (0.7, 0.0, 0.3, 0.3)
MIN_CAM_PX = 16              # the smallest webcam box, in pixels of the recording


# --------------------------------------------------------------------------- webcam rectangle helpers


def rect_text(rect) -> str:
    return "" if rect is None else ",".join(f"{v:.4f}" for v in rect)


def parse_rect(text) -> tuple[float, float, float, float] | None:
    try:
        x, y, w, h = (float(v) for v in str(text).split(","))
    except ValueError:
        return None
    return (x, y, w, h) if w > 0 and h > 0 else None


def game_webcam(game_id: str | None):
    try:
        return getattr(games.get(game_id), "webcam", None)
    except Exception:  # noqa: BLE001
        return None


def rect_to_pixels(rect, width: int, height: int) -> tuple[int, int, int, int]:
    """A normalized (x, y, w, h) as whole pixels of a width x height frame."""
    x, y, w, h = rect
    return round(x * width), round(y * height), round(w * width), round(h * height)


def pixels_to_rect(x: int, y: int, w: int, h: int, width: int, height: int) -> tuple[float, float, float, float]:
    """Whole pixels as a normalized rectangle; kept inside the frame, at least MIN_CAM_PX big."""
    w, h = min(max(w, MIN_CAM_PX), width), min(max(h, MIN_CAM_PX), height)
    x, y = min(max(x, 0), width - w), min(max(y, 0), height - h)
    return x / width, y / height, w / width, h / height


class RectSelector(QLabel):
    """One preview frame with a rectangle the user drags (inside) or resizes (bottom-right handle)."""

    changed = Signal()

    def __init__(self, pixmap: QPixmap, rect=None) -> None:
        super().__init__()
        self.setPixmap(pixmap.scaledToWidth(360, Qt.TransformationMode.SmoothTransformation))
        self.setFixedSize(self.pixmap().size())
        self.rect_n = rect or DEFAULT_CAM       # normalized x, y, w, h
        self._drag = None
        self.setMouseTracking(True)             # the cursor follows what is under it, not only while dragging

    def _px(self) -> QRectF:
        x, y, w, h = self.rect_n
        return QRectF(x * self.width(), y * self.height(), w * self.width(), h * self.height())

    def set_rect(self, rect) -> None:
        self.rect_n = rect
        self.update()
        self.changed.emit()

    def _set_px(self, r: QRectF) -> None:
        w, h = min(max(r.width(), 12.0), self.width()), min(max(r.height(), 12.0), self.height())
        x = min(max(r.x(), 0.0), self.width() - w)
        y = min(max(r.y(), 0.0), self.height() - h)
        self.set_rect((x / self.width(), y / self.height(), w / self.width(), h / self.height()))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setPen(QPen(QColor("#ffcc00"), 2))
        r = self._px()
        painter.drawRect(r)
        painter.fillRect(QRectF(r.right() - 8, r.bottom() - 8, 8, 8), QColor("#ffcc00"))

    def set_frame(self, pixmap: QPixmap) -> None:
        """Another picture behind the rectangle (the same size ratio keeps the rectangle where it is)."""
        self.setPixmap(pixmap.scaledToWidth(360, Qt.TransformationMode.SmoothTransformation))
        self.setFixedSize(self.pixmap().size())
        self.update()

    def _hit(self, pos) -> str | None:
        r = self._px()
        if QRectF(r.right() - 14, r.bottom() - 14, 14, 14).contains(pos):
            return "size"
        return "move" if r.contains(pos) else None

    def _cursor_for(self, kind: str | None) -> None:
        shape = {"size": Qt.CursorShape.SizeFDiagCursor, "move": Qt.CursorShape.SizeAllCursor}.get(kind)
        if shape is None:
            self.unsetCursor()
        else:
            self.setCursor(shape)

    def mousePressEvent(self, event) -> None:
        kind = self._hit(event.position())
        if kind:
            self._drag = (kind, event.position(), self._px())
            self._cursor_for(kind)

    def mouseMoveEvent(self, event) -> None:
        if self._drag is None:
            self._cursor_for(self._hit(event.position()))
            return
        kind, start, r = self._drag
        d = event.position() - start
        if kind == "move":
            self._set_px(QRectF(r.x() + d.x(), r.y() + d.y(), r.width(), r.height()))
        else:
            # the corner stays inside the picture: the size is capped by the room right and below the origin
            self._set_px(QRectF(r.x(), r.y(), min(r.width() + d.x(), self.width() - r.x()),
                                min(r.height() + d.y(), self.height() - r.y())))

    def mouseReleaseEvent(self, event) -> None:
        self._drag = None
        self._cursor_for(self._hit(event.position()))


def grab_frame(path, at: float | None = None) -> QPixmap | None:
    """One frame at `at` seconds (the middle of the video when None), or None."""
    try:
        import cv2
        cap = cv2.VideoCapture(str(path))
        if at is None:
            cap.set(cv2.CAP_PROP_POS_FRAMES, cap.get(cv2.CAP_PROP_FRAME_COUNT) / 2)
        else:
            cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, at) * 1000)
        ok, frame = cap.read()
        cap.release()
        if not ok:
            return None
        h, w = frame.shape[:2]
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        return QPixmap.fromImage(QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy())
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- teaser drag


def dragged_span(kind: str, span: tuple[float, float], delta: float,
                 cut: tuple[float, float]) -> tuple[float, float]:
    """The teaser span after the bar was dragged by `delta` seconds from `span`.

    "move" shifts it, keeping its length, inside the cut; "stop" moves the end (the caller clamps the
    length with reel_elements.teaser_span)."""
    t0, t1 = span
    if kind == "move":
        delta = max(cut[0] - t0, min(cut[1] - t1, delta))
        return t0 + delta, t1 + delta
    return t0, t1 + delta


def range_drag(kind: str, span: tuple[float, float], t: float, grab: float, cut: tuple[float, float],
               min_len: float) -> tuple[float, float]:
    """The teaser span after the pointer, at `t` seconds, drags `kind` ("start", "stop" or "move") of `span`.

    `grab` is where inside the span a "move" took hold. Always inside `cut` and at least `min_len` long."""
    t0, t1 = span
    if kind == "start":
        return min(max(t, cut[0]), t1 - min_len), t1
    if kind == "stop":
        return t0, max(min(t, cut[1]), t0 + min_len)
    length = t1 - t0
    t0 = min(max(t - grab, cut[0]), cut[1] - length)
    return t0, t0 + length


class TeaserRange(QWidget):
    """The reel's cut as a bar with the teaser on it: drag its left edge (start), right edge (stop) or body."""

    EDGE_PX = 6
    span_dragged = Signal(float, float, bool)       # start, stop (recording seconds), last call of the drag

    def __init__(self) -> None:
        super().__init__()
        self.cut = (0.0, 1.0)
        self.span: tuple[float, float] | None = None
        self.min_len = 0.5
        self._drag: tuple[str, float] | None = None
        self.setFixedHeight(30)
        self.setMouseTracking(True)

    def set_range(self, cut: tuple[float, float], span: tuple[float, float] | None, min_len: float = 0.5) -> None:
        self.cut, self.span, self.min_len = cut, span, min_len
        self.update()

    def _x(self, t: float) -> float:
        length = max(self.cut[1] - self.cut[0], 1e-6)
        return 4 + (self.width() - 8) * (t - self.cut[0]) / length

    def _t(self, x: float) -> float:
        length = self.cut[1] - self.cut[0]
        return self.cut[0] + (x - 4) / max(1, self.width() - 8) * length

    def hit(self, x: float) -> str | None:
        if self.span is None:
            return None
        a, b = self._x(self.span[0]), self._x(self.span[1])
        if abs(x - a) <= self.EDGE_PX:
            return "start"
        if abs(x - b) <= self.EDGE_PX:
            return "stop"
        return "move" if a < x < b else None

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(QRectF(4, 8, self.width() - 8, 14), QColor(70, 70, 70))
        if self.span is not None:
            a, b = self._x(self.span[0]), self._x(self.span[1])
            painter.fillRect(QRectF(a, 4, max(b - a, 2), 22), QColor(255, 204, 0, 190))
            painter.fillRect(QRectF(a - 2, 2, 4, 26), QColor(255, 204, 0))
            painter.fillRect(QRectF(b - 2, 2, 4, 26), QColor(255, 204, 0))

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        x = event.position().x()
        kind = self.hit(x)
        if kind:
            self._drag = (kind, self._t(x) - self.span[0])
            self._apply(x, False)

    def _apply(self, x: float, last: bool) -> None:
        kind, grab = self._drag
        self.span = range_drag(kind, self.span, self._t(x), grab, self.cut, self.min_len)
        self.update()
        self.span_dragged.emit(*self.span, last)

    def mouseMoveEvent(self, event) -> None:
        x = event.position().x()
        if self._drag is not None:
            self._apply(x, False)
            return
        hit = self.hit(x)
        self.setCursor(Qt.CursorShape.SizeHorCursor if hit in ("start", "stop") else
                       Qt.CursorShape.OpenHandCursor if hit == "move" else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag is not None:
            self._apply(event.position().x(), True)
            self._drag = None


# --------------------------------------------------------------------------- small widgets


class ColorButton(QPushButton):
    """A button painted in the colour it holds; a click opens the colour dialog."""

    changed = Signal()

    def __init__(self, color: str) -> None:
        super().__init__()
        self.color = color
        self.clicked.connect(self._pick)
        self.set_color(color)

    def set_color(self, color: str) -> None:
        self.color = color
        self.setText(color)
        text = "black" if QColor(color).lightness() > 128 else "white"
        self.setStyleSheet(f"QPushButton {{ background: {color}; color: {text}; border: 1px solid #888; padding: 3px; }}")

    def _pick(self) -> None:
        chosen = QColorDialog.getColor(QColor(self.color), self)
        if chosen.isValid():
            self.set_color(chosen.name())
            self.changed.emit()


class StyleForm(QGroupBox):
    """Position, size, colours and font of Subtitles or Title (of the selected reel)."""

    changed = Signal()

    def __init__(self, style: reel_elements.TextStyle) -> None:
        super().__init__("Style")
        form = QFormLayout(self)
        self.x_box = self._spin(form, "X", 0, reel_elements.CANVAS_W, " px", "Centre of the text, on the 1080 x 1920 picture")
        self.y_box = self._spin(form, "Y", 0, reel_elements.CANVAS_H, " px", "Centre of the text, on the 1080 x 1920 picture")
        self.size_box = self._spin(form, "Font size", 8, 400, " px")
        self.color = ColorButton(style.color)
        form.addRow("Font colour", self.color)
        self.border = self._spin(form, "Border size", 0, 40, " px")
        self.border_color = ColorButton(style.border_color)
        form.addRow("Border colour", self.border_color)
        self.font_box = QFontComboBox()
        # The longest font name must not widen the panel.
        self.font_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.font_box.setMinimumContentsLength(8)
        form.addRow("Font", self.font_box)
        self.set_style(style)
        for widget in (self.x_box, self.y_box, self.size_box, self.border):
            widget.valueChanged.connect(self.changed)
        for widget in (self.color, self.border_color):
            widget.changed.connect(self.changed)
        self.font_box.currentFontChanged.connect(lambda _f: self.changed.emit())

    @staticmethod
    def _spin(form: QFormLayout, label: str, low: int, high: int, suffix: str, tip: str = "") -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(low, high)
        spin.setSuffix(suffix)
        spin.setToolTip(tip)
        form.addRow(label, spin)
        return spin

    def set_style(self, style: reel_elements.TextStyle) -> None:
        """Show `style` without announcing a change."""
        for widget in (self.x_box, self.y_box, self.size_box, self.border, self.font_box):
            widget.blockSignals(True)
        self.x_box.setValue(style.x)
        self.y_box.setValue(style.y)
        self.size_box.setValue(style.size)
        self.border.setValue(style.border)
        self.font_box.setCurrentFont(QFont(style.font))
        for widget in (self.x_box, self.y_box, self.size_box, self.border, self.font_box):
            widget.blockSignals(False)
        self.color.set_color(style.color)
        self.border_color.set_color(style.border_color)

    def style(self) -> reel_elements.TextStyle:
        return reel_elements.TextStyle(x=self.x_box.value(), y=self.y_box.value(), size=self.size_box.value(),
                                       color=self.color.color, border=self.border.value(),
                                       border_color=self.border_color.color, font=self.font_box.currentFont().family())


# --------------------------------------------------------------------------- the panel


class ReelsPanel(QWidget):
    """Framing, elements and properties. Signals tell the tab what to redraw."""

    framing_changed = Signal()     # framing prefs changed
    template_changed = Signal()    # a style or the title text changed: repaint the overlay
    pick_requested = Signal()      # "Pick at playhead": the tab answers with pick_at(recording seconds)
    reel_changed = Signal()        # the teaser was added, removed or moved: the reel's pieces changed
    element_selected = Signal()    # another element's properties are shown (current_kind)

    def __init__(self, prefs) -> None:
        super().__init__()
        self.prefs = prefs
        self.game: str | None = None             # the selected reel's game: its styles and its webcam
        self.styles = reel_elements.game_styles(prefs, prefs.get("app/game"))   # what a new caption / title looks like
        self.reels: dict[str, object] = {}       # every reel of the list (cuts.ReelCut) by id, set by the tab
        self.reel = None                         # the selected one
        self._unsaved: set[str] = set()          # ids whose edits are not in their reel.json yet
        self.item: dict | None = None            # the selected reel: id, start, end, best_at, title, ...
        self.source_size: tuple[int, int] | None = None
        self.selector: RectSelector | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        framing = theme.Card("Framing")
        framing.body.addWidget(self._build_framing())
        framing.body.addWidget(self.fine_framing)
        layout.addWidget(framing)
        elements = theme.Card("Elements")                  # the list on the left, its properties on the right
        side = QHBoxLayout()
        elements.body.addLayout(side)
        side.addWidget(self._build_elements(), 2)
        side.addWidget(self._build_properties(), 3)
        layout.addWidget(elements)
        layout.addStretch(1)
        self.set_reel(None)
        self.reload()

    # -- framing

    def _build_framing(self) -> QWidget:
        prefs = self.prefs
        box = QWidget()
        self.framing_form = form = QFormLayout(box)
        form.setContentsMargins(0, 0, 0, 0)
        self.mode = QComboBox()
        self.mode.addItem("Blurred bars", "bars")
        self.mode.addItem("Webcam + gameplay", "webcam")
        self.mode.setItemData(0, "The whole picture, centred, with blurred bars above and below", Qt.ItemDataRole.ToolTipRole)
        self.mode.setItemData(1, "Webcam on top, gameplay below; drag the yellow box over the webcam",
                              Qt.ItemDataRole.ToolTipRole)
        self.mode.setCurrentIndex(max(0, self.mode.findData(prefs.get("framing/mode"))))
        form.addRow("Mode", self.mode)
        self.zoom = ZoomBar(low=0.05, high=2.0, value=prefs.get("framing/zoom"), step=0.05)
        self.zoom.setToolTip("1.0 fills the portrait frame and crops the sides; 0.5 leaves a blurred bar above and below.")
        form.addRow("Zoom", self.zoom)
        self.fine_framing = theme.Section("Position and background")      # set once, rarely touched
        fine_box = QWidget()
        fine = QFormLayout(fine_box)
        fine.setContentsMargins(0, 0, 0, 0)
        self.fine_framing.body.addWidget(fine_box)
        self.offset = QSpinBox()
        self.offset.setRange(-1920, 1920)
        self.offset.setSingleStep(10)
        self.offset.setSuffix(" px")
        self.offset.setValue(prefs.get("framing/offset_y"))
        self.offset.setToolTip("Move the clip up (negative) or down (positive).")
        fine.addRow("Vertical position", self.offset)
        self.opacity = QDoubleSpinBox()
        self.opacity.setRange(0.0, 1.0)
        self.opacity.setSingleStep(0.05)
        self.opacity.setValue(prefs.get("framing/opacity"))
        self.opacity.setToolTip("Brightness of the blurred fill above and below, 0 (black) to 1.")
        fine.addRow("Background", self.opacity)
        self.blur = QDoubleSpinBox()
        self.blur.setRange(0.0, 64.0)
        self.blur.setDecimals(1)
        self.blur.setValue(prefs.get("framing/blur"))
        fine.addRow("Blur", self.blur)
        self.mode.currentIndexChanged.connect(self._framing_edited)
        for widget in (self.zoom, self.offset, self.opacity, self.blur):
            widget.valueChanged.connect(self._framing_edited)

        # webcam: filled in once a reel is picked (set_reel), from its preview
        self.cam_box = QWidget()
        self.cam_layout = QVBoxLayout(self.cam_box)
        self.cam_layout.setContentsMargins(0, 0, 0, 0)
        self.cam_layout.addWidget(QLabel("Webcam"))      # inside the box, over its full width, hidden with it
        cam_row = QHBoxLayout()
        self.cam_spins: dict[str, QSpinBox] = {}
        for name in ("X", "Y", "W", "H"):
            spin = QSpinBox()
            spin.setRange(0, 99999)
            spin.setToolTip(f"{name} of the webcam box, in pixels of the reel's picture")
            spin.valueChanged.connect(self._cam_spin_edited)
            self.cam_spins[name] = spin
            cam_row.addWidget(QLabel(name))
            cam_row.addWidget(spin)
        self.cam_layout.addLayout(cam_row)
        self.reset_cam = QPushButton("Reset to game default")
        self.reset_cam.clicked.connect(self._reset_cam)
        self.cam_layout.addWidget(self.reset_cam)
        form.addRow(self.cam_box)
        self.cam_box.hide()
        self._enable_framing()
        return box

    def _enable_framing(self) -> None:
        mode = self.mode.currentData()
        for widget in (self.zoom, self.offset):
            widget.setEnabled(mode == "bars")
        self.cam_box.setVisible(mode == "webcam" and self.source_size is not None)

    def _framing_edited(self, *_ignored) -> None:
        p = self.prefs
        p.set("framing/mode", self.mode.currentData())
        p.set("framing/zoom", self.zoom.value())
        p.set("framing/offset_y", self.offset.value())
        p.set("framing/opacity", round(self.opacity.value(), 2))
        p.set("framing/blur", round(self.blur.value(), 1))
        self._enable_framing()
        self.framing_changed.emit()

    def _show_cam_spins(self) -> None:
        """The selector's rectangle in the boxes, without announcing a change."""
        values = rect_to_pixels(self.selector.rect_n, *self.source_size)
        for spin, value in zip(self.cam_spins.values(), values):
            spin.blockSignals(True)
            spin.setValue(value)
            spin.blockSignals(False)

    def _cam_dragged(self) -> None:
        """The user moved the box (by drag or by the boxes): only now is a rectangle kept in the prefs."""
        self._show_cam_spins()
        self.prefs.set("framing/cam_rect", rect_text(self.selector.rect_n))
        self._framing_edited()

    def _cam_spin_edited(self, *_ignored) -> None:
        if self.selector is None:
            return
        values = [spin.value() for spin in self.cam_spins.values()]
        self.selector.set_rect(pixels_to_rect(*values, *self.source_size))   # -> _cam_dragged

    def _reset_cam(self) -> None:
        self.prefs.set("framing/cam_rect", "")
        self.selector.set_rect(self._cam_rect())
        self.prefs.set("framing/cam_rect", "")
        self.framing_changed.emit()

    def _cam_rect(self):
        """The saved webcam rectangle, else the game's own, else a corner."""
        game = self.game or self.prefs.get("app/game")
        return parse_rect(self.prefs.get("framing/cam_rect")) or game_webcam(game) or DEFAULT_CAM

    def _set_selector(self, frame: QPixmap | None) -> None:
        if self.selector is not None:
            self.cam_layout.removeWidget(self.selector)
            self.selector.deleteLater()
            self.selector = None
        self.source_size = (frame.width(), frame.height()) if frame is not None and not frame.isNull() else None
        self._enable_framing()
        if self.source_size is None:
            return
        self.selector = RectSelector(frame, self._cam_rect())
        self.selector.changed.connect(self._cam_dragged)
        self.cam_layout.insertWidget(1, self.selector)
        for (name, spin), high in zip(self.cam_spins.items(), (self.source_size[0], self.source_size[1]) * 2):
            spin.blockSignals(True)
            spin.setRange(MIN_CAM_PX if name in "WH" else 0, high)
            spin.blockSignals(False)
        self._show_cam_spins()

    # -- elements

    def _build_elements(self) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        self.element_list = QListWidget()
        self.element_list.setFixedHeight(90)           # three kinds at most; the buttons stay close under it
        self.element_list.currentRowChanged.connect(self._element_selected)
        layout.addWidget(self.element_list)
        row = QHBoxLayout()
        self.add_button = QPushButton("Add")
        self.add_menu = QMenu(self.add_button)
        self.add_button.setMenu(self.add_menu)
        self.remove_button = QPushButton("Remove")
        self.remove_button.clicked.connect(self._remove_element)
        row.addWidget(self.add_button)
        row.addWidget(self.remove_button)
        layout.addLayout(row)
        self.apply_button = QPushButton("Apply to all reels")
        self.apply_button.setToolTip("Give every other reel this reel's elements, styles and teaser transition "
                                     "(not the teaser times, not the title text)")
        self.apply_button.clicked.connect(self.apply_to_all)
        layout.addWidget(self.apply_button)
        layout.addStretch(1)
        return box

    @property
    def template(self) -> reel_elements.Template:
        """The elements of the selected reel (none without a reel)."""
        if self.item is None:
            return reel_elements.Template()
        return reel_elements.reel_template(self.edits.get(self._key()))

    def has(self, kind: str) -> bool:
        return bool(getattr(self.template, kind))

    def _refresh_elements(self, select: str | None = None) -> None:
        """Rebuild the list and the Add menu from the selected reel's elements."""
        self.element_list.blockSignals(True)
        self.element_list.clear()
        for kind in KINDS:
            if self.has(kind):
                item = QListWidgetItem(KIND_NAMES[kind])
                item.setData(Qt.ItemDataRole.UserRole, kind)
                self.element_list.addItem(item)
                if kind == select:
                    self.element_list.setCurrentItem(item)
        self.element_list.blockSignals(False)
        if select is None and self.element_list.count():
            self.element_list.setCurrentRow(0)
        self._element_selected(self.element_list.currentRow())
        self.add_menu.clear()
        for kind in KINDS:
            if not self.has(kind):
                self.add_menu.addAction(KIND_NAMES[kind], lambda k=kind: self.add_element(k))
        self.add_button.setEnabled(self.item is not None and not self.add_menu.isEmpty())
        self.remove_button.setEnabled(self.element_list.count() > 0)
        self.apply_button.setEnabled(self.item is not None and len(self.reels) > 1)

    def current_kind(self) -> str | None:
        item = self.element_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _set_template(self, template: reel_elements.Template) -> None:
        """The selected reel's own elements, saved in the sidecar."""
        self._store(dataclasses.replace(self._edits(), template=template))

    def add_element(self, kind: str) -> None:
        if self.item is None or self.has(kind):
            return
        if kind == "teaser":
            new = dataclasses.replace(self.template, teaser=True)
        else:
            new = dataclasses.replace(self.template, **{kind: self.styles[kind]})
        self._set_template(new)
        self._template_edited(kind, select=kind)

    def _remove_element(self) -> None:
        kind = self.current_kind()
        if kind is None or self.item is None:
            return
        self._set_template(dataclasses.replace(self.template, **{kind: False if kind == "teaser" else None}))
        self._template_edited(kind)

    def _template_edited(self, kind: str, select: str | None = None) -> None:
        """Element `kind` was added or removed: rebuild the list (selecting `select`), announce."""
        self._refresh_elements(select)
        if self.item is not None:
            self._show_teaser()
        if kind == "teaser":
            self.reel_changed.emit()
        self.template_changed.emit()

    def apply_to_all(self) -> None:
        """Every other reel gets this reel's elements, styles and teaser transition (not teaser times, not title text)."""
        if self.item is None:
            return
        mine, template = self._edits(), self.template
        for k in self.reels:
            if k == self._key():
                continue
            other = self.edits.get(k, ReelEdits())
            self._put(k, dataclasses.replace(other, template=dataclasses.replace(template),
                                             transition=mine.transition, fade_s=mine.fade_s), save=False)
        self._save()
        self.template_changed.emit()

    # -- properties

    def _build_properties(self) -> QWidget:
        self.stack = QStackedWidget()
        self.empty_label = theme.muted(QLabel())
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.empty_label.setWordWrap(True)
        self.stack.addWidget(self.empty_label)                                # 0: nothing selected
        self.teaser_group = QGroupBox("Teaser")                                # 1: teaser
        form = QFormLayout(self.teaser_group)
        self.teaser_range = TeaserRange()
        self.teaser_range.setToolTip("The reel's cut. Drag the yellow edges to set where the teaser starts and stops, "
                                     "or its body to move it.")
        self.teaser_range.span_dragged.connect(self._range_dragged)
        form.addRow(self.teaser_range)
        self.teaser_start = self._seconds_box("Where the teaser starts, in seconds from the start of the reel's cut")
        self.teaser_stop = self._seconds_box("Where the teaser stops, in seconds from the start of the reel's cut")
        form.addRow("Start", self.teaser_start)
        form.addRow("Stop", self.teaser_stop)
        self.teaser_pick = QPushButton("Pick at playhead")
        self.teaser_pick.setToolTip("Start the teaser where the preview is now, keeping its length")
        self.teaser_pick.clicked.connect(self.pick_requested.emit)
        form.addRow("", self.teaser_pick)
        self.teaser_transition = QComboBox()
        self.teaser_transition.addItems(["Fade", "Cut"])
        self.teaser_transition.setToolTip("How the teaser gives way to the clip: a fade, or a dry cut")
        self.teaser_fade = self._seconds_box("Seconds of the fade (only for Fade)")
        self.teaser_fade.setRange(0.0, 5.0)
        form.addRow("Transition", self.teaser_transition)
        form.addRow("Fade length", self.teaser_fade)
        self.teaser_auto = QPushButton("Automatic (best moment)")
        self.teaser_auto.setToolTip("Back to the best moment, with the default transition")
        self.teaser_auto.clicked.connect(self._teaser_auto)
        form.addRow("", self.teaser_auto)
        self.teaser_start.valueChanged.connect(self._start_edited)
        self.teaser_stop.valueChanged.connect(self._stop_edited)
        self.teaser_transition.currentIndexChanged.connect(self._transition_edited)
        self.teaser_fade.valueChanged.connect(self._transition_edited)
        self.stack.addWidget(self._page(self.teaser_group))
        self.caption_form = StyleForm(reel_elements.CAPTION_DEFAULT)           # 2: caption
        self.caption_form.changed.connect(lambda: self._style_edited("caption"))
        self.stack.addWidget(self._page(self.caption_form))
        self.title_form = StyleForm(reel_elements.TITLE_DEFAULT)               # 3: title
        self.title_form.changed.connect(lambda: self._style_edited("title"))
        self.title_group = QGroupBox("Title text")
        row = QHBoxLayout(self.title_group)
        self.title_edit = QLineEdit()
        self.title_edit.setToolTip("The text of this reel's title. Empty: the reel's own title.")
        self.title_edit.textEdited.connect(self._title_edited)
        self.title_reset = QPushButton("Reset")
        self.title_reset.clicked.connect(self._title_reset)
        row.addWidget(QLabel("Text"))
        row.addWidget(self.title_edit, 1)
        row.addWidget(self.title_reset)
        self.stack.addWidget(self._page(self.title_form, self.title_group))
        return self.stack

    @staticmethod
    def _page(*widgets: QWidget) -> QWidget:
        """One page of the properties stack: the widgets on top of each other, spare room below."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        for widget in widgets:
            layout.addWidget(widget)
        layout.addStretch(1)
        return page

    @staticmethod
    def _seconds_box(tip: str) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(0.0, 999999.0)
        spin.setDecimals(2)
        spin.setSingleStep(0.1)
        spin.setSuffix(" s")
        spin.setKeyboardTracking(False)       # apply when the typing is done, not at every key
        spin.setToolTip(tip)
        return spin

    def _element_selected(self, _row: int) -> None:
        self.empty_label.setText("Select an element." if self.element_list.count() else "Add an element to set it up.")
        self.stack.setCurrentIndex({None: 0, "teaser": 1, "caption": 2, "title": 3}[self.current_kind()])
        self.element_selected.emit()

    def _style_edited(self, kind: str) -> None:
        form = self.caption_form if kind == "caption" else self.title_form
        if self.item is not None:
            self._set_template(dataclasses.replace(self.template, **{kind: form.style()}))
            self.template_changed.emit()

    # -- per-reel data

    @property
    def edits(self) -> dict[str, ReelEdits]:
        """Every listed reel's edits, by reel id."""
        return {k: reel.edits for k, reel in self.reels.items()}

    def _edits(self) -> ReelEdits:
        return self.edits.get(self._key(), ReelEdits())

    def _key(self) -> str:
        return self.item["id"]

    def _store(self, edits: ReelEdits) -> None:
        self._put(self._key(), edits)

    def _put(self, key: str, edits: ReelEdits, save: bool = True) -> None:
        reel = self.reels.get(key)
        if reel is None:
            return
        reel.edits = edits
        reel.edited_at = datetime.now().isoformat(timespec="seconds")
        self._unsaved.add(key)
        if save:
            self._save()

    def _save(self) -> None:
        """Each changed reel's edits into its own reel.json."""
        for key in list(self._unsaved):
            try:
                self.reels[key].save()
            except (OSError, KeyError):
                pass            # a read-only folder: the edits last for this session
            self._unsaved.discard(key)

    def teaser_span(self) -> tuple[float, float] | None:
        """The teaser of the selected reel in recording seconds, None without the element."""
        if self.item is None or not self.template.teaser:
            return None
        best = pipeline.plan_pieces(self.item)[0]
        return reel_elements.teaser_span(self.item["start"], self.item["end"], best, self.edits.get(self._key()))
    def title_text(self) -> str:
        return (self._edits().title if self.item else None) or (self.item or {}).get("title", "")

    def set_span(self, span: tuple[float, float], final: bool = True) -> None:
        """A new teaser span (from the fields or the bar): clamped and shown. final=False (mid drag):
        kept in memory only; the drag's last call saves it and announces it."""
        if self.item is None:
            return
        edits = dataclasses.replace(self._edits(), teaser=span)
        best = pipeline.plan_pieces(self.item)[0]
        edits.teaser = reel_elements.teaser_span(self.item["start"], self.item["end"], best, edits)
        if final:
            self._store(edits)
        else:
            self._put(self._key(), edits, save=False)
        self._show_teaser()
        if final:
            self.reel_changed.emit()

    def _range_dragged(self, start: float, stop: float, last: bool) -> None:
        self.set_span((start, stop), final=last)

    def _start_edited(self, start: float) -> None:
        """Start typed (seconds into the cut): Stop stays, unless Start passes it; then the teaser keeps its length."""
        span = self.teaser_span()
        if span is not None:
            start += self.item["start"]
            if start < span[1]:
                self.set_span((start, span[1]))
            else:
                self.pick_at(start)

    def _stop_edited(self, stop: float) -> None:
        span = self.teaser_span()
        if span is not None:
            self.set_span((span[0], stop + self.item["start"]))

    def pick_at(self, t: float) -> None:
        """Start the teaser at `t` (recording seconds), keeping its length, pulled back inside the cut."""
        span = self.teaser_span()
        if span is not None:
            t = min(t, self.item["end"] - (span[1] - span[0]))
            self.set_span((t, t + span[1] - span[0]))

    def _transition_edited(self, *_ignored) -> None:
        if self.item is None:
            return
        cut = self.teaser_transition.currentText() == "Cut"
        fade = self.teaser_fade.value()
        self.teaser_fade.setEnabled(not cut)
        self._store(dataclasses.replace(self._edits(), transition="cut" if cut else None,
                                        fade_s=None if abs(fade - reel_elements.default_fade()) < 1e-6 else fade))
        self.reel_changed.emit()

    def _teaser_auto(self) -> None:
        if self.item is None:
            return
        self._store(dataclasses.replace(self._edits(), teaser=None, transition=None, fade_s=None))
        self._show_teaser()
        self.reel_changed.emit()

    def _show_teaser(self) -> None:
        span = self.teaser_span()
        edits = self._edits() if self.item else ReelEdits()
        origin = self.item["start"] if self.item else 0.0          # the fields count from the start of the cut
        cut = (origin, self.item["end"]) if self.item else (0.0, 1.0)
        self.teaser_range.set_range(cut, span, reel_elements.teaser_limits()[0])
        for spin, value in zip((self.teaser_start, self.teaser_stop, self.teaser_fade),
                               (*((s - origin for s in span) if span else (0.0, 0.0)),
                                edits.fade_s if edits.fade_s is not None else reel_elements.default_fade())):
            spin.blockSignals(True)
            if spin is not self.teaser_fade:
                spin.setMaximum(cut[1] - cut[0])
            spin.setValue(value)
            spin.blockSignals(False)
        self.teaser_transition.blockSignals(True)
        self.teaser_transition.setCurrentIndex(1 if edits.transition == "cut" else 0)
        self.teaser_transition.blockSignals(False)
        self.teaser_fade.setEnabled(edits.transition != "cut")

    def _title_edited(self, text: str) -> None:
        own = self.item["title"] if self.item else ""
        self._store(dataclasses.replace(self._edits(), title=text if text.strip() and text != own else None))
        self.template_changed.emit()

    def _title_reset(self) -> None:
        if self.item is None:
            return
        self._store(dataclasses.replace(self._edits(), title=None))
        self.title_edit.setText("")
        self.template_changed.emit()

    # -- what the tab tells the panel

    def reload(self) -> None:
        """The game's styles are read again; the list and the forms show the selected reel's elements."""
        self.styles = reel_elements.game_styles(self.prefs, self.game or self.prefs.get("app/game"))
        self._show_elements()
        if self.selector is not None:            # the game may have changed: so may its webcam
            self.selector.rect_n = self._cam_rect()
            self.selector.update()
            self._show_cam_spins()

    def _show_elements(self) -> None:
        template = self.template
        self.caption_form.set_style(template.caption or self.styles["caption"])
        self.title_form.set_style(template.title or self.styles["title"])
        kept = self.current_kind()
        self._refresh_elements(kept if kept and self.has(kept) else None)     # keep the element being edited

    def set_reels(self, reels) -> None:
        """The reels of the tab's list (cuts.ReelCut): "Apply to all reels" reaches them, edits go to their folders."""
        self.reels = {reel.id: reel for reel in reels}
        self._unsaved = set()
        if self.reel is not None and self.reel.id not in self.reels:
            self.set_reel(None)

    def show_framing(self) -> None:
        """The framing in the prefs (the selected reel's own, put there by the tab) in the controls, quietly."""
        prefs = self.prefs
        for widget, value in ((self.zoom, prefs.get("framing/zoom")), (self.offset, prefs.get("framing/offset_y")),
                              (self.opacity, prefs.get("framing/opacity")), (self.blur, prefs.get("framing/blur"))):
            widget.blockSignals(True)
            widget.setValue(value)
            widget.blockSignals(False)
        self.mode.blockSignals(True)
        self.mode.setCurrentIndex(max(0, self.mode.findData(prefs.get("framing/mode"))))
        self.mode.blockSignals(False)
        self._enable_framing()
        if self.selector is not None:
            self.selector.rect_n = self._cam_rect()
            self.selector.update()
            self._show_cam_spins()

    def set_reel(self, reel) -> None:
        """The reel selected in the list (a cuts.ReelCut), None for no reel."""
        self.reel = reel
        self.item = reel.item() if reel is not None else None
        if reel is not None and reel.id not in self.reels:
            self.reels[reel.id] = reel
        self.game = reel.game if reel is not None else None
        self.styles = reel_elements.game_styles(self.prefs, self.game or self.prefs.get("app/game"))
        for widget in (self.teaser_group, self.title_group):
            widget.setEnabled(reel is not None)
        self._show_elements()
        if reel is None:
            return
        # the webcam picture is this reel's own frame, from its preview
        frame = grab_frame(reel.preview_file, (reel.start + reel.end) / 2 - reel.preview_offset)
        if frame is not None and not frame.isNull():
            if self.selector is None or self.source_size != (frame.width(), frame.height()):
                self._set_selector(frame)
            else:
                self.selector.set_frame(frame)
                self.selector.rect_n = self._cam_rect()
                self.selector.update()
                self._show_cam_spins()
        self._show_teaser()
        self.title_edit.setPlaceholderText(self.item["title"])
        self.title_edit.setText(self._edits().title or "")

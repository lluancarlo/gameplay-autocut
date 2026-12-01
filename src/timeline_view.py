"""Step 3's timeline: the whole recording, zoomable, with the moments, the menus, the score and the sound.

    ruler     time ticks; drag it to pan
    band      grey: the recording; darker: menus, maps and pause screens (cut out of the shorts);
              yellow: the moments (solid when selected for a reel, faded otherwise), the one playing
              outlined, the one being edited green; a thin line: how strong each second is
    audio     the game's waveform, the player's voice over it in green when it has its own track,
              or green marks where the player speaks when it is mixed with the game
    playhead  red

Click or drag in the band or the audio lane to move the playhead; click another moment to pick it.
The mouse wheel zooms around the pointer (Shift + wheel pans). Right-click a moment for "Edit cut";
while a cut is edited its edges can be dragged.

View holds the zoom and the seconds <-> pixels maths, with no Qt, so it can be tested on its own.
Everything static is painted once into a pixmap; while playing only the playhead is redrawn.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRect, QSizeF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QMenu, QWidget

YELLOW = QColor("#f1c21b")
GREEN = QColor("#24a148")      # the clip whose cut is being edited
GREY = QColor(128, 128, 128, 95)
MENU_DARK = QColor(45, 45, 45, 190)
PLAYHEAD = QColor("#da1e28")
GAME_WAVE = QColor("#4589ff")
VOICE_WAVE = QColor("#24a148")
TICK_STEPS = (0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600)
EDGE_GRAB_PX = 6


def clock(seconds: float, tenths: bool = False) -> str:
    seconds = round(max(0.0, seconds), 1) if tenths else math.floor(max(0.0, seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    text = f"{int(secs):02d}" if not tenths else f"{secs:04.1f}"
    return (f"{int(hours)}:{int(minutes):02d}:" if hours else f"{int(minutes):02d}:") + text


@dataclass
class View:
    """The visible part of the recording, [low, high) seconds."""

    duration: float
    low: float = 0.0
    high: float = 0.0
    min_span: float = 2.0

    def __post_init__(self) -> None:
        self.duration = max(self.duration, 0.1)
        self.min_span = min(self.min_span, self.duration)
        if self.high <= self.low:
            self.low, self.high = 0.0, self.duration

    @property
    def span(self) -> float:
        return self.high - self.low

    @property
    def whole(self) -> bool:
        return self.low <= 0.0 and self.high >= self.duration

    def _place(self, low: float, span: float) -> None:
        span = min(max(span, self.min_span), self.duration)
        low = min(max(low, 0.0), self.duration - span)
        self.low, self.high = low, low + span

    def fit(self) -> None:
        self.low, self.high = 0.0, self.duration

    def show(self, start: float, end: float) -> None:
        middle = (start + end) / 2
        span = max(end - start, self.min_span)
        self._place(middle - span / 2, span)

    def zoom(self, factor: float, anchor: float) -> None:
        """Zoom by `factor` (< 1 in, > 1 out), keeping `anchor` (seconds) under the pointer."""
        fraction = (anchor - self.low) / self.span if self.span else 0.5
        span = min(max(self.span * factor, self.min_span), self.duration)
        self._place(anchor - fraction * span, span)

    def pan(self, seconds: float) -> None:
        self._place(self.low + seconds, self.span)

    def follow(self, t: float) -> bool:
        """Page so `t` is visible (it lands a tenth in from the left). True if the view moved."""
        if self.low <= t <= self.high:
            return False
        self._place(t - 0.1 * self.span, self.span)
        return True

    def x(self, t: float, width: int, pad: int = 6) -> float:
        return pad + (t - self.low) / self.span * (width - 2 * pad)

    def t(self, x: float, width: int, pad: int = 6) -> float:
        value = self.low + (x - pad) / max(1, width - 2 * pad) * self.span
        return min(max(value, 0.0), self.duration)

    def tick_step(self, width: int) -> float:
        """The finest step that leaves at least ~90 px between labels."""
        labels = max(2, width // 90)
        return next((s for s in TICK_STEPS if self.span / s <= labels), TICK_STEPS[-1])


def per_pixel(values, rate: float, view: View, width: int) -> np.ndarray:
    """The largest value under each pixel column (or the nearest one when zoomed past the data)."""
    if values is None or len(values) == 0 or width <= 0:
        return np.zeros(max(width, 0))
    values = np.asarray(values, dtype=np.float32)
    lo = max(0, int(math.floor(view.low * rate)))
    hi = min(len(values), int(math.ceil(view.high * rate)) + 1)
    segment = values[lo:hi]
    if len(segment) == 0:
        return np.zeros(width)
    if len(segment) >= width:
        edges = np.linspace(0, len(segment), width + 1).astype(int)[:-1]
        return np.maximum.reduceat(segment, edges)
    # Zoomed in further than the data: each pixel takes the value of the time under it.
    times = view.low + (np.arange(width) + 0.5) / width * view.span
    index = np.clip((times * rate).astype(int), 0, len(values) - 1)
    return values[index]


class TimelineView(QWidget):
    seek = Signal(float)                 # move the playhead here
    picked = Signal(int)                 # this moment was clicked
    edit_requested = Signal(int)         # "Edit cut" on this moment
    edges_dragged = Signal(float, float)  # proposed (start, end) of the moment being edited
    save_requested = Signal()            # "Save cut" from the right-click menu
    cancel_requested = Signal()          # "Cancel edit" from the right-click menu
    zoomed = Signal()

    RULER, BAND, AUDIO = (0, 18), (20, 46), (70, 44)
    PAD = 6

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(self.AUDIO[0] + self.AUDIO[1] + 4)
        self.setMouseTracking(True)
        self.view = View(1.0)
        self.curve = np.zeros(0)
        self.menus: list[tuple[float, float]] = []
        self.moments: list[tuple[int, float, float, bool]] = []   # (index, start, end, ticked)
        self.current: int | None = None
        self.editing: int | None = None
        self.playhead = 0.0
        self.waveform: dict | None = None
        self._scales: dict[str, float] = {}
        self.speech: list[tuple[float, float]] = []
        self._drag: tuple | None = None
        self._static: QPixmap | None = None

    # -- data -----------------------------------------------------------------------------------

    def set_recording(self, duration: float, curve, menus, waveform: dict | None, speech) -> None:
        self.view = View(duration)
        self.curve = np.asarray(curve if curve is not None else [], dtype=np.float32)
        self.menus = [(float(a), float(b)) for a, b in menus or []]
        self.waveform = waveform
        self._scales = {key: float(np.percentile(np.asarray(values, dtype=np.float32), 99.5)) or 1.0
                        for key, values in (waveform or {}).items()
                        if key in ("game", "voice") and values is not None and len(values)}
        self.speech = [(float(a), float(b)) for a, b in speech or []]
        self.playhead = 0.0
        self._invalidate()

    def set_moments(self, moments: list[tuple[int, float, float, bool]], current: int | None,
                    editing: int | None) -> None:
        self.moments, self.current, self.editing = moments, current, editing
        self._invalidate()

    def set_playhead(self, seconds: float, follow: bool = False) -> None:
        """With `follow`, the view pages along when the playhead walks off its right or left edge -- but
        not when the user panned or zoomed away from it, or is dragging."""
        was_visible = self.view.low <= self.playhead <= self.view.high
        self.playhead = seconds
        if follow and was_visible and self._drag is None and self.view.follow(seconds):
            self._invalidate()
            self.zoomed.emit()
        else:
            self.update()

    def show_span(self, start: float, end: float, context: float = 0.0) -> None:
        self.view.show(max(0.0, start - context), min(self.view.duration, end + context))
        self._invalidate()
        self.zoomed.emit()

    def fit(self) -> None:
        self.view.fit()
        self._invalidate()
        self.zoomed.emit()

    def zoom_by(self, factor: float, anchor: float | None = None) -> None:
        """Zoom in (< 1) or out (> 1) around `anchor`: the playhead when it is in view, else the middle."""
        if anchor is None:
            visible = self.view.low <= self.playhead <= self.view.high
            anchor = self.playhead if visible else (self.view.low + self.view.high) / 2
        self.view.zoom(factor, anchor)
        self._invalidate()
        self.zoomed.emit()

    def _invalidate(self) -> None:
        self._static = None
        self.update()

    def resizeEvent(self, event) -> None:
        self._static = None
        super().resizeEvent(event)

    def changeEvent(self, event) -> None:
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange, QEvent.Type.DevicePixelRatioChange):
            self._invalidate()
        super().changeEvent(event)

    # -- painting -------------------------------------------------------------------------------

    def _x(self, t: float) -> float:
        return self.view.x(t, self.width(), self.PAD)

    def _t(self, x: float) -> float:
        return self.view.t(x, self.width(), self.PAD)

    def _span_rect(self, start: float, end: float, top: int, height: int) -> QRect | None:
        if end < self.view.low or start > self.view.high:
            return None
        x0 = max(self._x(start), self.PAD - 1)
        x1 = min(self._x(end), self.width() - self.PAD + 1)
        return QRect(int(x0), top, max(2, int(round(x1 - x0))), height)

    def paintEvent(self, _event) -> None:
        ratio = self.devicePixelRatioF()
        if (self._static is None or self._static.deviceIndependentSize().toSize() != self.size()
                or self._static.devicePixelRatio() != ratio):
            self._static = QPixmap((QSizeF(self.size()) * ratio).toSize())   # sharp on high-DPI screens
            self._static.setDevicePixelRatio(ratio)
            self._static.fill(Qt.GlobalColor.transparent)
            painter = QPainter(self._static)
            self._paint_static(painter)
            painter.end()
        p = QPainter(self)
        p.drawPixmap(0, 0, self._static)
        if self.view.low <= self.playhead <= self.view.high:
            x = int(self._x(self.playhead))
            p.setPen(QPen(PLAYHEAD, 2))
            p.drawLine(x, self.BAND[0] - 2, x, self.height() - 2)

    def _paint_static(self, p: QPainter) -> None:
        width, pad = self.width(), self.PAD
        inner = width - 2 * pad
        p.fillRect(self.rect(), self.palette().base())
        text = self.palette().text().color()

        # ruler
        step = self.view.tick_step(width)
        p.setPen(text)
        first = math.ceil(self.view.low / step - 1e-9)
        for k in range(first, int(self.view.high / step + 1e-9) + 1):
            t = k * step   # no running sum: 0.1 s steps must not drift
            x = int(self._x(t))
            p.drawLine(x, self.RULER[1] - 5, x, self.RULER[1])
            p.drawText(x + 3, self.RULER[1] - 5, clock(t, tenths=step < 1))

        # band: recording, menus, moments, score
        top, height = self.BAND
        p.fillRect(pad, top, inner, height, GREY)
        for a, b in self.menus:
            rect = self._span_rect(a, b, top, height)
            if rect is not None:
                p.fillRect(rect, MENU_DARK)
        for index, start, end, ticked in self.moments:
            rect = self._span_rect(start, end, top + 4, height - 8)
            if rect is None:
                continue
            editing = index == self.editing
            colour = QColor(GREEN if editing else YELLOW)
            colour.setAlpha(235 if ticked or editing else 90)
            p.fillRect(rect, colour)
            if index == self.current and not editing:
                p.setPen(QPen(text, 2))
                p.drawRect(rect.adjusted(-1, -2, 1, 2))
            if editing:
                p.setPen(QPen(GREEN.darker(160), 2))
                p.drawRect(rect.adjusted(-1, -3, 1, 3))
                for edge in (start, end):
                    x = int(self._x(edge))
                    p.fillRect(x - 2, top, 4, height, GREEN.darker(160))
        # Menus inside moments stay visible over the yellow: they are cut from the short.
        for a, b in self.menus:
            if any(a < end and b > start for _i, start, end, _t in self.moments):
                rect = self._span_rect(a, b, top + 4, height - 8)
                if rect is not None:
                    p.fillRect(rect, MENU_DARK)
        if len(self.curve):
            score = per_pixel(self.curve, 1.0, self.view, inner)
            top_value = float(self.curve.max()) or 1.0
            points = [QPointF(pad + i, top + height - 3 - v / top_value * (height - 6)) for i, v in enumerate(score)]
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(text, 1.0))
            p.drawPolyline(QPolygonF(points))
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        # audio
        top, height = self.AUDIO
        p.fillRect(pad, top, inner, height, self.palette().alternateBase())
        middle = top + height / 2
        if self.waveform:
            rate = float(self.waveform.get("rate", 20))
            for key, colour in (("game", GAME_WAVE), ("voice", VOICE_WAVE)):
                values = self.waveform.get(key)
                if values is None or len(values) == 0:
                    continue
                levels = per_pixel(values, rate, self.view, inner)
                scale = self._scales.get(key, 1.0)
                p.setPen(QPen(colour, 1))
                for i, level in enumerate(levels):
                    half = min(1.0, level / scale) * (height / 2 - 1)
                    if half >= 0.5:
                        p.drawLine(pad + i, int(middle - half), pad + i, int(middle + half))
        for a, b in self.speech:   # the player talking, when the voice is mixed with the game
            rect = self._span_rect(a, b, top + height - 4, 4)
            if rect is not None:
                p.fillRect(rect, VOICE_WAVE)
        p.setPen(QPen(self.palette().mid().color(), 1))
        p.drawLine(pad, int(middle), width - pad, int(middle))

    # -- mouse ----------------------------------------------------------------------------------

    def _moment_at(self, x: float, y: float) -> int | None:
        if not self.BAND[0] <= y <= self.BAND[0] + self.BAND[1]:
            return None
        t = self._t(x)
        hits = [(end - start, index) for index, start, end, _t in self.moments if start <= t <= end]
        return min(hits)[1] if hits else None

    def _edge_at(self, x: float, y: float) -> str | None:
        if self.editing is None or not self.BAND[0] <= y <= self.BAND[0] + self.BAND[1]:
            return None
        bounds = next(((s, e) for i, s, e, _t in self.moments if i == self.editing), None)
        if bounds is None:
            return None
        distances = {"start": abs(x - self._x(bounds[0])), "end": abs(x - self._x(bounds[1]))}
        edge = min(distances, key=distances.get)
        return edge if distances[edge] <= EDGE_GRAB_PX else None

    def mousePressEvent(self, event) -> None:
        x, y = event.position().x(), event.position().y()
        if event.button() == Qt.MouseButton.RightButton:
            self._context_menu(event)
            return
        if event.button() == Qt.MouseButton.MiddleButton:   # hold the wheel and drag: pan, anywhere, any time
            self._drag = ("pan", x, self.view.low)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if y < self.RULER[1] + 1:
            self._drag = ("pan", x, self.view.low)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        edge = self._edge_at(x, y)
        if edge is not None:
            self._drag = ("edge", edge)
            return
        hit = self._moment_at(x, y)
        if hit is not None and hit != self.current:
            self.picked.emit(hit)
            return
        self._drag = ("seek",)
        self.seek.emit(self._t(x))

    def mouseMoveEvent(self, event) -> None:
        x, y = event.position().x(), event.position().y()
        self.setToolTip(clock(self._t(x), tenths=self.view.span < 120))
        if self._drag is None:
            if self._edge_at(x, y) is not None:
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif y < self.RULER[1] + 1:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        kind = self._drag[0]
        if kind == "pan":
            _kind, x0, low0 = self._drag
            seconds = (x0 - x) / max(1, self.width() - 2 * self.PAD) * self.view.span
            self.view.low, self.view.high = low0, low0 + self.view.span
            self.view.pan(seconds)
            self._invalidate()
            self.zoomed.emit()
        elif kind == "edge":
            bounds = next(((s, e) for i, s, e, _t in self.moments if i == self.editing), None)
            if bounds is not None:
                t = self._t(x)
                self.edges_dragged.emit(*((t, bounds[1]) if self._drag[1] == "start" else (bounds[0], t)))
        elif kind == "seek":
            self.seek.emit(self._t(x))

    def mouseReleaseEvent(self, _event) -> None:
        self._drag = None
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta()
        steps = (delta.y() or delta.x()) / 120
        if not steps:
            return
        horizontal = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier) or (delta.x() and not delta.y())
        if horizontal:
            self.view.pan(-steps * 0.1 * self.view.span)
        else:
            self.view.zoom(0.8 ** steps, self._t(event.position().x()))
        self._invalidate()
        self.zoomed.emit()
        event.accept()

    def _context_menu(self, event) -> None:
        self.menu_at(event.position().x(), event.position().y()).exec(event.globalPosition().toPoint())

    def menu_at(self, x: float, y: float) -> QMenu:
        """The right-click menu at (x, y): Save / Cancel while a cut is edited, Edit cut on a clip, Whole video."""
        hit = self._moment_at(x, y)
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        if self.editing is not None:
            save = menu.addAction("✔  Save cut")
            save.setToolTip("Keep the cut as it is now")
            save.triggered.connect(self.save_requested.emit)
            cancel = menu.addAction("✖  Cancel edit")
            cancel.setToolTip("Back to the cut as it was before editing")
            cancel.triggered.connect(self.cancel_requested.emit)
            menu.addSeparator()
        if hit is not None:
            edit = menu.addAction("Edit cut")
            edit.triggered.connect(lambda: self.edit_requested.emit(hit))
            if self.editing is not None:
                edit.setEnabled(False)
                edit.setToolTip("Save or cancel the cut being edited first")
            menu.addSeparator()
        whole = menu.addAction("Whole video")
        whole.triggered.connect(self.fit)
        whole.setEnabled(not self.view.whole)
        return menu

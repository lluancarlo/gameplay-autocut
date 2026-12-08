"""Tab 4's player: a reel as it will come out, playing live -- or a reel already rendered.

Preview: the recording plays through a QVideoSink and every frame is drawn into a 9:16 canvas the way
the render will draw it (shorts.plan's geometry: the clip at `zoom` over its own blurred, darkened copy).
The reel's pieces play in order -- the teaser, then
the clip with its menus jumped over -- so what you hear is what the render will have.

Rendered: the MP4 itself, nothing composited on top.

The blur is an approximation (shrink, smooth upscale); everything else is the render's own geometry.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QImage, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from PySide6.QtGui import QFont, QFontMetricsF, QPainterPath

from . import captions, shorts, title_art
from .reel_elements import Template, TextStyle
from .timeline_view import clock

FRAME_MAX_H = 720          # frames are kept at most this tall: plenty for a 9:16 preview
SETTLE_S = 0.3             # after a seek, how long a stale position is not taken for the playhead
TEASER_COLOR = QColor(241, 194, 27)
PIECE_COLOR = QColor(69, 137, 255)
FILE_COLOR = QColor(36, 161, 72)
# shown while the caption's style is being set up and the playhead has no caption of its own: preview only
SAMPLE_CAPTION = [("SAMPLE", False), ("CAPTION", True), ("TEXT", False)]
SAMPLE_HOLD_S = 2.0        # while playing, how long the sample stays after a style change


EDGE_PX = 5                # how close to the teaser's right edge the pointer grabs it


def drag_seconds(pixels: float, reel_length: float, bar_width: int) -> float:
    """Seconds the bar covers per `pixels` of drag (the bar keeps 4 px of margin on each side)."""
    return pixels * reel_length / max(1, bar_width - 8)


def stop_length(x: float, bar_width: int, rest: float) -> float:
    """Teaser length that puts the teaser's right edge at pixel `x`, when `rest` seconds of reel follow it."""
    f = min(max((x - 4) / max(1, bar_width - 8), 0.0), 0.95)
    return rest * f / (1 - f)


# --------------------------------------------------------------------------- the reel's clock


@dataclass
class Reel:
    """A reel as pieces of a media file, played one after the other: [(from, to)] in file seconds.

    `teaser` says the first piece is the teaser. Reel time runs over the pieces back to back."""

    pieces: list[tuple[float, float]]
    teaser: bool = False

    @property
    def length(self) -> float:
        return sum(b - a for a, b in self.pieces)

    def to_file(self, t: float) -> tuple[int, float]:
        """(piece, file seconds) at reel time `t`, clamped to the reel."""
        t = max(0.0, t)
        for i, (a, b) in enumerate(self.pieces):
            if t < b - a or i == len(self.pieces) - 1:
                return i, min(a + t, b)
            t -= b - a
        return 0, self.pieces[0][0]

    def to_reel(self, piece: int, seconds: float) -> float:
        a, b = self.pieces[piece]
        return sum(y - x for x, y in self.pieces[:piece]) + min(max(seconds, a), b) - a

    def joins(self) -> list[float]:
        """Reel times where one piece ends and the next begins."""
        out, t = [], 0.0
        for a, b in self.pieces[:-1]:
            t += b - a
            out.append(t)
        return out

    def gap(self, join: int) -> tuple[float, float]:
        """The file seconds jumped over at join `join`: (end of the piece before, start of the next)."""
        return self.pieces[join][1], self.pieces[join + 1][0]


# --------------------------------------------------------------------------- drawing one frame


def _blurred(cover: QImage, size: QSize, settings: shorts.Settings) -> QImage:
    """The render's gblur, near enough: shrink to where the blur radius is about a pixel, scale back smoothly."""
    radius = settings.blur_sigma * settings.blur_downscale    # sigma in canvas pixels
    if radius < 1:
        return cover.scaled(size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    factor = max(1.0, radius / 2)
    small = QSize(max(2, round(size.width() / factor)), max(2, round(size.height() / factor)))
    smooth, keep = Qt.TransformationMode.SmoothTransformation, Qt.AspectRatioMode.IgnoreAspectRatio
    tiny = cover.scaled(small, keep, smooth)
    # Two bilinear steps up instead of one: the blocks of a single big upscale melt into a soft blur.
    middle = tiny.scaled(QSize(min(size.width(), small.width() * 4), min(size.height(), small.height() * 4)),
                         keep, smooth)
    return middle.scaled(size, keep, smooth)


def compose(painter: QPainter, target: QRectF, image: QImage, source: QSize, settings: shorts.Settings,
            mode: str) -> None:
    """Draw `image` (a frame of a `source`-sized video, possibly shrunk) into `target` as the reel shows it.

    Everything is worked out in canvas pixels (1080x1920) and file pixels, like the render, then scaled."""
    cw, ch = settings.canvas_w, settings.canvas_h
    sw, sh = source.width(), source.height()
    if sw <= 0 or sh <= 0 or image.isNull():
        return
    shrink = image.width() / sw                    # file pixels -> pixels of `image`

    def src(x: float, y: float, w: float, h: float) -> QRectF:
        return QRectF(x * shrink, y * shrink, w * shrink, h * shrink)

    painter.save()
    painter.translate(target.topLeft())
    painter.scale(target.width() / cw, target.height() / ch)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.fillRect(QRectF(0, 0, cw, ch), Qt.GlobalColor.black)
    if mode == "webcam":
        g = shorts.webcam_geometry(sw, sh, settings)
        cover = max(cw / sw, ch / sh)
        w, h = cw / cover, ch / cover
        part = image.copy(src((sw - w) / 2, (sh - h) / 2, w, h).toRect())
        size = QSize(max(2, round(target.width())), max(2, round(target.height())))
        painter.drawImage(QRectF(0, 0, cw, ch), _blurred(part, size, settings))
        darken = round((1 - max(0.0, min(1.0, settings.opacity))) * 255)
        painter.fillRect(QRectF(0, 0, cw, ch), QColor(0, 0, 0, darken))
        for crop, y, hh in ((g["cam_crop"], g["cam_y"], g["cam_h"]), (g["game_crop"], g["game_y"], g["game_h"])):
            painter.drawImage(QRectF(0, y, cw, hh), image, src(*crop))
        painter.restore()
        return

    layout = shorts.plan(SimpleNamespace(width=sw, height=sh), settings)
    if layout.bar_h > 0 or layout.bar_w > 0 or layout.offset_y:
        cover = max(cw / sw, ch / sh)               # scaled to cover the canvas, centre-cropped
        w, h = cw / cover, ch / cover
        part = image.copy(src((sw - w) / 2, (sh - h) / 2, w, h).toRect())
        size = QSize(max(2, round(target.width())), max(2, round(target.height())))
        painter.drawImage(QRectF(0, 0, cw, ch), _blurred(part, size, settings))
        darken = round((1 - max(0.0, min(1.0, settings.opacity))) * 255)
        painter.fillRect(QRectF(0, 0, cw, ch), QColor(0, 0, 0, darken))
    left, right, top, bottom = layout.crop
    inset_w = max(2, layout.scale_w - left - right)
    inset_h = max(2, layout.scale_h - top - bottom)
    x0 = left + (inset_w - layout.visible_w) / 2   # the centre crop, in scaled pixels
    y0 = top + (inset_h - layout.visible_h) / 2
    per = sw / layout.scale_w                       # scaled pixels -> file pixels
    painter.drawImage(QRectF((cw - layout.visible_w) / 2, (ch - layout.visible_h) / 2 + layout.offset_y,
                             layout.visible_w, layout.visible_h),
                      image, src(x0 * per, y0 * per, layout.visible_w * per, layout.visible_h * per))
    painter.restore()


def _outlined(painter: QPainter, x: float, baseline: float, text: str, font: QFont, fill: QColor,
              border: QColor, width: float) -> None:
    path = QPainterPath()
    path.addText(x, baseline, font, text)
    painter.setPen(QPen(border, 2 * width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(fill)
    painter.drawPath(path)


def _font(style: TextStyle) -> QFont:
    """The style's font as large as the render draws it: an ASS font size is the line height (ascent +
    descent), a Qt pixel size the em square, which is up to 1.5 times smaller."""
    font = QFont(style.font)
    font.setBold(True)
    font.setPixelSize(1000)
    font.setPixelSize(max(1, round(style.size * 1000 / QFontMetricsF(font).height())))
    return font


def _wrap(voice: list[tuple[str, bool]], metrics: QFontMetricsF, room: float) -> list[list[tuple[str, bool]]]:
    """The caption's words in lines at most `room` wide, as libass's smart wrapping does it: as few lines as
    possible, as even as possible, the upper one the longer. A single word is never broken."""
    n = len(voice)
    for count in range(1, n + 1):
        fits = []
        for cuts in combinations(range(1, n), count - 1):
            rows = [voice[a:b] for a, b in zip((0, *cuts), (*cuts, n))]
            widths = [metrics.horizontalAdvance(" ".join(word for word, _now in row)) for row in rows]
            if max(widths) <= room:
                fits.append(((max(widths), [-w for w in widths]), rows))
        if fits:
            return min(fits, key=lambda fit: fit[0])[1]
    return [[word] for word in voice]


def _baseline(metrics: QFontMetricsF, centre_y: float) -> float:
    """The baseline that puts a line's box (ascent + descent) around `centre_y`, as libass's an5 does."""
    return centre_y - metrics.height() / 2 + metrics.ascent()


def draw_overlay(painter: QPainter, target: QRectF, settings: shorts.Settings, *,
                 caption: TextStyle | None = None, title: TextStyle | None = None, title_text: str = "",
                 voice: list[tuple[str, bool]] | None = None, game: str | None = None) -> None:
    """The text the render burns in, approximately, over the reel drawn into `target`.

    `caption` and `title` are the very TextStyles captions.write turns into ASS styles (position = centre of
    the text on the 1080x1920 canvas, size, colours, outline, font), so preview and render read one source.
    voice: the caption's words as (word, is the one being said), the one being said in yellow;
    game: the game's subtitle, drawn at the top as before."""
    cw, ch = settings.canvas_w, settings.canvas_h
    painter.save()
    painter.translate(target.topLeft())
    painter.scale(target.width() / cw, target.height() / ch)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if caption is not None and voice:
        font = _font(caption)
        metrics = QFontMetricsF(font)
        rows = _wrap(voice, metrics, cw - 120)                 # the ASS style's side margins
        for n, row in enumerate(rows):
            y = caption.y + (n - (len(rows) - 1) / 2) * metrics.height()
            x = caption.x - metrics.horizontalAdvance(" ".join(word for word, _now in row)) / 2
            for word, now in row:
                _outlined(painter, x, _baseline(metrics, y), word, font,
                          QColor("#" + captions.YELLOW) if now else QColor(caption.color),
                          QColor(caption.border_color), caption.border)
                x += metrics.horizontalAdvance(word + " ")
    if game:
        font = QFont("Arial")
        font.setPixelSize(52)
        font.setBold(True)
        box = QRectF(80, 300, cw - 160, 220)
        painter.setFont(font)
        flags = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap
        used = painter.boundingRect(box, int(flags.value if hasattr(flags, "value") else flags), game)
        painter.fillRect(used.adjusted(-12, -6, 12, 6), QColor(0, 0, 0, 150))
        painter.setPen(QColor(240, 240, 240))
        painter.drawText(box, int(flags.value if hasattr(flags, "value") else flags), game)
    if title is not None and title_text:                       # last: on top, as in the render
        title_art.draw(painter, title, title_text)
    painter.restore()


# --------------------------------------------------------------------------- widgets


class Canvas(QWidget):
    """The 9:16 picture, as large as the space allows."""

    def __init__(self, player: "ReelPlayer") -> None:
        super().__init__(player)
        self.player = player
        self.setMinimumSize(270, 480)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def frame_rect(self) -> QRectF:
        h = min(self.height(), self.width() * 16 / 9)
        w = h * 9 / 16
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.palette().window())
        rect = self.frame_rect()
        painter.fillRect(rect, Qt.GlobalColor.black)
        p = self.player
        if p.image is None or p.image.isNull():
            painter.setPen(QColor(141, 141, 141))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, p.placeholder)
            return
        if p.file_mode:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            size = p.image.size().scaled(rect.size().toSize(), Qt.AspectRatioMode.KeepAspectRatio)
            fit = QRectF(0, 0, size.width(), size.height())
            fit.moveCenter(rect.center())
            painter.drawImage(fit, p.image)
            return
        compose(painter, rect, p.image, p.source_size, p.settings, p.mode)
        draw_overlay(painter, rect, p.settings, caption=p.template.caption, title=p.template.title,
                     title_text=p.title, **p.overlay_now())


class ReelBar(QWidget):
    """The reel's own timeline: its pieces back to back (the teaser in yellow), a mark at every jump,
    the playhead. Click or drag to move; drag the teaser (its body shifts it, its right edge sizes it)."""

    seek = Signal(float)   # reel seconds
    teaser_drag_begin = Signal()
    teaser_drag_end = Signal()
    teaser_dragged = Signal(str, float)   # "move" or "stop", seconds since the press (recording seconds)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._drag: tuple[str, float, float, float, float] | None = None
        self.reel: Reel | None = None
        self.position = 0.0
        self.color = PIECE_COLOR
        self.setMinimumHeight(26)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def _x(self, t: float) -> float:
        length = self.reel.length if self.reel else 0
        return 4 + (self.width() - 8) * (t / length if length > 0 else 0)

    def _t(self, x: float) -> float:
        length = self.reel.length if self.reel else 0
        return max(0.0, min(length, (x - 4) / max(1, self.width() - 8) * length))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.reel is None or self.reel.length <= 0:
            return
        y, h = 6, self.height() - 12
        t = 0.0
        for i, (a, b) in enumerate(self.reel.pieces):
            color = TEASER_COLOR if self.reel.teaser and i == 0 else self.color
            painter.fillRect(QRectF(self._x(t), y, self._x(t + b - a) - self._x(t), h), color.darker(130))
            t += b - a
        painter.fillRect(QRectF(self._x(0), y, self._x(self.position) - self._x(0), h), QColor(255, 255, 255, 60))
        painter.setPen(QPen(QColor(255, 255, 255), 2))
        for join in self.reel.joins():
            x = self._x(join)
            painter.drawLine(QPointF(x, 1), QPointF(x, self.height() - 1))
        painter.setPen(QPen(QColor(218, 30, 40), 3))
        x = self._x(self.position)
        painter.drawLine(QPointF(x, 0), QPointF(x, self.height()))

    def teaser_hit(self, x: float) -> str | None:
        """"stop" on the right edge of the teaser piece, "move" on its body, None elsewhere."""
        if self.reel is None or not self.reel.teaser or self.reel.length <= 0:
            return None
        end = self._x(self.reel.pieces[0][1] - self.reel.pieces[0][0])
        if abs(x - end) <= EDGE_PX:
            return "stop"
        return "move" if self._x(0) <= x < end else None

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self.reel is None:
            return
        x = event.position().x()
        kind = self.teaser_hit(x)
        if kind is None:
            self._drag = None
            self.seek.emit(self._t(x))
            return
        teaser = self.reel.pieces[0][1] - self.reel.pieces[0][0]
        # kind, press x, seconds per pixel, teaser length, the rest of the reel
        self._drag = (kind, x, drag_seconds(1, self.reel.length, self.width()), teaser, self.reel.length - teaser)
        if kind == "move":                       # a plain click on the teaser still seeks
            self.seek.emit(self._t(x))
        self.teaser_drag_begin.emit()

    def mouseMoveEvent(self, event) -> None:
        if self.reel is None:
            return
        x = event.position().x()
        if event.buttons() & Qt.MouseButton.LeftButton:
            if self._drag is not None:
                kind, start, per_pixel, teaser, rest = self._drag
                if kind == "move":
                    self.teaser_dragged.emit(kind, (x - start) * per_pixel)
                else:   # the edge follows the pointer even though the bar's scale changes with the teaser
                    self.teaser_dragged.emit(kind, stop_length(x, self.width(), rest) - teaser)
            else:
                self.seek.emit(self._t(x))
            return
        hit = self.teaser_hit(x)
        self.setCursor(Qt.CursorShape.SizeHorCursor if hit == "stop" else
                       Qt.CursorShape.OpenHandCursor if hit == "move" else Qt.CursorShape.ArrowCursor)
        self.setToolTip(self.describe(self._t(x)))

    def mouseReleaseEvent(self, _event) -> None:
        if self._drag is not None:
            self._drag = None
            self.teaser_drag_end.emit()

    def describe(self, at: float) -> str:
        """What is under the pointer: the teaser, a jump, or plain clip."""
        reel = self.reel
        for n, join in enumerate(reel.joins()):
            if abs(self._x(join) - self._x(at)) <= 4:
                a, b = reel.gap(n)
                if reel.teaser and n == 0:
                    return "End of the teaser: the clip starts here"
                return f"Jump: {clock(a, tenths=True)} → {clock(b, tenths=True)} left out ({b - a:.1f} s of menu)"
        piece, _s = reel.to_file(at)
        if reel.teaser and piece == 0:
            return "Teaser: the best second, before the clip starts"
        return ""


class ReelPlayer(QWidget):
    """The picture, the reel's timeline and the transport. `show_preview` or `show_file` decides what plays."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.reel: Reel | None = None
        self.file_mode = False
        self.image: QImage | None = None
        self.source_size = QSize()
        self.settings: shorts.Settings | None = None
        self.mode = "bars"
        self.template, self.title = Template(), ""
        self._words = self._subtitles = None
        self._groups: list[list] = []
        self._lines: list = []
        self._editing = False          # the caption's style is being set up (set_template)
        self._sample_until = 0.0
        self.placeholder = "Pick a reel"
        self.frame_s = 1 / 30
        self._piece = 0
        self._settle = 0.0
        self._file_pos = 0.0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.canvas = Canvas(self)
        layout.addWidget(self.canvas, 1)
        self.bar = ReelBar(self)
        self.bar.seek.connect(self.seek)
        layout.addWidget(self.bar)

        controls = QHBoxLayout()
        self.time_label = QLabel("00:00.0 / 00:00.0")
        self.time_label.setMinimumWidth(110)
        controls.addWidget(self.time_label)
        controls.addStretch(1)
        self.buttons = []
        for text, tip, action in (("⏮", "From the start (Home)", lambda: self.seek(0.0)),
                                  ("−1 s", "One second back (←)", lambda: self.skip(-1.0)),
                                  ("◀|", "One frame back (,)", lambda: self.step(-1)),
                                  ("▶", "Play / pause (Space or K)", self.toggle),
                                  ("|▶", "One frame forward (.)", lambda: self.step(1)),
                                  ("+1 s", "One second forward (→)", lambda: self.skip(1.0))):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.setMinimumSize(44, 30)
            button.clicked.connect(action)
            controls.addWidget(button)
            self.buttons.append(button)
        self.play_button = self.buttons[3]
        controls.addStretch(1)
        layout.addLayout(controls)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.sink.videoFrameChanged.connect(self._frame)
        self.player.playbackStateChanged.connect(lambda _s: self._show_state())
        self.player.playbackStateChanged.connect(lambda _s: self.canvas.update())   # the sample caption comes or goes
        self.player.durationChanged.connect(self._duration)
        self.player.mediaStatusChanged.connect(self._status)
        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self._tick)
        self._enable(False)

    def install_shortcuts(self, scope: QWidget) -> None:
        """The keys, active anywhere in `scope` (the tab)."""
        for keys, action in (("Space", self.toggle), ("K", self.toggle), ("Left", lambda: self.skip(-1.0)),
                             ("Right", lambda: self.skip(1.0)), (",", lambda: self.step(-1)),
                             (".", lambda: self.step(1)), ("Home", lambda: self.seek(0.0))):
            shortcut = QShortcut(QKeySequence(keys), scope)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)

    # -- what plays

    def show_preview(self, source: Path, reel: Reel, settings: shorts.Settings, mode: str, fps: float,
                     play: bool = True) -> None:
        """Play `reel` (pieces of the recording `source`) framed as the render will frame it."""
        self.settings, self.mode = settings, mode
        self.bar.color = PIECE_COLOR
        self._load(source, reel, file_mode=False, fps=fps, play=play)

    def show_file(self, path: Path, fps: float, play: bool = True) -> None:
        """Play a rendered reel as it is.

        Its length comes from the player. A file already open sends no new durationChanged, so its
        known duration is used at once; a placeholder that stood in for it would make the bar a
        billion seconds long (a broken clock, and every click a seek past the end)."""
        self.bar.color = FILE_COLOR
        self._load(path, Reel([(0.0, 1e9)]), file_mode=True, fps=fps, play=play)
        self._duration(self.player.duration())

    def set_template(self, template: Template, title: str = "", words: list | None = None,
                     subtitles: list | None = None, editing: bool = False) -> None:
        """What the preview writes over the picture, as the render will: the template's caption (from
        `words`, the voice words, and `subtitles`, the game's) and title (the text `title`) in their styles.
        Call it again whenever a style, an element or the title changes; it repaints at once.
        `editing`: the caption's style is being set up, so a sample is drawn where there is no caption to see."""
        if template.caption != self.template.caption:
            self._sample_until = time.monotonic() + SAMPLE_HOLD_S
        self._editing = editing
        self.template, self.title = template, title
        if template.caption is not None and (words is not self._words or subtitles is not self._subtitles):
            self._words, self._subtitles = words, subtitles
            self._groups = captions.chunks(sorted(words or [], key=lambda w: w.start))
            self._lines = captions.game_lines(subtitles or [])
        self.canvas.update()

    def overlay_now(self) -> dict:
        """draw_overlay's caption text at the playhead (the title needs no playhead)."""
        if self.file_mode or self.reel is None or self.template.caption is None:
            return {}
        voice = game = None
        if not (self.reel.teaser and self._piece == 0):                          # no captions in the teaser
            voice, game = captions.caption_at(self._groups, self._lines, self._file_pos)
        # a lone word is the one being said, all yellow: it would not show the font colour either
        if self._editing and (voice is None or len(voice) < 2) \
                and (not self.playing() or time.monotonic() < self._sample_until):
            voice = SAMPLE_CAPTION
        return {"voice": voice, "game": game} if voice or game else {}

    def set_framing(self, settings: shorts.Settings, mode: str) -> None:
        self.settings, self.mode = settings, mode
        self.canvas.update()

    def clear(self, placeholder: str = "Pick a reel") -> None:
        """Nothing loaded: also lets go of the file, so a render can overwrite it."""
        self.timer.stop()
        self.player.stop()
        self.player.setSource(QUrl())
        self.reel, self.image, self.placeholder = None, None, placeholder
        self.bar.reel = None
        self._enable(False)
        self.time_label.setText("00:00.0 / 00:00.0")
        self.canvas.update()
        self.bar.update()

    def source(self) -> Path | None:
        url = self.player.source()
        return Path(url.toLocalFile()) if url.isLocalFile() else None

    def _load(self, path: Path, reel: Reel, *, file_mode: bool, fps: float, play: bool) -> None:
        self.file_mode = file_mode
        self.frame_s = 1 / fps if fps > 0 else 1 / 30
        keep = self.position() if self.source() == path and self.reel is not None else 0.0
        if self.source() != path:
            self.image = None
            self.player.setSource(QUrl.fromLocalFile(str(path)))
        self.reel = reel
        self.bar.reel = reel
        self.placeholder = "Loading…"
        self._enable(True)
        self._piece = 0
        self.seek(min(keep, reel.length))
        if play:
            self.player.play()
        else:
            self.player.pause()          # a paused player still decodes and shows the frame it sits on
        self.timer.start()
        self.canvas.update()

    def _enable(self, on: bool) -> None:
        for button in self.buttons:
            button.setEnabled(on)

    def _status(self, status) -> None:
        """A seek sent while the file was still opening is dropped: send it again once it is open."""
        if status == QMediaPlayer.MediaStatus.LoadedMedia and self.reel is not None:
            self._goto(self._piece, self._file_pos)

    def _duration(self, ms: int) -> None:
        if self.file_mode and self.reel is not None and ms > 0:
            self.reel.pieces = [(0.0, ms / 1000)]
            self._file_pos = min(self._file_pos, ms / 1000)
            self._show_time()

    # -- transport

    def playing(self) -> bool:
        return self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def toggle(self) -> None:
        if self.reel is None:
            return
        if self.playing():
            self.player.pause()
        else:
            if self.position() >= self.reel.length - 0.05:
                self.seek(0.0)
            self.player.play()
            self.timer.start()

    def pause(self) -> None:
        self.player.pause()

    def position(self) -> float:
        """Reel seconds."""
        if self.reel is None:
            return 0.0
        return self.reel.to_reel(self._piece, self._file_pos)

    def file_position(self) -> float:
        """Where the playhead is in the recording (seconds)."""
        return self._file_pos

    def seek(self, t: float) -> None:
        if self.reel is not None:
            self._goto(*self.reel.to_file(t))

    def _goto(self, piece: int, seconds: float) -> None:
        self._piece, self._file_pos = piece, seconds
        self._settle = time.monotonic() + SETTLE_S
        self.player.setPosition(int(seconds * 1000))
        self._show_time()

    def skip(self, seconds: float) -> None:
        self.seek(self.position() + seconds)

    def step(self, frames: int) -> None:
        if self.reel is None:
            return
        self.player.pause()
        self.seek(self.position() + frames * self.frame_s)

    def _tick(self) -> None:
        """Keep playback on the reel: on to the next piece at the end of one, round again at the end."""
        if self.reel is None:
            return
        if time.monotonic() < self._settle:
            return
        pos = self.player.position() / 1000
        a, b = self.reel.pieces[self._piece]
        if self.playing():
            if pos >= b - 0.01:
                last = self._piece == len(self.reel.pieces) - 1
                if last and self.file_mode:
                    self.seek(0.0)                       # a rendered file just loops
                else:
                    following = (self._piece + 1) % len(self.reel.pieces)
                    self._goto(following, self.reel.pieces[following][0])
                return
            if pos < a - 0.5:                            # somewhere it should not be: back where it was
                self._goto(self._piece, self._file_pos)
                return
        self._file_pos = min(max(pos, a), b)
        self._show_time()

    def _show_time(self) -> None:
        if self.reel is None:
            return
        at = self.position()
        self.bar.position = at
        self.bar.update()
        self.time_label.setText(f"{clock(at, tenths=True)} / {clock(self.reel.length, tenths=True)}")

    def _show_state(self) -> None:
        self.play_button.setText("❚❚" if self.playing() else "▶")

    # -- frames

    def _frame(self, frame: QVideoFrame) -> None:
        if not frame.isValid():
            return
        image = frame.toImage()
        if image.isNull():
            return
        self.source_size = image.size()
        if image.height() > FRAME_MAX_H:
            image = image.scaledToHeight(FRAME_MAX_H, Qt.TransformationMode.FastTransformation)
        self.image = image
        self.canvas.update()

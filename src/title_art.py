"""The Title, drawn by Qt: one function for the step 4 preview and for the PNG the render overlays.

libass (and QPainterPath) only take a glyph's outline, so emoji come out black-and-white; QPainter.drawText
keeps their colours. The look follows what the ASS Title style gave: size is the line height (ascent + descent),
the border goes around every glyph (emoji too), a 2 px shadow, centred on the style's x, y.
"""

from __future__ import annotations

import math
import sys
import threading
from functools import lru_cache
from pathlib import Path

import shiboken6
from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QImage, QPainter

from . import captions
from .reel_elements import CANVAS_H, CANVAS_W, TextStyle

SHADOW_PX = 2
SHADOW_ALPHA = 155
EMOJI_FONT = "Segoe UI Emoji"
_app = None     # the QGuiApplication made here when there is none (a render without a window)


def _ensure_app() -> None:
    global _app
    if QGuiApplication.instance() is None:      # fonts need one; the GUI already has it
        # "windows" even with QT_QPA_PLATFORM=offscreen set: that platform has no fonts. No window is opened.
        _app = QGuiApplication(["title", "-platform", "windows"] if sys.platform == "win32" else [])


def _blank(width: int, height: int) -> QImage:
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    return image


def _silhouette(image: QImage, color: QColor) -> QImage:
    out = image.copy()
    painter = QPainter(out)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(out.rect(), color)
    painter.end()
    return out


@lru_cache(maxsize=8)
def layer(style: TextStyle, text: str, scale: float = 1.0) -> tuple[QImage, QPointF] | None:
    """The title on a transparent image at `scale` times canvas size, and where its top left corner goes
    (in those scaled pixels). None when there is nothing to show."""
    rows = captions.wrap_title(text, captions.title_width(style.size))
    if not rows:
        return None
    _ensure_app()
    font = QFont()
    font.setFamilies([style.font, EMOJI_FONT])
    font.setBold(True)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    font.setPixelSize(max(1, style.size))
    # libass's size is the line's height, not Qt's em: shrink the font until one line is `size` tall.
    shrink = style.size / QFontMetricsF(font).height()
    metrics = QFontMetricsF(font)
    ascent, line = metrics.ascent() * shrink, float(style.size)
    widths = [metrics.horizontalAdvance(row) * shrink for row in rows]

    pad = style.border + SHADOW_PX + style.size / 2             # room for the outline and tall emoji
    left = style.x - max(widths) / 2 - pad
    top = style.y - len(rows) * line / 2 - pad
    width = math.ceil((max(widths) + 2 * pad) * scale)
    height = math.ceil((len(rows) * line + 2 * pad) * scale)

    glyphs = _blank(width, height)
    painter = QPainter(glyphs)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
    painter.scale(scale, scale)
    painter.translate(-left, -top)
    painter.setFont(font)
    painter.setPen(QColor(style.color))
    for n, (row, row_width) in enumerate(zip(rows, widths)):
        painter.save()
        painter.translate(style.x - row_width / 2, style.y - len(rows) * line / 2 + n * line + ascent)
        painter.scale(shrink, shrink)
        painter.drawText(QPointF(0, 0), row)
        painter.restore()
    painter.end()

    # The outline is the glyphs' own shape stamped around itself: it works for colour emoji as for letters.
    outlined = _blank(width, height)
    painter = QPainter(outlined)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    radius = style.border * scale
    if radius > 0:
        edge = _silhouette(glyphs, QColor(style.border_color))
        while radius > 0:
            steps = max(12, math.ceil(math.pi * radius))
            for k in range(steps):
                angle = 2 * math.pi * k / steps
                painter.drawImage(QPointF(radius * math.cos(angle), radius * math.sin(angle)), edge)
            radius -= 2
    painter.drawImage(0, 0, glyphs)
    painter.end()

    result = _blank(width, height)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawImage(QPointF(SHADOW_PX * scale, SHADOW_PX * scale),
                      _silhouette(outlined, QColor(0, 0, 0, SHADOW_ALPHA)))
    painter.drawImage(0, 0, outlined)
    painter.end()
    return result, QPointF(left * scale, top * scale)


def draw(painter: QPainter, style: TextStyle, text: str) -> None:
    """Paint the title with `painter` set to canvas (1080x1920) coordinates, at the resolution it ends up at."""
    transform = painter.worldTransform()
    scale = round(transform.m11() * painter.device().devicePixelRatioF(), 4) or 1.0
    made = layer(style, text, scale)
    if made is None:
        return
    image, at = made
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.translate(at.x() / scale, at.y() / scale)
    painter.scale(1 / scale, 1 / scale)
    painter.drawImage(0, 0, image)
    painter.restore()


def write(path: Path, style: TextStyle | None, text: str) -> Path | None:
    """The title as a transparent canvas-sized PNG for the render, or None when there is no title."""
    global _app
    borrowed = QGuiApplication.instance() is None
    try:
        made = layer(style, text) if style is not None else None
    finally:
        # An app made on a worker thread has to go on that thread: left for the exit, it crashes the process.
        if borrowed and _app is not None and threading.current_thread() is not threading.main_thread():
            shiboken6.delete(_app)
            _app = None
    if made is None:
        return None
    image, at = made
    canvas = _blank(CANVAS_W, CANVAS_H)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawImage(QRect(round(at.x()), round(at.y()), image.width(), image.height()), image)
    painter.end()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not canvas.save(str(path), "PNG"):
        raise RuntimeError(f"Could not write the title image: {path}")
    return path

"""Upload's preview of a video that is only on YouTube: its thumbnail, and a button to watch it there."""

from __future__ import annotations

import threading

from PySide6.QtCore import QRect, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QPainter
from PySide6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

from . import theme, thumbnails
from .steps import _primary


def watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def shown_part(image: QImage, vertical: bool) -> QRect:
    """What of a thumbnail to draw. YouTube makes a wide picture of a vertical video by adding a border
    on each side (and the 4:3 size adds one above and below): only the 9:16 middle is the video's."""
    whole = image.rect()
    if not vertical or image.isNull():
        return whole
    height = min(image.height(), image.width() * 9 // 16)
    part = QRect(0, 0, min(image.width(), height * 9 // 16), height)
    part.moveCenter(whole.center())
    return part


class _Picture(QWidget):
    """A thumbnail scaled to fit, or a line of text where there is none."""

    def __init__(self) -> None:
        super().__init__()
        self.image = QImage()
        self.vertical = False
        self.text = ""
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        if self.image.isNull():
            painter.setPen(self.palette().color(self.foregroundRole()))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.text)
            return
        source = shown_part(self.image, self.vertical)
        size = source.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        target = QRect(0, 0, size.width(), size.height())
        target.moveCenter(self.rect().center())
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(target, self.image, source)


class OnlineVideo(QWidget):
    fetched = Signal(str)                # the video id, sent from the download thread

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.video_id = ""
        self._fetching: set[str] = set()
        layout = QVBoxLayout(self)
        self.picture = _Picture()
        layout.addWidget(self.picture, 1)
        self.button = _primary("Watch on YouTube")
        self.button.setIcon(theme.icon("fa6s.play"))
        self.button.setToolTip("Opens the video in your browser. A scheduled one plays only when the "
                               "browser is signed in to your channel.")
        self.button.clicked.connect(self.watch)
        layout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignHCenter)
        self.fetched.connect(self._arrived)

    def show_video(self, video_id: str, url: str = "", vertical: bool = False) -> None:
        self.video_id, self.picture.vertical = video_id, vertical
        self._load()
        if thumbnails.stale(video_id) and video_id not in self._fetching:
            self._fetching.add(video_id)
            if self.picture.image.isNull():
                self.picture.text = "Loading the thumbnail…"
            threading.Thread(target=self._fetch, args=(video_id, url), daemon=True).start()

    def watch(self) -> None:
        if self.video_id:
            QDesktopServices.openUrl(QUrl(watch_url(self.video_id)))

    def _load(self) -> None:
        self.picture.image = QImage(str(thumbnails.path(self.video_id)))
        self.picture.text = "No thumbnail"
        self.picture.update()

    def _fetch(self, video_id: str, url: str) -> None:
        try:
            thumbnails.download(video_id, url)
        finally:
            try:
                self.fetched.emit(video_id)
            except RuntimeError:                  # the window closed meanwhile
                pass

    def _arrived(self, video_id: str) -> None:
        self._fetching.discard(video_id)
        if video_id == self.video_id:
            self._load()

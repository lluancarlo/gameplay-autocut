"""The pictures of the videos that are only on YouTube."""

import os
import time

import pytest

from src import thumbnails

_download = thumbnails.download          # conftest replaces it; this is the real one


class _Response:
    def __init__(self, status, content):
        self.status_code, self.content = status, content


def test_a_picture_is_kept_and_read_again_after_a_month(monkeypatch):
    import requests

    asked = []
    monkeypatch.setattr(requests, "get", lambda url, **_k: asked.append(url) or _Response(200, b"\xff\xd8jpg"))
    assert thumbnails.stale("abc") and _download("abc")
    assert asked == ["https://i.ytimg.com/vi/abc/hqdefault.jpg"]
    assert thumbnails.path("abc").read_bytes() == b"\xff\xd8jpg" and not thumbnails.stale("abc")
    old = time.time() - thumbnails.MAX_AGE - 60
    os.utime(thumbnails.path("abc"), (old, old))
    assert thumbnails.stale("abc")
    # a failed read keeps the older copy
    monkeypatch.setattr(requests, "get", lambda *_a, **_k: _Response(404, b"no"))
    assert not _download("abc", "https://x/y.jpg") and thumbnails.path("abc").is_file()
    thumbnails.remove(["abc", "never-there"])
    assert not thumbnails.path("abc").exists()


def test_an_id_cannot_leave_the_folder():
    with pytest.raises(ValueError):
        thumbnails.path("../account/token")


def test_a_video_only_on_youtube_shows_its_picture_and_opens_in_the_browser(monkeypatch):
    widgets = pytest.importorskip("PySide6.QtWidgets")
    _app = widgets.QApplication.instance() or widgets.QApplication([])
    from PySide6.QtGui import QImage

    from src import online_video

    opened = []
    monkeypatch.setattr(online_video.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    image = QImage(16, 9, QImage.Format.Format_RGB32)
    image.fill(0)
    thumbnails.path("abc").parent.mkdir(parents=True)
    assert image.save(str(thumbnails.path("abc")))
    view = online_video.OnlineVideo()
    view.show_video("abc")
    assert not view.picture.image.isNull()
    view.button.click()
    view.show_video("none-yet")
    assert view.picture.image.isNull()
    assert opened == ["https://www.youtube.com/watch?v=abc"]


def test_the_borders_youtube_adds_to_a_vertical_video_are_cut_off():
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtGui import QImage

    from src.online_video import shown_part

    for width, height in ((1280, 720), (480, 360)):          # the 4:3 size has bars above and below too
        image = QImage(width, height, QImage.Format.Format_RGB32)
        part = shown_part(image, True)
        assert abs(part.width() / part.height() - 9 / 16) < 0.01
        assert part.height() == width * 9 // 16 and abs(part.center().x() - image.rect().center().x()) <= 1
        assert shown_part(image, False) == image.rect()

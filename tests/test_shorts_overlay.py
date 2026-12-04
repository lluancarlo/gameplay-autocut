"""Text on video: captions, the title, or nothing -- the option, the title's wrapping and ASS, the preview."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src import captions, shorts  # noqa: E402
from src.moments.speech import Word  # noqa: E402


def test_overlay_option_and_old_checkbox():
    assert captions.overlay_of("title") == "title"
    assert captions.overlay_of("NONE") == "none"
    assert captions.overlay_of("", True) == "captions"      # an older build's Captions ticked
    assert captions.overlay_of("", False) == "none"         # ... and unticked
    assert captions.overlay_of("nonsense", True) == "captions"


def test_title_wraps_to_three_lines_at_most():
    rows = captions.wrap_title("Policia persegue o bandido pela cidade inteira e acaba em um acidente enorme na ponte velha")
    assert 1 < len(rows) <= 3 and all(len(r) <= captions.TITLE_WIDTH for r in rows)
    assert rows[-1].endswith("…")
    assert captions.wrap_title("Short one") == ["Short one"]
    assert captions.wrap_title("  ") == []


def test_title_ass_is_in_the_top_band_for_the_whole_reel(tmp_path):
    path = captions.write_title(tmp_path / "t.ass", "Crazy chase {x}\nover the bridge", 20.0, band=400)
    text = path.read_text(encoding="utf-8")
    assert "Dialogue: 0,0:00:00.00,0:00:21.00,Title" in text and "\\N" in text and "{x}" not in text
    assert ",8,60,60," in text                              # top-centre alignment
    assert captions.write_title(tmp_path / "e.ass", " ", 5.0) is None
    assert captions.filter_arg(path).startswith("ass='")


def test_title_shrinks_to_a_small_band():
    _rows, big, _m = captions.title_layout("A title that wraps onto several lines for sure", 600)
    _rows, small, margin = captions.title_layout("A title that wraps onto several lines for sure", 150)
    assert small < big == captions.TITLE_SIZE and margin >= 10


def test_caption_at_the_playhead():
    ws = [Word(1.0, 1.4, "um", "pt"), Word(1.5, 1.9, "dois", "pt"), Word(9.0, 9.4, "fim", "pt")]
    groups = captions.chunks(ws)
    assert captions.caption_at(groups, [], 1.6)[0] == [("UM", False), ("DOIS", True)]
    assert captions.caption_at(groups, [], 5.0)[0] is None
    lines = captions.game_lines([{"t": 3.0, "text": "Hello"}])
    assert captions.caption_at(groups, lines, 3.0)[1] == "Hello"


def _drawn(**what):
    QtGui = pytest.importorskip("PySide6.QtGui")
    QtCore = pytest.importorskip("PySide6.QtCore")
    from src.reel_player import compose, draw_overlay

    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])  # noqa: F841
    settings = shorts.Settings.load()
    image = QtGui.QImage(640, 360, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(30, 30, 30))
    out = QtGui.QImage(270, 480, QtGui.QImage.Format.Format_RGB32)
    out.fill(QtGui.QColor(0, 0, 0))
    painter = QtGui.QPainter(out)
    rect = QtCore.QRectF(0, 0, 270, 480)
    compose(painter, rect, image, QtCore.QSize(640, 360), settings, "bars")
    before = out.copy()
    draw_overlay(painter, rect, settings, QtCore.QSize(640, 360), "bars", **what)
    painter.end()
    return before, out


def _changed(before, after, y0, y1):
    return any(before.pixel(x, y) != after.pixel(x, y) for y in range(y0, y1) for x in range(0, 270, 2))


def test_preview_draws_the_title_in_the_top_band():
    before, after = _drawn(title="Crazy chase over the bridge")
    assert _changed(before, after, 0, 150)                 # the top band (canvas 0..~600 of 1920)
    assert not _changed(before, after, 200, 480)           # not over the gameplay or the bottom


def test_preview_draws_captions():
    before, after = _drawn(voice=[("OLHA", False), ("ISSO", True)], game="Hello there")
    assert _changed(before, after, 330, 480) and _changed(before, after, 60, 200)
    same_before, same_after = _drawn()
    assert not _changed(same_before, same_after, 0, 480)


def test_player_picks_the_overlay_at_the_playhead(tmp_path):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])  # noqa: F841
    from src.reel_player import Reel, ReelPlayer

    player = ReelPlayer()
    player.reel = Reel([(10.0, 20.0)])
    player.set_overlay("title", "My title")
    assert player.overlay_now() == {"title": "My title"}
    player._file_pos = 11.6
    player.set_overlay("captions", "", [Word(11.5, 11.9, "oi", "pt")], [])
    assert player.overlay_now()["voice"] == [("OI", True)]
    player.set_overlay("none")
    assert player.overlay_now() == {}

"""Text on video: captions, the title, or nothing -- the option, the title's wrapping and ASS, the preview."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src import captions, shorts  # noqa: E402
from src.moments.speech import Word  # noqa: E402
from src.reel_elements import CAPTION_DEFAULT, TITLE_DEFAULT, Template, TextStyle  # noqa: E402


def test_title_wraps_to_three_lines_at_most():
    rows = captions.wrap_title("Policia persegue o bandido pela cidade inteira e acaba em um acidente enorme na ponte velha")
    assert 1 < len(rows) <= 3 and all(len(r) <= captions.title_width(64) for r in rows)
    assert rows[-1].endswith("…")
    assert captions.wrap_title("Short one") == ["Short one"]
    assert captions.wrap_title("  ") == []


def test_title_png_is_canvas_sized_in_colour_at_the_style_position(tmp_path):
    QtGui = pytest.importorskip("PySide6.QtGui")
    if sys.platform != "win32":
        pytest.skip("needs the Windows emoji font")
    # In its own process, as a headless render: no QGuiApplication yet, off the main thread. (This one's
    # "offscreen" platform has no fonts at all.)
    script = """
import sys, threading
from pathlib import Path
from src import title_art
from src.reel_elements import TextStyle
out, style = Path(sys.argv[1]), TextStyle(x=300, y=900, size=80)
def go():
    title_art.write(out / "t.png", style, "Go \\U0001F525")
    assert title_art.write(out / "e.png", style, " ") is None
    assert title_art.write(out / "n.png", None, "No style, no title") is None
thread = threading.Thread(target=go)
thread.start()
thread.join()
"""
    subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=True, cwd=Path(__file__).parents[1])
    image = QtGui.QImage(str(tmp_path / "t.png"))
    assert (image.width(), image.height()) == (1080, 1920)
    painted = [(x, y, image.pixelColor(x, y)) for y in range(0, 1920, 3) for x in range(0, 1080, 3)
               if image.pixelColor(x, y).alpha() > 200]
    assert painted and all(100 < x < 500 and 820 < y < 990 for x, y, _c in painted)
    assert any(c.red() > 200 and c.blue() < 80 for _x, _y, c in painted)           # the flame keeps its colour


def test_caption_ass_is_at_the_style_position_in_its_colour(tmp_path):
    ws = [Word(1.0, 1.4, "oi", "pt")]
    caption = TextStyle(x=500, y=1500, size=80, color="#00ff00")
    path = captions.write(tmp_path / "b.ass", 0, 10, caption=caption, voice_words=ws)
    text = path.read_text(encoding="utf-8")
    assert "Style: Voice,Arial Black,80,&H0000FF00," in text and "\\pos(500,1500)" in text
    assert "{\\c&H00FF00&}" in text                      # the base colour comes back after the yellow word
    assert "{styles}" not in text and ",8,60,60,150,1" not in text
    assert captions.filter_arg(path).startswith("ass='")


def test_caption_at_the_playhead():
    ws = [Word(1.0, 1.4, "um", "pt"), Word(1.5, 1.9, "dois", "pt"), Word(9.0, 9.4, "fim", "pt")]
    groups = captions.chunks(ws)
    assert captions.caption_at(groups, [], 1.6) == [("UM", False), ("DOIS", True)]
    assert captions.caption_at(groups, [], 5.0) is None
    lines = captions.game_lines([Word(2.5, 3.5, "Hello", "en")])
    assert captions.caption_at(groups, lines, 3.0) == [("HELLO", False)]
    assert captions.caption_at(groups, captions.game_lines([Word(1.0, 2.0, "Hello", "en")]), 1.6)[1] == ("DOIS", True)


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
    draw_overlay(painter, rect, settings, **what)
    painter.end()
    return before, out


def _changed(before, after, y0, y1):
    return any(before.pixel(x, y) != after.pixel(x, y) for y in range(y0, y1) for x in range(0, 270, 2))


def test_preview_draws_the_title_at_its_style_position():
    before, after = _drawn(title=TITLE_DEFAULT, title_text="Crazy chase over the bridge")
    assert _changed(before, after, 0, 80)                  # canvas y 150 -> preview y ~37
    assert not _changed(before, after, 120, 480)           # not over the gameplay or the bottom
    moved = TextStyle(x=540, y=1500, size=64)
    before, after = _drawn(title=moved, title_text="Crazy chase")
    assert _changed(before, after, 340, 400) and not _changed(before, after, 0, 300)


def test_preview_draws_captions():
    before, after = _drawn(caption=CAPTION_DEFAULT, voice=[("OLHA", False), ("ISSO", True)])
    assert _changed(before, after, 330, 480) and not _changed(before, after, 0, 300)
    same_before, same_after = _drawn(caption=CAPTION_DEFAULT)
    assert not _changed(same_before, same_after, 0, 480)


def test_player_picks_the_overlay_at_the_playhead(tmp_path):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])  # noqa: F841
    from src.reel_player import Reel, ReelPlayer

    player = ReelPlayer()
    player.reel = Reel([(10.0, 20.0)])
    player.set_template(Template(title=TITLE_DEFAULT), "My title")
    assert player.overlay_now() == {} and player.title == "My title"
    player._file_pos = 11.6
    player.set_template(Template(caption=CAPTION_DEFAULT), "", [Word(11.5, 11.9, "oi", "pt")], [])
    assert player.overlay_now()["voice"] == [("OI", True)]
    player.set_template(Template())
    assert player.overlay_now() == {}


def test_sample_caption_only_while_the_style_is_set_up():
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])  # noqa: F841
    from src.reel_player import SAMPLE_CAPTION, Reel, ReelPlayer

    player = ReelPlayer()
    player.reel = Reel([(15.0, 16.0), (10.0, 20.0)], True)          # in the teaser, no words at all
    player.set_template(Template(caption=CAPTION_DEFAULT), "", [], [], editing=True)
    assert player.overlay_now()["voice"] == SAMPLE_CAPTION
    player.set_template(Template(caption=CAPTION_DEFAULT), "", [], [])
    assert player.overlay_now() == {}

"""Text on video: captions, the title, or nothing -- the option, the title's wrapping and ASS, the preview."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src import captions, reel_elements, shorts  # noqa: E402
from src.moments.speech import Word  # noqa: E402
from src.reel_elements import CAPTION_DEFAULT, TITLE_DEFAULT, Template, TextStyle  # noqa: E402


def test_overlay_option_and_old_checkbox():
    assert reel_elements.overlay_of("title") == "title"
    assert reel_elements.overlay_of("NONE") == "none"
    assert reel_elements.overlay_of("", True) == "captions"      # an older build's Captions ticked
    assert reel_elements.overlay_of("", False) == "none"         # ... and unticked
    assert reel_elements.overlay_of("nonsense", True) == "captions"


def test_title_wraps_to_three_lines_at_most():
    rows = captions.wrap_title("Policia persegue o bandido pela cidade inteira e acaba em um acidente enorme na ponte velha")
    assert 1 < len(rows) <= 3 and all(len(r) <= captions.title_width(64) for r in rows)
    assert rows[-1].endswith("…")
    assert captions.wrap_title("Short one") == ["Short one"]
    assert captions.wrap_title("  ") == []


def test_title_ass_is_at_the_style_position_for_the_whole_reel(tmp_path):
    style = TextStyle(x=300, y=222, size=50, color="#ff8000", border=4, border_color="#102030", font="Impact")
    path = captions.write(tmp_path / "t.ass", 0, 20, title=style, title_text="Crazy chase {x}\nover the bridge", offset=1.5)
    text = path.read_text(encoding="utf-8")
    assert "0:00:00.00,0:00:22.50,Title" in text and "\\N" in text and "{x}" not in text
    assert "\\pos(300,222)" in text
    assert "Style: Title,Impact,50,&H000080FF,&H0000FFFF,&H00302010," in text      # font, size, colour (BGR), outline colour
    assert ",1,4,2,5,60,60,0,1" in text                                           # outline 4, centred (an5)
    assert captions.write(tmp_path / "e.ass", 0, 5, title=style, title_text=" ") is None
    assert captions.write(tmp_path / "n.ass", 0, 5, title_text="No style, no title") is None
    assert captions.filter_arg(path).startswith("ass='")


def test_caption_and_title_share_one_file_and_no_header_patching(tmp_path):
    ws = [Word(1.0, 1.4, "oi", "pt")]
    caption = TextStyle(x=500, y=1500, size=80, color="#00ff00")
    path = captions.write(tmp_path / "b.ass", 0, 10, caption=caption, title=TITLE_DEFAULT, title_text="Hi", voice_words=ws)
    text = path.read_text(encoding="utf-8")
    assert "Style: Voice,Arial Black,80,&H0000FF00," in text and "Style: Title,Arial Black,64,&H00FFFFFF," in text
    assert "\\pos(500,1500)" in text and "\\pos(540,150)" in text
    assert "{\\c&H00FF00&}" in text                      # the base colour comes back after the yellow word
    assert "{styles}" not in text and ",8,60,60,150,1" not in text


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
    before, after = _drawn(caption=CAPTION_DEFAULT, voice=[("OLHA", False), ("ISSO", True)], game="Hello there")
    assert _changed(before, after, 330, 480) and _changed(before, after, 60, 200)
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

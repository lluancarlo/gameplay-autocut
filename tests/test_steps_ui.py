import os
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent, QWheelEvent  # noqa: E402

from src.moments.engine import Analysis, Moment  # noqa: E402
from src.timeline_view import TimelineView, View, clock, per_pixel  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


# -- the maths ---------------------------------------------------------------------------------------


def test_view_zooms_around_the_pointer_and_never_leaves_the_recording():
    view = View(100.0)
    assert (view.low, view.high) == (0.0, 100.0) and view.whole
    view.zoom(0.5, 50.0)
    assert (view.low, view.high) == (25.0, 75.0)
    view.zoom(0.5, 25.0)                       # the anchor stays where it was on screen
    assert view.low == 25.0 and view.high == pytest.approx(50.0)
    view.zoom(0.0001, 30.0)
    assert view.span == pytest.approx(2.0)     # never closer than 2 s
    view.pan(-1000)
    assert view.low == 0.0
    view.pan(1000)
    assert view.high == 100.0
    view.zoom(100, 10.0)
    assert view.whole


def test_view_shows_a_clip_and_follows_the_playhead():
    view = View(600.0)
    view.show(100, 130)
    assert (view.low, view.high) == (100.0, 130.0)
    view.show(10, 10.5)
    assert view.span == pytest.approx(2.0) and view.low == pytest.approx(9.25)
    view.show(100, 130)
    assert not view.follow(120)
    assert view.follow(140) and view.low == pytest.approx(137.0)
    assert view.t(view.x(115.0, 1000), 1000) == pytest.approx(115.0)


def test_tick_steps_follow_the_zoom():
    view = View(7200.0)
    assert view.tick_step(1800) == 600
    view.show(0, 10)
    assert view.tick_step(1800) == 0.5          # 20 labels fit in 1800 px
    view.show(0, 2)
    assert view.tick_step(1800) == 0.1
    assert clock(65.25, tenths=True) == "01:05.2" and clock(3725) == "1:02:05"


def test_per_pixel_takes_the_loudest_value_under_each_pixel():
    values = np.zeros(1000)
    values[505] = 1.0
    out = per_pixel(values, 10.0, View(100.0), 100)            # 10 values per pixel
    assert len(out) == 100 and out[50] == 1.0 and out.sum() == 1.0
    view = View(100.0)
    view.show(50, 52)                                          # 20 values over 200 pixels
    zoomed = per_pixel(values, 10.0, view, 200)
    assert len(zoomed) == 200 and 5 <= zoomed.sum() <= 15     # the loud 0.1 s covers ~10 pixels
    assert per_pixel(None, 20, View(10.0), 50).tolist() == [0.0] * 50


# -- the widget ---------------------------------------------------------------------------------------


def _mouse(widget, kind, x, y, button=Qt.MouseButton.LeftButton):
    event = QMouseEvent(kind, QPointF(x, y), QPointF(x, y), button,
                        button if kind != QMouseEvent.Type.MouseButtonRelease else Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.NoModifier)
    {QMouseEvent.Type.MouseButtonPress: widget.mousePressEvent, QMouseEvent.Type.MouseMove: widget.mouseMoveEvent,
     QMouseEvent.Type.MouseButtonRelease: widget.mouseReleaseEvent}[kind](event)


def _timeline(app):
    tl = TimelineView()
    tl.resize(412, tl.minimumHeight())          # 400 px of track over 0..100 s: 4 px per second
    tl.set_recording(100.0, [0.1] * 100, [(70, 80)], {"rate": 20, "game": np.full(2000, 0.3), "voice": None}, [])
    tl.set_moments([(0, 20, 30, True), (1, 50, 60, False)], current=0, editing=None)
    return tl


def test_clicks_seek_and_pick_and_the_ruler_pans(app):
    tl = _timeline(app)
    seeks, picks = [], []
    tl.seek.connect(seeks.append)
    tl.picked.connect(picks.append)
    band = tl.BAND[0] + 10
    _mouse(tl, QMouseEvent.Type.MouseButtonPress, 6 + 40 * 4, band)        # empty: seek
    _mouse(tl, QMouseEvent.Type.MouseMove, 6 + 45 * 4, band)               # dragging: scrub
    _mouse(tl, QMouseEvent.Type.MouseButtonRelease, 0, band)
    assert seeks == [pytest.approx(40), pytest.approx(45)]
    _mouse(tl, QMouseEvent.Type.MouseButtonPress, 6 + 55 * 4, band)        # another moment: pick it
    _mouse(tl, QMouseEvent.Type.MouseButtonRelease, 0, band)
    assert picks == [1] and len(seeks) == 2
    _mouse(tl, QMouseEvent.Type.MouseButtonPress, 6 + 25 * 4, band)        # the selected one: seek in it
    _mouse(tl, QMouseEvent.Type.MouseButtonRelease, 0, band)
    assert seeks[-1] == pytest.approx(25)
    tl.show_span(40, 60)                                                   # 20 s over 400 px
    _mouse(tl, QMouseEvent.Type.MouseButtonPress, 206, 5)                  # drag the ruler left: later
    _mouse(tl, QMouseEvent.Type.MouseMove, 106, 5)
    _mouse(tl, QMouseEvent.Type.MouseButtonRelease, 106, 5)
    assert tl.view.low == pytest.approx(45.0) and tl.view.span == pytest.approx(20.0)


def test_edges_drag_only_while_editing(app):
    tl = _timeline(app)
    dragged = []
    tl.edges_dragged.connect(lambda s, e: dragged.append((s, e)))
    band = tl.BAND[0] + 10
    _mouse(tl, QMouseEvent.Type.MouseButtonPress, 6 + 30 * 4, band)        # the end edge, not editing
    _mouse(tl, QMouseEvent.Type.MouseMove, 6 + 35 * 4, band)
    _mouse(tl, QMouseEvent.Type.MouseButtonRelease, 0, band)
    assert dragged == []
    tl.set_moments(tl.moments, current=0, editing=0)
    _mouse(tl, QMouseEvent.Type.MouseButtonPress, 6 + 30 * 4 + 2, band)    # within grab distance
    _mouse(tl, QMouseEvent.Type.MouseMove, 6 + 35 * 4, band)
    _mouse(tl, QMouseEvent.Type.MouseButtonRelease, 0, band)
    assert dragged == [(20, pytest.approx(35))]


def test_wheel_zooms_and_the_widget_paints(app):
    tl = _timeline(app)
    event = QWheelEvent(QPointF(206, 30), QPointF(206, 30), QPoint(0, 0), QPoint(0, 240),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    tl.wheelEvent(event)
    assert tl.view.span == pytest.approx(64.0) and tl.view.low < 50 < tl.view.high
    tl.set_playhead(42.0)
    assert not tl.grab().isNull()


# -- step 3 -------------------------------------------------------------------------------------------


@pytest.fixture()
def pick(app, tmp_path, monkeypatch):
    from src import steps

    monkeypatch.setattr(steps.Prefs, "save", lambda self: None)
    analysis = Analysis(Path(tmp_path / "missing.mp4"), 300.0, "en",
                        [Moment(100.0, 130.0, 120.0, 60, ["loud"]), Moment(200.0, 220.0, 210.0, 40, ["loud"])],
                        [0.1] * 300, tmp_path, {}, None, menus=[[110, 115]],
                        waveform={"rate": 20, "game": np.full(6000, 0.2, dtype=np.float16), "voice": None})
    step = steps.PickStep(steps.Prefs())
    step.min_score.setValue(0)
    step.show_analysis(analysis)
    yield step
    step.stop_for_close()


def test_a_selected_clip_zooms_the_timeline(pick):
    pick._pick_index(0)
    assert pick.current == 0 and pick.timeline.view.low < 100 and 130 < pick.timeline.view.high < 160
    assert "25.0s" in pick.range_label.text() and "5s of menu cut" in pick.range_label.text()
    assert not pick.edit_box.isEnabled()


def test_edit_cut_unlocks_nudges_and_cancel_restores(pick):
    pick._pick_index(0)
    pick._start_edit(0)
    assert pick.edit_box.isEnabled() and pick.timeline.editing == 0 and not pick.looping
    pick._nudge("start", -0.5)
    pick._nudge("end", 0.5)
    assert pick.ranges[0] == (99.5, 130.5)
    pick._edges_dragged(99.5, 129.0)
    assert pick.ranges[0] == (99.5, 129.0)
    pick._edges_dragged(140.0, 129.0)                 # never shorter than 1 s
    assert pick.ranges[0] == (128.0, 129.0)
    pick._cancel_edit()
    assert pick.ranges[0] == (100.0, 130.0) and not pick.edit_box.isEnabled() and pick.editing is None


def test_save_keeps_the_new_cut_and_an_unchanged_edit_closes_quietly(pick):
    pick._pick_index(0)
    pick._start_edit(0)
    pick._nudge("end", -0.5)
    pick._save_edit()
    assert pick.ranges[0] == (100.0, 129.5) and pick.editing is None and pick.looping
    pick._start_edit(0)
    assert pick._finish_edit() and pick.editing is None   # nothing changed: no question asked


def test_picking_another_clip_while_editing_asks(pick, monkeypatch):
    from src import steps

    pick._pick_index(0)
    pick._start_edit(0)
    pick._nudge("start", 0.5)
    monkeypatch.setattr(steps.QMessageBox, "question", lambda *a, **k: steps.QMessageBox.StandardButton.Cancel)
    pick._pick_index(1)
    QtWidgets.QApplication.processEvents()                         # the edited card is put back after the click
    assert pick.current == 0 and pick.editing == 0                 # stayed
    assert pick.cards.currentItem().data(Qt.ItemDataRole.UserRole) == 0
    monkeypatch.setattr(steps.QMessageBox, "question", lambda *a, **k: steps.QMessageBox.StandardButton.Discard)
    pick._pick_index(1)
    assert pick.current == 1 and pick.editing is None and pick.ranges[0] == (100.0, 130.0)


def test_seeking_outside_the_clip_stops_the_loop(pick):
    pick._pick_index(0)
    pick._seek(150.0)
    assert not pick.looping
    pick._seek(120.0)
    assert pick.looping


def test_space_ticks_a_focused_card_and_plays_otherwise(pick, monkeypatch):
    played = []
    monkeypatch.setattr(pick, "_toggle_play", lambda: played.append(1))
    pick._pick_index(0)
    monkeypatch.setattr(pick.cards, "hasFocus", lambda: True)
    pick._space()
    assert pick.cards.currentItem().checkState() == Qt.CheckState.Checked and not played
    monkeypatch.setattr(pick.cards, "hasFocus", lambda: False)
    pick._space()
    assert played == [1]


def test_following_never_undoes_a_pan(app):
    tl = _timeline(app)
    tl.show_span(40, 60)
    tl.set_playhead(50.0, follow=True)
    tl.set_playhead(61.0, follow=True)              # walked off the right edge: page along
    assert tl.view.low == pytest.approx(59.0)
    tl.show_span(0, 20)                             # the user looked elsewhere
    tl.set_playhead(62.0, follow=True)
    assert tl.view.low == 0.0


def test_clock_never_shows_sixty_seconds():
    assert clock(59.96, tenths=True) == "01:00.0" and clock(119.97, tenths=True) == "02:00.0"
    assert clock(59.96) == "00:59"

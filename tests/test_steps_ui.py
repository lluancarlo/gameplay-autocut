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


# -- tabs 2 and 3 -------------------------------------------------------------------------------------


def _analysis(tmp_path):
    return Analysis(Path(tmp_path / "missing.mp4"), 300.0, "en",
                    [Moment(100.0, 130.0, 120.0, 60, ["loud"], ai={"score": 8, "title": "Big jump",
                                                                 "description": "d", "why": "w"}),
                     Moment(200.0, 220.0, 210.0, 40, ["loud"])],
                    [0.1] * 300, tmp_path, {}, None, menus=[[110, 115]],
                    waveform={"rate": 20, "game": np.full(6000, 0.2, dtype=np.float16), "voice": None})


def _cut(analysis, index, session=None):
    """Moment `index` of `analysis` with its reel's cut made, as Select's Generate cut leaves it (the
    videos are stand-ins: nothing here decodes them)."""
    from src import cuts, library

    library.remember(analysis.path, "gta6")
    start, end = session.ranges[index] if session is not None else (analysis.moments[index].start,
                                                                       analysis.moments[index].end)
    reel = cuts.new(analysis.path, analysis, index, start, end)
    reel.folder.mkdir(parents=True, exist_ok=True)
    reel.cut_file.write_bytes(b"\0")
    reel.preview_file.write_bytes(b"\0")
    reel.cut_at = cuts._now()
    reel.save()
    if session is not None:
        session.refresh_reels()
    return reel


@pytest.fixture()
def tabs(app, tmp_path, monkeypatch):
    from src import steps

    monkeypatch.setattr(steps.Prefs, "save", lambda self: None)
    prefs = steps.Prefs()
    prefs.set("app/min_score", 0)
    session = steps.Session()
    clips, select = steps.ClipsTab(prefs, session), steps.SelectTab(prefs, session)
    session.load(_analysis(tmp_path))
    yield session, clips, select
    clips.stop_for_close()
    select.stop_for_close()


@pytest.fixture()
def pick(tabs):
    return tabs[1]


def test_a_selected_clip_zooms_the_timeline(pick):
    pick.open_clip(0)
    assert pick.current == 0 and pick.timeline.view.low < 100 and 130 < pick.timeline.view.high < 160
    assert "25.0s" in pick.range_label.text() and "5 s of menu cut" in pick.range_label.toolTip()
    assert "Big jump" in pick.why_label.text() and not pick.edit_box.isEnabled()


def test_edit_cut_unlocks_nudges_and_cancel_restores(pick):
    pick.open_clip(0)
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


def test_holding_the_wheel_pans_anywhere_even_while_editing(app):
    tl = _timeline(app)
    tl.set_moments([(0, 20, 30, True)], current=0, editing=0)
    tl.show_span(40, 60)                                                   # 20 s over 400 px
    seeks, edges = [], []
    tl.seek.connect(seeks.append)
    tl.edges_dragged.connect(lambda *e: edges.append(e))
    band = tl.BAND[0] + 10
    middle = Qt.MouseButton.MiddleButton
    _mouse(tl, QMouseEvent.Type.MouseButtonPress, 206, band, middle)       # on the clip band, not the ruler
    _mouse(tl, QMouseEvent.Type.MouseMove, 306, band, middle)              # drag right: earlier
    _mouse(tl, QMouseEvent.Type.MouseButtonRelease, 306, band, middle)
    assert tl.view.low == pytest.approx(35.0) and tl.view.span == pytest.approx(20.0)
    assert not seeks and not edges                                         # it only moved the view


def test_the_timeline_menu_saves_or_cancels_the_cut_being_edited(app):
    tl = _timeline(app)
    texts = [a.text() for a in tl.menu_at(6 + 25 * 4, tl.BAND[0] + 10).actions() if a.text()]
    assert not any("Save" in x for x in texts)                             # nothing being edited
    tl.set_moments([(0, 20, 30, True)], current=0, editing=0)
    saved, cancelled = [], []
    tl.save_requested.connect(lambda: saved.append(1))
    tl.cancel_requested.connect(lambda: cancelled.append(1))
    actions = {a.text(): a for a in tl.menu_at(6 + 90 * 4, tl.BAND[0] + 10).actions() if a.text()}
    assert list(actions)[:2] == ["✔  Save cut", "✖  Cancel edit"]          # anywhere on the timeline
    actions["✔  Save cut"].trigger()
    actions["✖  Cancel edit"].trigger()
    assert saved == [1] and cancelled == [1]


def test_save_and_cancel_say_whether_there_is_anything_to_save(pick):
    pick.open_clip(0)
    assert not pick.save_button.isEnabled() and pick.edit_state.text() == ""
    pick._start_edit(0)
    assert pick.save_button.isEnabled() and pick.cancel_edit_button.isEnabled()
    assert "No changes" in pick.edit_state.text()
    pick._nudge("end", -0.5)
    assert "Not saved" in pick.edit_state.text()
    pick.timeline.save_requested.emit()                                    # right-click → Save cut
    assert pick.editing is None and pick.ranges[0] == (100.0, 129.5) and not pick.save_button.isEnabled()
    pick._start_edit(0)
    pick._nudge("start", 1.0)
    pick.timeline.cancel_requested.emit()                                  # right-click → Cancel edit
    assert pick.editing is None and pick.ranges[0] == (100.0, 129.5) and pick.edit_state.text() == ""


def test_save_keeps_the_new_cut_and_an_unchanged_edit_closes_quietly(pick):
    pick.open_clip(0)
    pick._start_edit(0)
    pick._nudge("end", -0.5)
    pick._save_edit()
    assert pick.ranges[0] == (100.0, 129.5) and pick.editing is None and pick.looping
    pick._start_edit(0)
    assert pick.finish_edit() and pick.editing is None   # nothing changed: no question asked


def test_picking_another_clip_while_editing_asks(pick, monkeypatch):
    from src import steps

    pick.open_clip(0)
    pick._start_edit(0)
    pick._nudge("start", 0.5)
    monkeypatch.setattr(steps.QMessageBox, "question", lambda *a, **k: steps.QMessageBox.StandardButton.Cancel)
    pick.open_clip(1)
    QtWidgets.QApplication.processEvents()                         # the edited clip is put back after the click
    assert pick.current == 0 and pick.editing == 0                 # stayed
    assert pick.cards.currentItem().data(Qt.ItemDataRole.UserRole) == 0
    monkeypatch.setattr(steps.QMessageBox, "question", lambda *a, **k: steps.QMessageBox.StandardButton.Discard)
    pick.open_clip(1)
    assert pick.current == 1 and pick.editing is None and pick.ranges[0] == (100.0, 130.0)


def test_seeking_outside_the_clip_stops_the_loop(pick):
    pick.open_clip(0)
    pick._seek(150.0)
    assert not pick.looping
    pick._seek(120.0)
    assert pick.looping


def test_ctrl_wheel_anywhere_in_the_tab_zooms_the_timeline(pick, monkeypatch):
    from src import steps

    pick.resize(1200, 800)
    pick.open_clip(0)
    span = pick.timeline.view.span
    monkeypatch.setattr(pick, "isVisible", lambda: True)
    over_list = pick.cards.mapToGlobal(QPoint(5, 5))
    monkeypatch.setattr(steps.QCursor, "pos", staticmethod(lambda: over_list))
    ctrl = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120), Qt.MouseButton.NoButton,
                       Qt.KeyboardModifier.ControlModifier, Qt.ScrollPhase.NoScrollPhase, False)
    assert pick.eventFilter(pick.cards.viewport(), ctrl)          # over the list: zoom, not scroll
    assert pick.timeline.view.span == pytest.approx(span * 0.8)
    plain = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120), Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    assert not pick.eventFilter(pick.cards.viewport(), plain)     # plain wheel: the list scrolls
    outside = pick.mapToGlobal(QPoint(-50, -50))
    monkeypatch.setattr(steps.QCursor, "pos", staticmethod(lambda: outside))
    assert not pick.eventFilter(pick.cards.viewport(), ctrl)      # not over this tab: not ours
    on_timeline = pick.timeline.mapToGlobal(QPoint(pick.timeline.width() // 4, 30))
    monkeypatch.setattr(steps.QCursor, "pos", staticmethod(lambda: on_timeline))
    anchor = pick.timeline._t(pick.timeline.width() // 4)
    before = pick.timeline.view.x(anchor, pick.timeline.width())
    assert pick.eventFilter(object(), ctrl)                       # any object (the video's native window)
    assert pick.timeline.view.x(anchor, pick.timeline.width()) == pytest.approx(before, abs=1)   # around the pointer


def test_edit_cut_again_on_the_same_clip_keeps_the_original(pick):
    pick.open_clip(0)
    pick._start_edit(0)
    pick._nudge("start", 0.5)
    pick._start_edit(0)
    assert pick.edit_from == (100.0, 130.0)
    pick._cancel_edit()
    assert pick.ranges[0] == (100.0, 130.0)


def test_the_table_checks_highlights_and_follows_the_cuts(tabs):
    session, clips, select = tabs
    assert select.table.rowCount() == 2
    first = select._row_of(0)
    assert select._index_of(0) == 0                                # sorted by score, best first
    assert select.table.item(first, select.AI).text() == "8" and select.table.item(first, select.LENGTH).text() == "25s"
    assert select.COLUMNS == ("", "", "Status", "Score", "AI", "Detected", "Start", "Length", "Menu")
    select.table.item(first, select.CHECK).setCheckState(Qt.CheckState.Checked)
    assert select.checked == {0} and session.picked == set()      # checked is not cut yet
    assert select.generate_button.text() == "Generate cut (1)" and not select.remove_button.isEnabled()
    _cut(session.analysis, 0, session)
    first = select._row_of(0)
    assert session.picked == {0} and select.table.item(first, select.STATUS).text() == "✂ Cut"
    assert select.table.item(first, select.SCORE).background().color().alpha() > 0      # its own colour
    assert clips._card(0).background().color().alpha() > 0                              # tab 2 shows it too
    session.set_range(0, 100.0, 140.0)                             # moved in Moments after the cut
    first = select._row_of(0)
    assert select.table.item(first, select.LENGTH).text() == "35s"
    assert session.status(0) == "changed" and select.table.item(first, select.STATUS).text() == "Changed"
    assert select.table.cellWidget(first, select.STATUS).text() == "Regenerate cut"
    session.analysis.min_ai = 6.0                                  # an analysis with a minimum AI score
    select.checked = set()
    select.min_score.setValue(9.0)                                 # the AI gave 8 ...
    assert not select.table.isRowHidden(select._row_of(0))         # ... but a clip with a cut stays
    assert select.table.isRowHidden(select._row_of(1))             # not reviewed: hidden
    opened = []
    select.open_clip.connect(opened.append)
    select._open_row(select._row_of(1))
    assert opened == [1]


def test_generate_cut_regenerates_and_remove_keeps_the_edits(tabs, monkeypatch):
    from src import cuts, reel_elements, steps

    session, _clips, select = tabs
    session.analysis.path.write_bytes(b"recording")
    made = []

    def make(reel, source, cancel=None, progress=None):            # what cuts.make leaves, without ffmpeg
        made.append((reel.id, reel.start, reel.end))
        reel.cut_file.parent.mkdir(parents=True, exist_ok=True)
        reel.cut_file.write_bytes(b"\0")
        reel.preview_file.write_bytes(b"\0")
        reel.cut_at = cuts._now()
        reel.save()
        return reel

    monkeypatch.setattr(steps.cuts, "make", make)
    monkeypatch.setattr(select.runner, "start", lambda job, cancel, done, *_r: done(job(lambda _l: None,
                                                                                       lambda *_a: None)))
    select.generate([0, 1])
    assert session.picked == {0, 1} and [m[1:] for m in made] == [(100.0, 130.0), (200.0, 220.0)]
    reel = session.reels[0]
    reel.edits = reel_elements.ReelEdits(title="Mine")              # edited in Edit
    reel.save()
    session.set_range(0, 99.0, 130.0)                              # a second earlier, in Moments
    assert select.state(0) == "changed"
    select.generate([0])
    again = session.reels[0]
    assert made[-1] == (reel.id, 99.0, 130.0) and again.id == reel.id and again.edits.title == "Mine"
    assert select.state(0) == "cut"
    monkeypatch.setattr(steps.QMessageBox, "question", lambda *a, **k: steps.QMessageBox.StandardButton.Yes)
    select.remove([0])
    gone = cuts.load(reel.folder)
    assert not gone.cut_file.exists() and not gone.preview_file.exists() and gone.edits.title == "Mine"
    assert select.state(0) == "" and session.picked == {1}


def test_tabs_unlock_in_order_and_an_unsaved_cut_holds_the_tab(app, tmp_path, monkeypatch):
    from src import gui, steps

    monkeypatch.setattr(steps.Prefs, "save", lambda self: None)
    window = gui.MainWindow()
    try:
        enabled = lambda: [window.tabs.isTabEnabled(i) for i in range(4)]   # noqa: E731
        assert enabled() == [True, False, False, False]
        window._loaded(_analysis(tmp_path))
        assert enabled() == [True, True, True, False] and window.tabs.currentIndex() == window.CLIPS
        _cut(window.session.analysis, 1, window.session)
        assert enabled() == [True, True, True, True]
        window.clips_tab.open_clip(0)
        window.clips_tab._start_edit(0)
        window.clips_tab._nudge("end", 0.5)
        monkeypatch.setattr(steps.QMessageBox, "question", lambda *a, **k: steps.QMessageBox.StandardButton.Cancel)
        window.tabs.setCurrentIndex(window.SELECT)
        assert window.tabs.currentIndex() == window.CLIPS              # stayed to finish the cut
        monkeypatch.setattr(steps.QMessageBox, "question", lambda *a, **k: steps.QMessageBox.StandardButton.Save)
        window.tabs.setCurrentIndex(window.SHORTS)
        assert window.tabs.currentIndex() == window.SHORTS and window.shorts_tab.reels[0].start == 200.0
        window._analysis_running(True)
        assert enabled() == [True, False, False, True]                 # Edit needs no analysis: its reels are cut
    finally:
        for step in window.steps:
            step.stop_for_close()
        window._stop_monitoring()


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


# -- tab 4: the reel player ---------------------------------------------------------------------------


def test_reel_clock_runs_over_the_pieces_back_to_back():
    from src.reel_player import Reel

    reel = Reel([(118.0, 119.5), (100.0, 110.0), (115.0, 130.0)], teaser=True)
    assert reel.length == pytest.approx(26.5)
    assert reel.to_file(0.5) == (0, 118.5)
    assert reel.to_file(1.5) == (1, 100.0)                 # the clip starts right after the teaser
    assert reel.to_file(12.0) == (2, pytest.approx(115.5))  # over the menu, 110-115
    assert reel.to_file(99) == (2, 130.0)                  # clamped to the end
    assert reel.to_reel(2, 115.5) == pytest.approx(12.0)
    assert reel.joins() == [pytest.approx(1.5), pytest.approx(11.5)]
    assert reel.gap(1) == (110.0, 115.0)


def test_reel_pieces_match_what_the_render_cuts():
    from src import pipeline

    item = {"start": 100.0, "end": 130.0, "peak": 120.0, "best_at": None, "menus": [[110, 115]]}
    assert pipeline.reel_pieces(item, None) == [(100.0, 110.0), (115.0, 130.0)]
    assert pipeline.reel_pieces(item, (119.25, 120.75)) == [(119.25, 120.75), (100.0, 110.0), (115.0, 130.0)]


def _frame_image():
    from PySide6.QtGui import QColor, QImage

    image = QImage(1920, 1080, QImage.Format.Format_RGB32)
    image.fill(QColor(0, 0, 255))
    for x in range(860, 1060):                            # a white stripe down the middle
        for y in range(0, 1080, 1):
            image.setPixelColor(x, y, QColor(255, 255, 255))
    return image


def test_bars_preview_draws_the_render_geometry(app):
    from PySide6.QtCore import QRectF, QSize
    from PySide6.QtGui import QImage, QPainter

    from src import shorts
    from src.reel_player import compose

    settings = shorts.Settings(1080, 1920, 0.5, 0, 0.75, 8.0, 8, (0, 0, 0, 0))
    out = QImage(108, 192, QImage.Format.Format_RGB32)
    painter = QPainter(out)
    compose(painter, QRectF(0, 0, 108, 192), _frame_image(), QSize(1920, 1080), settings, "bars")
    painter.end()
    middle = out.pixelColor(54, 96)                        # foreground: the stripe, full brightness
    assert middle.red() > 240 and middle.blue() > 240
    edge = out.pixelColor(5, 96)                           # foreground, beside the stripe: blue
    assert edge.blue() > 240 and edge.red() < 30
    bar = out.pixelColor(5, 10)                            # the blurred bar, darkened to 75 %
    assert 150 < bar.blue() < 215 and bar.red() < 60


@pytest.fixture()
def reels(app, tmp_path, monkeypatch):
    from src import steps
    from src.evaluation import picks

    monkeypatch.setattr(steps.Prefs, "save", lambda self: None)
    monkeypatch.setattr(picks, "default_folder", lambda: tmp_path / "eval")   # never the real eval set
    prefs = steps.Prefs()
    prefs.set("framing/mode", "bars")
    monkeypatch.setattr("src.reels_panel.grab_frame", lambda *a: None)   # the preview is not a real video
    tab = steps.ShortsStep(prefs)
    analysis = _analysis(tmp_path)
    made = [_cut(analysis, 0), _cut(analysis, 1)]
    tab.prepare()
    yield tab, analysis, made, tmp_path
    tab.stop_for_close()


def _pick(tab, n):
    """Select the n-th reel of the list (the list also has a line per recording)."""
    tab.clip_list.setCurrentRow(tab._row_of(tab.reels[n]))


def test_picking_a_reel_loads_its_pieces_into_the_player(reels):
    tab, _analysis_, _made, _tmp = reels
    assert len(tab.reels) == 2 and tab.clip_list.count() == 3          # a line for the recording, then its reels
    assert tab._reel(0) is None and tab._reel(tab.clip_list.currentRow()) is tab.reels[0]
    assert tab.player.reel.pieces == [(100.0, 110.0), (115.0, 130.0)] and not tab.player.file_mode
    assert tab.player.source() == tab.reels[0].preview_file             # the 1080p preview, not the recording
    assert not tab.file_button.isEnabled() and tab.one_button.isEnabled()
    tab.panel.add_element("teaser")
    assert tab.player.reel.teaser and tab.player.reel.pieces[0] == (119.25, 120.75)
    _pick(tab, 1)
    assert tab.player.reel.pieces[-1] == (200.0, 220.0)


def test_elements_follow_the_selected_reel_and_apply_to_all(reels):
    tab, _analysis_, made, _tmp = reels
    assert set(tab.panel.reels) == {r.id for r in made}
    tab.panel.add_element("title")                    # reel 1 only
    assert tab.player.template.title is not None
    _pick(tab, 1)
    assert tab.player.template.title is None and tab.panel.template.title is None
    _pick(tab, 0)
    assert tab.player.template.title is not None
    tab.panel.apply_to_all()
    _pick(tab, 1)
    assert tab.player.template.title is not None


def test_framing_is_per_reel_and_the_last_one_set_starts_the_next(reels):
    from src import cuts

    tab, _analysis_, made, _tmp = reels
    tab.panel.zoom.setValue(0.8)                       # reel 1
    assert cuts.load(made[0].folder).framing["zoom"] == pytest.approx(0.8)
    _pick(tab, 1)                                      # no framing of its own: the last one set
    assert tab.panel.zoom.value() == pytest.approx(0.8) and tab.reels[1].framing is None
    tab.panel.zoom.setValue(0.5)
    _pick(tab, 0)
    assert tab.panel.zoom.value() == pytest.approx(0.8)
    _pick(tab, 1)
    assert tab.panel.zoom.value() == pytest.approx(0.5)


def test_generating_keeps_the_preview_with_its_teaser_and_elements(reels):
    tab, _analysis_, _made, tmp = reels
    tab.panel.add_element("teaser")
    tab.panel.add_element("title")
    before = (list(tab.player.reel.pieces), tab.player.reel.teaser, tab.player.template.title)
    reel = tab.reels[0]
    reel.final_file.write_bytes(b"")
    tab._rendering = [reel]
    tab._rendered([reel.final_file])
    assert tab.preview_button.isChecked() and not tab.file_button.isChecked() and not tab.player.file_mode
    assert tab.file_button.isEnabled()                 # the finished file is one click away
    assert (list(tab.player.reel.pieces), tab.player.reel.teaser, tab.player.template.title) == before
    assert tab.panel.teaser_span() is not None and tab.render_count == 1
    assert tab.last_rendered() == reel.final_file


def test_a_rendered_reel_plays_as_the_file_and_survives_coming_back(reels):
    from src import cuts

    tab, _analysis_, made, tmp = reels
    reel = tab.reels[0]
    reel.final_file.write_bytes(b"")
    reel.rendered_at = cuts._now()                    # as cuts.render leaves it
    reel.save()
    tab._rendering = [reel]
    tab._rendered([reel.final_file])
    row = tab._row_of(tab.reels[0])
    assert "✅" in tab.clip_list.item(row).text()
    tab.file_button.click()                           # the file, when asked for
    assert tab.file_button.isChecked() and tab.player.file_mode and tab.player.source() == reel.final_file
    titles = reel.folder.parent / "missing_titles.txt"
    assert titles.read_text(encoding="utf-8").startswith(f"{reel.id}\n  Title: Big jump")
    labels = list((tmp / "eval" / "labels").glob("*.json"))
    assert len(labels) == 1 and '"rating": 3' in labels[0].read_text(encoding="utf-8")   # the reel is a label now
    tab.prepare()                                     # back from another tab: still rendered
    row = tab._row_of(tab.reels[0])
    assert "✅" in tab.clip_list.item(row).text() and tab.file_button.isEnabled()
    again = cuts.load(reel.folder)                    # its cut made again in Select (moved in Moments)
    again.cut_at = "9999-01-01T00:00:00"
    again.save()
    tab.prepare()
    row = tab._row_of(tab.reels[0])
    assert "🔄" in tab.clip_list.item(row).text() and tab.reels[0].outdated()
    assert tab.go_button.text() == "Generate 2 reels"


def test_a_reel_already_uploaded_is_not_in_edit(reels):
    from src import youtube

    tab, _analysis_, made, _tmp = reels
    made[0].final_file.write_bytes(b"")
    youtube.record_render("gta6", [(made[0].final_file, 100.0, 130.0, "t", "")])
    videos = youtube.VideoList.load()
    videos.shorts[0].video_id = "abc"
    videos.save()
    tab.prepare()
    assert [r.id for r in tab.reels] == [made[1].id]

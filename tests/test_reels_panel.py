import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtGui import QPixmap  # noqa: E402

from src import reel_elements, reels_panel  # noqa: E402
from src.reel_player import ReelBar, Reel, drag_seconds  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture()
def panel(app, tmp_path, monkeypatch):
    from src import steps

    monkeypatch.setattr(steps, "settings_file", lambda: tmp_path / "s.ini")
    monkeypatch.setattr(reels_panel, "grab_frame", lambda path, *a: QPixmap(1920, 1080))
    prefs = steps.Prefs()
    prefs.set("shorts/overlay", "none")
    prefs.set("shorts/teaser", False)
    panel = reels_panel.ReelsPanel(prefs)
    panel.set_recording(tmp_path / "rec.mp4")
    panel.set_reel({"start": 100.0, "end": 130.0, "peak": 120.0, "best_at": None, "menus": [], "title": "Big jump"})
    return panel


def _kinds(panel):
    return [panel.element_list.item(i).data(reels_panel.Qt.ItemDataRole.UserRole) for i in range(panel.element_list.count())]


def test_add_and_remove_elements(panel):
    assert _kinds(panel) == []
    seen = []
    panel.reel_changed.connect(lambda: seen.append("reel"))
    panel.add_element("caption")
    panel.add_element("title")
    panel.add_element("caption")                       # one of each
    panel.add_element("teaser")
    assert _kinds(panel) == ["teaser", "caption", "title"] and "reel" in seen
    assert panel.add_menu.isEmpty() and not panel.add_button.isEnabled()
    saved = reel_elements.load_edits(panel.recording)["100.00-130.00"].template
    assert saved.caption and saved.title and saved.teaser
    panel.element_list.setCurrentRow(1)
    panel._remove_element()                            # the caption
    assert _kinds(panel) == ["teaser", "title"] and [a.text() for a in panel.add_menu.actions()] == ["Caption"]
    assert reel_elements.load_edits(panel.recording)["100.00-130.00"].template.caption is None


def test_a_style_change_is_saved_and_announced(panel):
    panel.add_element("caption")
    seen = []
    panel.template_changed.connect(lambda: seen.append(1))
    panel.caption_form.x_box.setValue(300)
    panel.caption_form.color.set_color("#ff0000")
    panel.caption_form.color.changed.emit()
    assert seen and panel.template.caption.x == 300 and panel.template.caption.color == "#ff0000"
    saved = reel_elements.load_edits(panel.recording)["100.00-130.00"].template
    assert saved.caption.x == 300 and saved.caption.color == "#ff0000"
    assert reel_elements.load_template(panel.prefs, panel.prefs.get("app/game")).caption is None   # the legacy one is untouched


REEL_B = {"start": 200.0, "end": 230.0, "peak": 220.0, "best_at": None, "menus": [], "title": "Other"}


def test_elements_are_per_reel(panel):
    panel.cuts = [(100.0, 130.0), (200.0, 230.0)]
    panel.add_element("caption")
    panel.set_reel(REEL_B)
    assert _kinds(panel) == [] and panel.template.caption is None          # reel B starts from the (empty) legacy
    panel.add_element("title")
    panel.set_reel({"start": 100.0, "end": 130.0, "peak": 120.0, "best_at": None, "menus": [], "title": "Big jump"})
    assert _kinds(panel) == ["caption"]
    again = reels_panel.ReelsPanel(panel.prefs)                             # a new session reads the sidecar
    again.set_recording(panel.recording)
    again.set_reel(REEL_B)
    assert _kinds(again) == ["title"]


def test_a_new_reel_starts_from_the_legacy_template(panel):
    style = reel_elements.TextStyle(x=10, y=20, size=33)
    reel_elements.save_template(panel.prefs, panel.prefs.get("app/game"),
                                reel_elements.Template(caption=style, title=None, teaser=True))
    panel.reload()
    assert _kinds(panel) == ["teaser", "caption"] and panel.template.caption == style
    assert not reel_elements.sidecar(panel.recording).exists()              # nothing saved until the reel is edited
    panel.caption_form.x_box.setValue(99)
    own = reel_elements.load_edits(panel.recording)["100.00-130.00"].template
    assert own.caption.x == 99 and own.caption.size == 33 and own.teaser
    panel.add_element("title")
    assert panel.template.title == reel_elements.TITLE_DEFAULT


def test_apply_to_all_reels(panel):
    panel.cuts = [(100.0, 130.0), (200.0, 230.0), (300.0, 330.0)]
    panel.add_element("caption")
    panel.add_element("teaser")
    panel.add_element("title")
    panel.caption_form.x_box.setValue(123)
    panel.teaser_transition.setCurrentIndex(1)                              # Cut
    panel.set_span((110.0, 112.0))
    panel._title_edited("Mine")
    seen = []
    panel.template_changed.connect(lambda: seen.append(1))
    panel.apply_to_all()
    assert seen
    edits = reel_elements.load_edits(panel.recording)
    for k in ("200.00-230.00", "300.00-330.00"):
        assert edits[k].template == panel.template and edits[k].template.caption.x == 123
        assert edits[k].transition == "cut"
        assert edits[k].teaser is None and edits[k].title is None           # not the times, not the text
    assert edits["100.00-130.00"].teaser == pytest.approx((110.0, 112.0)) and edits["100.00-130.00"].title == "Mine"


def test_title_text_is_per_reel(panel):
    panel.add_element("title")
    assert panel.title_text() == "Big jump"
    panel._title_edited("Mine")
    assert panel.title_text() == "Mine"
    assert reel_elements.load_edits(panel.recording)["100.00-130.00"].title == "Mine"
    panel._title_reset()
    edits = reel_elements.load_edits(panel.recording)["100.00-130.00"]
    assert panel.title_text() == "Big jump" and edits.title is None and edits.template.title    # the element stays


def test_webcam_pixels_round_trip(panel):
    panel.mode.setCurrentIndex(1)
    assert panel.cam_box.isEnabled() and not panel.zoom.isEnabled()
    panel.cam_spins["X"].setValue(960)
    panel.cam_spins["Y"].setValue(108)
    panel.cam_spins["W"].setValue(480)
    panel.cam_spins["H"].setValue(540)
    assert panel.selector.rect_n == pytest.approx((0.5, 0.1, 0.25, 0.5))
    assert reels_panel.parse_rect(panel.prefs.get("framing/cam_rect")) == pytest.approx((0.5, 0.1, 0.25, 0.5))
    panel.selector.set_rect((0.25, 0.5, 0.5, 0.25))                  # a drag moves the boxes
    assert [s.value() for s in panel.cam_spins.values()] == [480, 540, 960, 270]
    assert reels_panel.rect_to_pixels((0.25, 0.5, 0.5, 0.25), 1920, 1080) == (480, 540, 960, 270)


def test_teaser_fields_and_edits(panel):
    panel.add_element("teaser")
    assert (panel.teaser_start.value(), panel.teaser_stop.value()) == pytest.approx((19.25, 20.75))        # seconds from the start of the cut
    panel.teaser_start.setValue(10.0)
    panel.teaser_stop.setValue(13.0)
    assert panel.teaser_span() == pytest.approx((110.0, 113.0))
    assert reel_elements.load_edits(panel.recording)["100.00-130.00"].teaser == pytest.approx((110.0, 113.0))
    panel._teaser_auto()
    assert panel.teaser_span() == pytest.approx((119.25, 120.75))


def test_dragging_the_teaser_math():
    cut = (100.0, 130.0)
    assert reels_panel.dragged_span("move", (110.0, 112.0), 5.0, cut) == (115.0, 117.0)
    assert reels_panel.dragged_span("move", (110.0, 112.0), -50.0, cut) == (100.0, 102.0)     # stays in the cut
    assert reels_panel.dragged_span("move", (127.0, 129.0), 50.0, cut) == (128.0, 130.0)
    assert reels_panel.dragged_span("stop", (110.0, 112.0), 1.0, cut) == (110.0, 113.0)
    assert drag_seconds(100, 30.0, 308) == pytest.approx(10.0)


def test_the_bar_tells_teaser_body_from_edge(app):
    bar = ReelBar()
    bar.resize(308, 26)
    bar.reel = Reel([(10.0, 13.0), (50.0, 77.0)], teaser=True)       # a 3 s teaser, then 27 s: 10 % of the bar
    edge = bar._x(3.0)
    assert bar.teaser_hit(edge) == "stop" and bar.teaser_hit(edge - 3) == "stop"
    assert bar.teaser_hit(edge - 20) == "move" and bar.teaser_hit(edge + 20) is None
    bar.reel = Reel([(50.0, 77.0)], teaser=False)
    assert bar.teaser_hit(10) is None


class _Press:
    """The part of a QMouseEvent that ReelBar reads."""

    def __init__(self, x, buttons=reels_panel.Qt.MouseButton.LeftButton):
        self._x, self._buttons = x, buttons

    def position(self):
        from PySide6.QtCore import QPointF
        return QPointF(self._x, 5)

    def button(self):
        return reels_panel.Qt.MouseButton.LeftButton

    def buttons(self):
        return self._buttons


def test_the_bar_drags_the_teaser_and_still_seeks_elsewhere(app):
    bar = ReelBar()
    bar.resize(308, 26)
    bar.reel = Reel([(10.0, 13.0), (50.0, 77.0)], teaser=True)
    seeks, drags = [], []
    bar.seek.connect(seeks.append)
    bar.teaser_dragged.connect(lambda kind, dt: drags.append((kind, round(dt, 2))))
    bar.mousePressEvent(_Press(bar._x(3.0)))                         # the edge: sizes, no seek
    bar.mouseMoveEvent(_Press(bar._x(3.0) + 10))
    bar.mouseReleaseEvent(_Press(0))
    assert not seeks and drags == [("stop", 1.15)]
    bar.mousePressEvent(_Press(bar._x(1.0)))                         # the body: a click seeks, a drag shifts
    assert seeks == [pytest.approx(1.0)]
    bar.mouseReleaseEvent(_Press(0))
    bar.mousePressEvent(_Press(bar._x(20.0)))                        # the clip: seeks, no drag
    bar.mouseMoveEvent(_Press(bar._x(25.0)))
    assert len(seeks) == 3 and len(drags) == 1


def test_the_bar_survives_no_width_and_no_length(app):
    bar = ReelBar()
    bar.resize(0, 26)
    bar.reel = Reel([(10.0, 13.0), (50.0, 77.0)], teaser=True)
    bar.mousePressEvent(_Press(2))
    bar.mouseMoveEvent(_Press(5))
    bar.mouseReleaseEvent(_Press(0))
    bar.reel = Reel([(10.0, 10.0)], teaser=True)                     # zero-length reel
    bar.resize(300, 26)
    assert bar.teaser_hit(100) is None
    bar.mousePressEvent(_Press(100))
    bar.mouseMoveEvent(_Press(120))


def test_templates_survive_prefs_save_and_older_prefs_seed_them(app, tmp_path, monkeypatch):
    from src import steps

    ini = tmp_path / "s.ini"
    monkeypatch.setattr(steps, "settings_file", lambda: ini)
    ini.write_text("[shorts]\noverlay=title\nteaser=true\n", encoding="utf-8")
    prefs = steps.Prefs()
    seeded = reel_elements.load_template(prefs, "gta6")                  # an old user: title only, teaser on
    assert seeded == reel_elements.Template(None, reel_elements.TITLE_DEFAULT, True)
    reel_elements.save_template(prefs, "gta6", reel_elements.Template(reel_elements.CAPTION_DEFAULT, None, False))
    prefs.save()
    again = steps.Prefs()
    assert reel_elements.load_template(again, "gta6") == reel_elements.Template(reel_elements.CAPTION_DEFAULT, None, False)
    again.save()                                                         # saving again keeps it
    assert reel_elements.load_template(steps.Prefs(), "gta6").caption is not None


def test_stop_length_follows_the_pointer():
    from src.reel_player import stop_length

    assert stop_length(4 + 30, 308, 27.0) == pytest.approx(3.0)       # 10 % of the bar: 3 s before 27 s
    assert stop_length(4, 308, 27.0) == 0.0


def test_teaser_fields_can_be_typed_into(panel):
    panel.add_element("teaser")
    assert not panel.teaser_start.keyboardTracking() and not panel.teaser_stop.keyboardTracking()



def test_resizing_past_the_frame_stays_inside_it(app):
    from PySide6.QtCore import QPointF

    class Move:
        def __init__(self, x, y):
            self.point = QPointF(x, y)

        def position(self):
            return self.point

    sel = reels_panel.RectSelector(QPixmap(640, 360), (0.5, 0.5, 0.25, 0.25))
    sel._drag = ("size", QPointF(0, 0), sel._px())
    sel.mouseMoveEvent(Move(-900, -900))                                    # shrink hard
    assert min(sel.rect_n[2], sel.rect_n[3]) > 0 and sel.rect_n[0] >= 0 and sel.rect_n[1] >= 0
    sel._drag = ("size", QPointF(0, 0), sel._px())
    sel.mouseMoveEvent(Move(900, 900))                                      # grow hard
    x, y, w, h = sel.rect_n
    assert x >= 0 and y >= 0 and x + w <= 1.0001 and y + h <= 1.0001
    assert reels_panel.pixels_to_rect(0, 0, 1, 1, 1920, 1080)[2] == pytest.approx(16 / 1920)


def test_the_webcam_rect_is_only_saved_when_the_user_moves_it(panel):
    panel.mode.setCurrentIndex(1)
    panel.blur.setValue(5.0)
    assert panel.prefs.get("framing/cam_rect") == ""
    assert not panel.cam_box.isHidden()
    panel.mode.setCurrentIndex(0)
    assert panel.cam_box.isHidden()
    panel.selector.set_rect((0.1, 0.1, 0.2, 0.2))
    assert panel.prefs.get("framing/cam_rect") != ""


def test_a_game_change_refreshes_the_webcam_box(panel, monkeypatch):
    monkeypatch.setattr(reels_panel, "game_webcam", lambda game: (0.0, 0.5, 0.5, 0.25))
    panel.reload()
    assert panel.selector.rect_n == (0.0, 0.5, 0.5, 0.25)
    assert [s.value() for s in panel.cam_spins.values()] == [0, 540, 960, 270]


def test_a_teaser_drag_saves_only_at_the_end(panel):
    panel.add_element("teaser")
    seen = []
    panel.reel_changed.connect(lambda: seen.append(1))
    panel.set_span((110.0, 112.0), final=False)
    assert not seen and reel_elements.load_edits(panel.recording)["100.00-130.00"].teaser is None   # only the element is saved
    assert panel.teaser_start.value() == pytest.approx(10.0)
    panel.set_span(panel.teaser_span())
    assert seen and reel_elements.load_edits(panel.recording)["100.00-130.00"].teaser == pytest.approx((110.0, 112.0))


def test_title_placeholder_shows_the_reels_own_title(panel):
    panel.add_element("title")
    assert panel.title_edit.placeholderText() == "Big jump" and panel.title_edit.text() == ""
    panel.add_element("caption")
    panel.element_list.setCurrentRow(-1)
    assert panel.empty_label.text() == "Select an element."


def test_start_is_independent_of_stop_and_keeps_length_when_it_passes_it(panel):
    panel.add_element("teaser")
    panel.teaser_stop.setValue(22.0)
    panel.teaser_start.setValue(5.0)
    assert panel.teaser_span() == pytest.approx((105.0, 113.0))          # longer than the maximum: kept from Start
    panel.teaser_stop.setValue(8.0)
    panel.teaser_start.setValue(25.0)                                   # past Stop: the 3 s length moves along
    assert panel.teaser_span() == pytest.approx((125.0, 128.0))
    panel.teaser_start.setValue(29.0)                                   # near the cut's end: pulled back inside
    assert panel.teaser_span() == pytest.approx((127.0, 130.0))


def test_pick_at_playhead_keeps_the_length(panel):
    panel.add_element("teaser")
    asked = []
    panel.pick_requested.connect(lambda: asked.append(1))
    panel.teaser_pick.click()
    assert asked
    panel.pick_at(110.0)
    assert panel.teaser_span() == pytest.approx((110.0, 111.5))
    panel.pick_at(500.0)
    assert panel.teaser_span() == pytest.approx((128.5, 130.0))


def test_transition_is_per_reel_and_automatic_resets_it(panel):
    panel.add_element("teaser")
    assert panel.teaser_transition.currentText() == "Fade" and panel.teaser_fade.value() == pytest.approx(0.4)
    panel.teaser_transition.setCurrentText("Cut")
    assert not panel.teaser_fade.isEnabled()
    assert reel_elements.load_edits(panel.recording)["100.00-130.00"].transition == "cut"
    panel.teaser_transition.setCurrentText("Fade")
    panel.teaser_fade.setValue(1.0)
    assert reel_elements.load_edits(panel.recording)["100.00-130.00"].fade_s == pytest.approx(1.0)
    panel._teaser_auto()
    saved = reel_elements.load_edits(panel.recording)["100.00-130.00"]
    assert panel.teaser_fade.value() == pytest.approx(0.4) and (saved.teaser, saved.transition, saved.fade_s) == (None, None, None)


def test_the_user_case_start_at_10_s_of_a_19_s_reel(panel):
    """A reel far into the recording: Start 10 s / Stop 11 s into it, typed and then dragged on the bar."""
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtTest import QTest

    panel.set_reel({"start": 2000.0, "end": 2019.0, "peak": 2005.0, "best_at": None, "menus": [], "title": "x"})
    panel.add_element("teaser")
    panel.teaser_stop.setValue(11.0)
    panel.teaser_start.setValue(10.0)
    assert panel.teaser_span() == pytest.approx((2010.0, 2011.0))
    assert panel.teaser_stop.value() == pytest.approx(11.0)             # Stop stayed where it was typed

    bar = panel.teaser_range
    bar.resize(400, 30)
    bar.show()
    x = bar._x                                                          # drag the START edge from 10 s to 4 s
    QTest.mousePress(bar, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(round(x(2010.0)), 15))
    QTest.mouseMove(bar, QPoint(round(x(2004.0)), 15))
    QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(round(x(2004.0)), 15))
    start, stop = panel.teaser_span()
    assert start == pytest.approx(2004.0, abs=0.1) and stop == pytest.approx(2011.0)     # only Start moved

    QTest.mousePress(bar, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(round(x(2007.0)), 15))
    QTest.mouseMove(bar, QPoint(round(x(2012.0)), 15))                  # the body: the whole teaser moves
    QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(round(x(2012.0)), 15))
    moved = panel.teaser_span()
    assert moved[1] - moved[0] == pytest.approx(7.0, abs=0.1) and moved[0] > start
    assert reel_elements.load_edits(panel.recording)["2000.00-2019.00"].teaser == pytest.approx(moved)


def test_range_drag_math():
    cut = (100.0, 130.0)
    assert reels_panel.range_drag("start", (110.0, 112.0), 90.0, 0, cut, 0.5) == (100.0, 112.0)
    assert reels_panel.range_drag("start", (110.0, 112.0), 125.0, 0, cut, 0.5) == (111.5, 112.0)
    assert reels_panel.range_drag("stop", (110.0, 112.0), 109.0, 0, cut, 0.5) == (110.0, 110.5)
    assert reels_panel.range_drag("move", (110.0, 112.0), 140.0, 1.0, cut, 0.5) == (128.0, 130.0)


"""Reel elements: the per-game template, the per-reel edits sidecar, the teaser span clamps."""

import pytest

from src import reel_elements as re_
from src.reel_elements import CAPTION_DEFAULT, TITLE_DEFAULT, ReelEdits, Template, TextStyle


class FakePrefs:
    """What load/save_template use of steps.Prefs."""

    def __init__(self, **values):
        self.values = {"shorts/overlay": "captions", "shorts/teaser": False, "reels/templates": "", **values}

    def get(self, key):
        return self.values[key]

    def set(self, key, value):
        self.values[key] = value


def test_template_round_trip_per_game():
    prefs = FakePrefs()
    style = TextStyle(x=100, y=200, size=50, color="#ff0000", border=3, border_color="#00ff00", font="Impact")
    re_.save_template(prefs, "gta6", Template(caption=style, title=None, teaser=True))
    re_.save_template(prefs, "other", Template(caption=None, title=TITLE_DEFAULT))
    assert re_.load_template(prefs, "gta6") == Template(caption=style, title=None, teaser=True)
    assert re_.load_template(prefs, "other") == Template(caption=None, title=TITLE_DEFAULT, teaser=False)


def test_template_with_no_game_has_its_own_slot():
    prefs = FakePrefs()
    re_.save_template(prefs, None, Template(teaser=True))
    assert re_.load_template(prefs, "").teaser is True
    assert re_.load_template(prefs, "gta6").teaser is False      # another game: nothing saved, the legacy pref


def test_template_migrates_the_older_prefs():
    assert re_.load_template(FakePrefs(), "g") == Template(CAPTION_DEFAULT, None, False)
    assert re_.load_template(FakePrefs(**{"shorts/overlay": "title", "shorts/teaser": True}), "g") == \
        Template(None, TITLE_DEFAULT, True)
    assert re_.load_template(FakePrefs(**{"shorts/overlay": "none"}), "g") == Template(None, None, False)


def test_a_broken_saved_value_falls_back():
    prefs = FakePrefs(**{"reels/templates": "{not json"})
    assert re_.load_template(prefs, "g") == Template(CAPTION_DEFAULT, None, False)


def test_defaults_reproduce_the_old_look():
    assert (CAPTION_DEFAULT.font, CAPTION_DEFAULT.size, CAPTION_DEFAULT.color, CAPTION_DEFAULT.border) == \
        ("Arial Black", 76, "#ffffff", 6)
    assert (TITLE_DEFAULT.size, TITLE_DEFAULT.y) == (64, 150)


def test_edits_sidecar_round_trip(tmp_path):
    rec = tmp_path / "game.mp4"
    assert re_.load_edits(rec) == {}
    edits = {re_.key(10, 40): ReelEdits(teaser=(12.0, 15.5), title="Mine"),
             re_.key(50, 80): ReelEdits(),                           # says nothing: not saved
             re_.key(90, 99.5): ReelEdits(title="Only title")}
    re_.save_edits(rec, edits)
    assert (tmp_path / "game_reels.json").exists()
    loaded = re_.load_edits(rec)
    assert set(loaded) == {"10.00-40.00", "90.00-99.50"}
    assert loaded["10.00-40.00"] == ReelEdits((12.0, 15.5), "Mine")
    assert loaded["90.00-99.50"] == ReelEdits(None, "Only title")
    re_.save_edits(rec, {})
    assert not (tmp_path / "game_reels.json").exists()


def test_a_damaged_sidecar_is_ignored(tmp_path):
    rec = tmp_path / "g.mp4"
    (tmp_path / "g_reels.json").write_text("[1, 2", encoding="utf-8")
    assert re_.load_edits(rec) == {}


def test_teaser_span_automatic_and_clamps():
    assert re_.teaser_span(100, 130, 120, None) == (119.25, 120.75)
    assert re_.teaser_span(100, 130, 100.2, ReelEdits()) == (100.0, 101.5)          # kept inside the cut
    assert re_.teaser_span(100, 130, 129.9, None) == (128.5, 130.0)
    assert re_.teaser_span(100, 130, 120, ReelEdits(teaser=(110.0, 112.0))) == (110.0, 112.0)
    t0, t1 = re_.teaser_span(100, 130, 120, ReelEdits(teaser=(110.0, 110.1)))         # too short -> 0.5 s
    assert (t0, t1 - t0) == (110.0, pytest.approx(0.5))
    t0, t1 = re_.teaser_span(100, 130, 120, ReelEdits(teaser=(105.0, 125.0)))         # too long -> 8 s
    assert (t0, t1 - t0) == (105.0, pytest.approx(8.0))
    assert re_.teaser_span(100, 130, 120, ReelEdits(teaser=(90.0, 102.0))) == (100.0, 102.0)   # before the cut
    t0, t1 = re_.teaser_span(100, 130, 120, ReelEdits(teaser=(129.8, 140.0)))         # past the end: slides back
    assert t1 == 130.0 and t1 - t0 == pytest.approx(0.5)


def test_transition_round_trips_and_old_sidecars_still_load(tmp_path):
    rec = tmp_path / "rec.mp4"
    re_.save_edits(rec, {"a": ReelEdits(None, None, "cut"), "b": ReelEdits((1.0, 2.0), None, None, 0.8)})
    back = re_.load_edits(rec)
    assert back["a"].transition == "cut" and back["b"].fade_s == pytest.approx(0.8) and back["b"].transition is None
    re_.sidecar(rec).write_text('{"c": {"teaser": [1, 2], "title": "t"}}', encoding="utf-8")      # before transitions
    assert re_.load_edits(rec)["c"] == ReelEdits((1.0, 2.0), "t")


def test_per_reel_elements_round_trip_and_legacy_fallback(tmp_path):
    rec = tmp_path / "rec.mp4"
    style = TextStyle(x=1, y=2, size=30, color="#00ff00")
    own = Template(caption=style, title=None, teaser=True)
    only_template = ReelEdits(template=Template())            # a reel with no elements at all is still an entry
    re_.save_edits(rec, {"a": ReelEdits(None, "t", template=own), "b": only_template, "c": ReelEdits(title="x")})
    back = re_.load_edits(rec)
    assert back["a"].template == own and back["b"].template == Template() and back["c"].template is None
    legacy = Template(CAPTION_DEFAULT, TITLE_DEFAULT, True)
    assert re_.reel_template(back["a"], legacy) == own          # reel A has a caption
    assert re_.reel_template(back["b"], legacy) == Template()   # reel B none
    assert re_.reel_template(back["c"], legacy) == legacy       # an old-format entry: the legacy template
    assert re_.reel_template(None, legacy) == legacy
    re_.sidecar(rec).write_text('{"d": {"teaser": null, "title": "t", "elements": {"caption": {"bogus": 1}}}}',
                                encoding="utf-8")
    assert re_.load_edits(rec)["d"].template == Template(None, None, False)     # an unreadable style = no caption


def test_teaser_fade_of_a_reel():
    assert re_.teaser_fade(None) == pytest.approx(re_.default_fade())
    assert re_.teaser_fade(ReelEdits(transition="cut", fade_s=1.0)) == 0.0
    assert re_.teaser_fade(ReelEdits(fade_s=1.2)) == pytest.approx(1.2)

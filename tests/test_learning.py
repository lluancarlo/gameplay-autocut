"""Learning from the channel: the fingerprint saved at render, carried to upload, and what it teaches."""

import json
import os
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import channel, config, learning, youtube

TODAY = date(2026, 12, 19)


def _analysis(**signals):
    seconds = 120
    curves = {"action": [0.1] * seconds, "crash": [0.0] * seconds, "menu": [1.0] * seconds, **signals}
    curve = [0.2] * seconds
    curve[33] = 0.9
    return SimpleNamespace(signals=curves, curve=curve, game="gta6", voice={"mode": "none"})


# --------------------------------------------------------------------------- the fingerprint


def test_fingerprint_takes_whatever_curves_there_are():
    crash = [0.0] * 120
    crash[35] = 0.8
    found = learning.fingerprint(_analysis(crash=crash, brand_new=[0.5] * 120), 30.0, 50.0, "crash",
                                 {"score": 8, "event": "Crash", "hook": 7, "title": "x"}, kept=18.5)
    assert set(found["signals"]) == {"action", "crash", "brand_new"}          # "menu" is left out
    assert found["signals"]["crash"] == [0.04, 0.8]
    assert found["signals"]["brand_new"] == [0.5, 0.5]
    assert found["first_action"] == 3.0 and found["length"] == 18.5
    assert (found["label"], found["ai_score"], found["ai_event"], found["hook"]) == ("crash", 8.0, "Crash", 7.0)
    assert found["game"] == "gta6" and found["has_mic"] is False
    assert json.loads(json.dumps(found)) == found                             # JSON-safe


def test_fingerprint_without_curves_or_review():
    bare = SimpleNamespace(signals={}, curve=[], game="", voice={"mode": "track"})
    found = learning.fingerprint(bare, 0.0, 10.0)
    assert found["signals"] == {} and found["first_action"] == 10.0 and found["has_mic"] is True
    assert "ai_score" not in found and "hook" not in found


# --------------------------------------------------------------------------- carried to upload


def test_fingerprint_is_saved_at_render_and_survives_upload_and_merge(tmp_path):
    reel = config.DATA_DIR / "videos" / "rec" / "reels" / "a.mp4"
    reel.parent.mkdir(parents=True)
    reel.write_bytes(b"x")
    moment = {"v": 1, "label": "crash", "signals": {"crash": [0.1, 0.9]}}
    youtube.record_render("gta6", [(reel, 10, 30, "Title", "")], reviews={reel: {"event": "crash", "score": 8}},
                          moments={reel: moment})
    videos = youtube.VideoList.load()
    assert videos.shorts[0].moment == moment

    # Upload holds an older copy without it, records the upload and saves: the fingerprint stays.
    stale = youtube.VideoList.load()
    stale.shorts[0].moment = {}
    stale.shorts[0].video_id = "vid1"
    stale.save()
    videos = youtube.VideoList.load()
    assert videos.shorts[0].moment == moment and videos.shorts[0].video_id == "vid1"

    # The channel is read: YouTube's title comes in, the fingerprint stays.
    videos.merge_channel("chan", [{"id": "vid1", "snippet": {"title": "Posted"}, "status": {"privacyStatus": "public"}}])
    videos.save()
    again = youtube.VideoList.load().shorts[0]
    assert again.title == "Posted" and again.moment == moment

    # Rendered again after the upload: the posted short keeps the fingerprint of what was posted.
    youtube.record_render("gta6", [(reel, 12, 28, "Title", "")], moments={reel: {"v": 1, "label": "other"}})
    assert youtube.VideoList.load().shorts[0].moment == moment


def test_old_lists_without_a_fingerprint_still_load(tmp_path):
    path = youtube.list_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"videos": [{"video_id": "old", "title": "t"},
                                           {"video_id": "bad", "moment": "oops"}]}), encoding="utf-8")
    videos = youtube.VideoList.load()
    assert [s.moment for s in videos.shorts] == [{}, {}]
    videos.save()
    assert "moment" not in path.read_text(encoding="utf-8")       # empty ones are not written


# --------------------------------------------------------------------------- learning


def _video(number, stayed_boost=0.0, views=200, day=None):
    day = day or TODAY - timedelta(days=10 + number)
    engaged = int(views * (0.5 + stayed_boost))
    return channel.Video(video_id=f"v{number}", title=f"clip {number}", published=day.isoformat(),
                         published_at=f"{day}T18:00:00Z", short=True, length=25, privacy="public",
                         views=views, engaged=engaged, percent=80 + 40 * stayed_boost,
                         likes=int(engaged * (0.03 + stayed_boost / 10)), subscribers=int(engaged * stayed_boost / 20),
                         shares=int(engaged * stayed_boost / 20))


def _channel(count=24, game="gta6", event_of=None):
    """`count` shorts; the odd ones had big crashes and did much better."""
    videos, shorts = [], []
    for n in range(count):
        good = n % 2 == 1
        videos.append(_video(n, 0.3 if good else 0.0))
        moment = {"v": 1, "label": "crash" if good else "vehicle", "length": 25.0 if good else 50.0,
                  "first_action": 1.0 if good else 6.0,
                  "signals": {"crash": [0.3, 0.9 if good else 0.1], "action": [0.4, 0.5 + 0.001 * n]}}
        if event_of:
            moment["ai_event"] = event_of(n)
        shorts.append(youtube.Short(video_id=f"v{n}", game=game, moment=moment))
    report = channel.Report(TODAY - timedelta(days=90), TODAY, channel.Stats(), channel.Stats(), videos)
    return report, shorts


def test_success_is_against_the_channel_median():
    base = [_video(n, 0.02 * (n - 5)) for n in range(11)]          # the median one is _video(5, 0)
    scores = learning.success([_video(90, 0.3), _video(91), _video(92, -0.1)], base, ["stayed", "percent"])
    assert scores[0] > 0 > scores[2] and scores[1] == pytest.approx(0)
    flat = [_video(n) for n in range(5)]                             # nothing varies: no z-score at all
    assert learning.success([_video(93, 0.3)], flat, ["stayed"])[0] == 0
    assert learning.success([_video(94, 3.0)], base, ["stayed"])[0] == 3       # clipped


def test_strong_signal_is_weighted_up_shrunk_and_clamped(monkeypatch):
    report, shorts = _channel()
    state = learning.update(report, shorts, today=TODAY)
    model = state["models"][learning.ALL]
    assert model["shorts"] == 24
    crash = model["weights"]["crash"]
    assert 1.0 < crash <= 1.4
    assert "action" not in model["weights"] or abs(model["weights"]["action"] - 1) < 0.2
    assert any("crashes" in lesson and "weighted up" in lesson for lesson in model["lessons"])
    assert learning.weights("gta6")["crash"] == crash
    assert learning.weights("gta6").get("loudness", 1.0) == 1.0
    assert learning.bonus("gta6", "Crash") > 0 > learning.bonus("gta6", "vehicle")
    assert learning.bonus("gta6", "chase") == 0
    assert learning.note("gta6").startswith("On this channel crash clips")
    assert (config.DATA_DIR / "learning.json").is_file()

    # With far more data and a huge gain the multiplier still stops at the bound.
    cfg = dict(learning.settings(), gain=50.0, shrink=0)
    monkeypatch.setattr(learning, "settings", lambda: cfg)
    assert learning.model([s.moment for s in shorts], learning.success(report.videos, report.videos,
                                                                      cfg["metrics"]))["weights"]["crash"] == 1.4


def test_shrinkage_makes_fewer_shorts_count_less():
    few, many = (learning.learn(*_channel(count), today=TODAY)["models"][learning.ALL]["weights"]["crash"]
                 for count in (20, 60))
    assert 1.0 < few < many


def test_nothing_changes_below_the_threshold():
    report, shorts = _channel(19)
    state = learning.update(report, shorts, today=TODAY)
    assert state["models"] == {} and state["mature"] == 19
    assert learning.weights("gta6") == {} and learning.bonus("gta6", "crash") == 0 and learning.note("gta6") == ""
    assert "Learning starts after 20 mature shorts (you have 19)" in learning.status()


def test_first_run_with_no_data_is_neutral():
    assert learning.load() == {}
    assert (learning.weights(None), learning.bonus("gta6", "crash"), learning.note("")) == ({}, 0.0, "")
    assert "you have 0" in learning.status()


def test_young_unseen_or_unfingerprinted_shorts_do_not_count():
    report, shorts = _channel(24)
    report.videos[0].published = report.videos[0].published_at = (TODAY - timedelta(days=3)).isoformat()
    report.videos[1].views = 10
    shorts[2].moment = {}
    report.videos[3].live = True
    assert len(learning.mature(report, shorts, TODAY)) == 20


def test_disabled_is_neutral_and_reset_forgets():
    report, shorts = _channel()
    learning.update(report, shorts, today=TODAY)
    learning.set_enabled(False)
    assert learning.weights("gta6") == {} and learning.note("gta6") == "" and not learning.enabled()
    assert "off" in learning.status()
    learning.set_enabled(True)
    assert learning.weights("gta6")
    learning.reset(today=TODAY)
    assert learning.weights("gta6") == {}
    assert learning.update(report, shorts, today=TODAY)["mature"] == 0     # only shorts from after the reset
    assert learning.enabled()


def test_per_game_when_it_has_enough_else_channel_wide():
    report, shorts = _channel(24)
    more, theirs = _channel(44)
    for short in theirs[24:]:
        short.game = "wardogs"
    report.videos += more.videos[24:]
    shorts += theirs[24:]
    state = learning.learn(report, shorts, today=TODAY)
    assert set(state["models"]) == {learning.ALL, "gta6", "wardogs"}

    report, shorts = _channel(24)
    for short in shorts[:5]:
        short.game = "wardogs"
    learning.update(report, shorts, today=TODAY)
    assert set(learning.load()["models"]) == {learning.ALL}          # 19 gta6 and 5 wardogs: channel-wide
    assert learning.weights("wardogs") == learning.weights("gta6") == learning.weights(None)


# --------------------------------------------------------------------------- the Report card and Settings

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def qt():
    widgets = pytest.importorskip("PySide6.QtWidgets")
    return widgets.QApplication.instance() or widgets.QApplication([])


def test_card_without_and_with_lessons(qt):
    from src.channel_tab import LearningCard

    card = LearningCard()
    assert "Learning starts after 20 mature shorts (you have 0)" in card.text.text()
    learning.update(*_channel(), today=TODAY)
    card.refresh()
    text = card.text.text()
    assert "From 24 mature shorts" in text and "All games (24 shorts):" in text
    assert "Clips with more crashes did better than the rest -> weighted up" in text
    learning.set_enabled(False)
    card.refresh()
    assert card.text.text() == "Learning is off (Settings > Learning)."


def test_channel_tab_shows_the_card_and_settings_switch_it(qt, tmp_path, monkeypatch):
    from src import steps
    from src.channel_tab import ChannelTab
    from src.settings_dialog import SettingsDialog

    monkeypatch.setattr(steps, "settings_file", lambda: tmp_path / "t.ini")
    tab = ChannelTab(steps.Prefs())
    try:
        assert tab.lessons.title_label.text() == "What works on your channel"
        learning.update(*_channel(), today=TODAY)
        tab.refresh_learning()
        assert "weighted up" in tab.lessons.text.text()

        dialog = SettingsDialog.__new__(SettingsDialog)        # its learning part alone, on a stand-in window
        widgets = pytest.importorskip("PySide6.QtWidgets")
        widgets.QDialog.__init__(dialog, None)
        dialog.parent = lambda: SimpleNamespace(channel_tab=tab)
        dialog.set_learning(False)
        assert not learning.enabled() and "off" in tab.lessons.text.text()
        dialog.set_learning(True)
        dialog.reset_learning()
        assert "you have 0" in tab.lessons.text.text()
    finally:
        tab.stop_for_close()


def test_edit_saves_each_reels_fingerprint_with_menus_taken_out(qt, tmp_path):
    from src import cuts
    from src.steps import ShortsStep

    analysis = _analysis()
    analysis.path, analysis.menus = tmp_path / "rec.mkv", [[40.0, 44.0]]
    ai = {"title": "Boom", "event": "crash", "score": 9}
    # what Select keeps with the reel when it cuts it: the menus inside the cut are left out of its length
    found = learning.fingerprint(analysis, 30.0, 50.0, "crash", ai, kept=16.0)
    reel = cuts.ReelCut(folder=config.DATA_DIR / "videos" / "rec" / "reels" / "a", id="a", source=str(analysis.path),
                        recording="rec", label="crash", ai=ai, start=30.0, end=50.0, fingerprint=found)
    reel.save()
    reel.final_file.write_bytes(b"\0")
    step = SimpleNamespace(prefs=None, _write_titles=lambda *a: None, _record_picks=lambda *a: None)
    ShortsStep._record(step, [reel])
    [short] = youtube.VideoList.load().shorts
    assert short.moment["length"] == 16.0 and short.moment["ai_event"] == "crash"
    assert set(short.moment["signals"]) == {"action", "crash"}


# --------------------------------------------------------------------------- review fixes


def test_fingerprint_leaves_menu_seconds_out():
    action = [0.1] * 120
    action[40:50] = [0.9] * 10                    # loud inside the menu only
    analysis = _analysis(action=action)
    analysis.menus = [(40.0, 50.0)]
    analysis.curve = [0.2] * 40 + [1.0] * 10 + [0.2] * 5 + [0.9] * 65
    found = learning.fingerprint(analysis, 30.0, 70.0, kept=30.0)
    assert found["signals"]["action"] == [0.1, 0.1]
    assert found["first_action"] == 15.0          # 10 s before the menu + 5 s after it, the menu not counted


def test_fingerprint_with_curves_shorter_than_the_clip():
    analysis = SimpleNamespace(signals={"action": [0.5] * 35, "empty": []}, curve=[0.1] * 10, game="", voice=None)
    found = learning.fingerprint(analysis, 30.0, 50.0)
    assert found["signals"] == {"action": [0.5, 0.5]} and found["first_action"] == 20.0


def _refresh(monkeypatch, on_screen, whole, shorts, fail=False):
    """Channel > Refresh's learning part, with `whole` as YouTube's all-time answer."""
    from src import channel_tab

    asked = []

    def fetch(_creds, days, *_a):
        asked.append(days)
        if fail:
            raise youtube.UploadError("refused")
        return whole

    monkeypatch.setattr(channel, "fetch", fetch)
    monkeypatch.setattr(learning, "update", lambda report, real=learning.update: real(report, shorts, TODAY))
    channel_tab.learn_from(None, on_screen, lambda _m: None, lambda: False)
    return asked


def test_a_7_day_period_on_screen_still_learns_from_all_time_numbers(qt, monkeypatch):
    whole, shorts = _channel(24)
    whole.all_time = True
    week = channel.Report(TODAY - timedelta(days=7), TODAY, channel.Stats(), channel.Stats(), [])  # nothing mature
    assert _refresh(monkeypatch, week, whole, shorts) == [0]
    assert learning.load()["mature"] == 24 and learning.weights("gta6")
    assert channel.load_report(0) is not None                        # kept as the All time report too
    assert _refresh(monkeypatch, whole, whole, shorts) == []         # already all time: no second read


def test_a_failed_all_time_read_leaves_learning_as_it_was(qt, monkeypatch):
    whole, shorts = _channel(24)
    learning.update(whole, shorts, TODAY)
    taught = learning.load()["models"]
    week = channel.Report(TODAY - timedelta(days=7), TODAY, channel.Stats(), channel.Stats(), [])
    _refresh(monkeypatch, week, whole, shorts, fail=True)
    assert learning.load()["models"] == taught


@pytest.mark.parametrize("text", ["{not json", "[]", '{"models": []}', '{"models": {"*": "x"}}',
                                  '{"models": {"*": {"weights": {"crash": "x", "action": 9, "nan": NaN}, '
                                  '"bonus": [1], "note": 5}}}'])
def test_a_damaged_learning_file_is_neutral_or_held_in_bounds(text):
    learning.path().parent.mkdir(parents=True, exist_ok=True)
    learning.path().write_text(text, encoding="utf-8")
    weights = learning.weights("gta6")
    assert all(0.7 <= w <= 1.4 for w in weights.values()) and set(weights) <= {"action"}
    assert learning.bonus("gta6", "crash") == 0.0 and isinstance(learning.note("gta6"), str)
    assert isinstance(learning.status(), str)

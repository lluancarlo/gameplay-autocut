"""Settings > Youtube posts is kept per game, and Upload posts a list with its own game's."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture()
def ini(tmp_path, monkeypatch):
    from src import steps

    path = tmp_path / "t.ini"
    monkeypatch.setattr(steps, "settings_file", lambda: path)
    return path


def _tab(game="gta6"):
    from src import steps
    from src.upload_tab import UploadTab

    prefs = steps.Prefs()
    prefs.set("app/game", game)
    return prefs, UploadTab(prefs)


def _posts(game="gta6"):
    from src import steps
    from src.post_settings import PostSettings

    prefs = steps.Prefs()
    prefs.set("app/game", game)
    return prefs, PostSettings(prefs)


def _shown(posts):
    return (posts.pattern_edit.text(), posts.prefix_edit.text(), posts.description_edit.toPlainText(),
            posts.upper_check.isChecked())


def test_each_game_starts_with_its_own_settings(app, ini):
    _prefs, posts = _posts("gta6")
    default = "$PREFIX $TITLE $TAGS"
    assert _shown(posts) == (default, "GTA6", "", True) and posts.tags_edit.text() == "gta6,gameplay,moments"
    posts.show_game("wardogs")
    assert _shown(posts) == (default, "WARDOGS", "", True)
    assert posts.tags_edit.text() == "wardogs,gameplay,moments"
    posts.show_game("other")
    assert _shown(posts) == (default, "", "", True) and posts.tags_edit.text() == ""


def test_every_game_is_saved_also_one_not_opened_again(app, ini):
    prefs, posts = _posts("gta6")
    posts.show_game("wardogs")
    posts.pattern_edit.setText("$TITLE $PREFIX")
    posts.prefix_edit.setText("[W]")
    posts.tags_edit.setText("x,y")
    posts.description_edit.setPlainText("WarDogs gameplay.")
    posts.upper_check.setChecked(False)
    assert prefs.get("app/game") == "gta6"                 # editing a game does not change the one analyzed
    prefs.save()
    later, again = _posts("gta6")
    later.save()                                           # a session that never looks at WarDogs
    _prefs, again = _posts("wardogs")
    assert _shown(again) == ("$TITLE $PREFIX", "[W]", "WarDogs gameplay.", False)
    assert again.tags_edit.text() == "x,y"
    again.show_game("gta6")
    assert _shown(again)[1:] == ("GTA6", "", True)


def test_the_example_warns_about_a_bad_pattern(app, ini):
    _prefs, posts = _posts()
    assert posts.example_label.text().startswith("Example: GTA6 MY TITLE #gta6")
    posts.pattern_edit.setText("$PREFIX")
    assert "$TITLE" in posts.example_label.text() and posts.example_label.text().startswith("⚠")


def test_old_global_prefs_move_into_the_games(app, ini):
    from PySide6.QtCore import QSettings

    old = QSettings(str(ini), QSettings.Format.IniFormat)
    old.setValue("youtube/prefix", "[MINE]")
    old.setValue("youtube/tags", "a,b")
    old.setValue("youtube/upper", "false")
    old.sync()
    prefs, posts = _posts("gta6")
    assert (posts.prefix_edit.text(), posts.tags_edit.text(), posts.upper_check.isChecked()) == ("[MINE]", "a,b", False)
    prefs.save()
    saved = QSettings(str(ini), QSettings.Format.IniFormat)
    assert saved.value("youtube/gta6/prefix") == "[MINE]" and saved.value("youtube/prefix") is None
    posts.show_game("wardogs")
    assert posts.prefix_edit.text() == "WARDOGS"           # not inherited
    assert not posts.upper_check.isChecked()               # the one capitals switch was for every game


def test_upload_uses_the_game_of_the_short_not_the_one_analyzed(app, ini, tmp_path):
    from src import youtube

    prefs, tab = _tab("gta6")
    (tmp_path / "w.mp4").write_bytes(b"x")
    youtube.record_render("wardogs", [(tmp_path / "w.mp4", 1, 2, "Ace", "")])
    tab.reload()
    assert tab.posted_label.text().startswith("WARDOGS ACE #wardogs")
    prefs.set("youtube/wardogs/pattern", "$TITLE $PREFIX")
    tab.apply_defaults()                                   # what Settings does after an edit
    assert tab.posted_label.text() == "ACE WARDOGS"
    defaults = tab.defaults_for(tab.rows[0])
    assert youtube.body(tab.rows[0], defaults, defaults.tags)["snippet"]["title"] == "ACE WARDOGS"


def _reels(tmp_path, count, first=0):
    """Create renders `count` reels: Title n, from second n of the recording."""
    from src import youtube

    made = []
    for n in range(first, first + count):
        (tmp_path / f"r{n}.mp4").write_bytes(b"\x00")
        made.append((tmp_path / f"r{n}.mp4", n, n + 1, f"Title {n}", f"Desc {n}"))
    youtube.record_render("gta6", made)


def _open(tab, tmp_path, count=2):
    _reels(tmp_path, count)
    tab.reload()
    tab._select(0)


def _titles(tab):
    return [tab.table.item(r, 2).text() for r in range(tab.table.rowCount())]


def _short(tab, title):
    return next(s for s in tab.videos.shorts if s.title == title)


def test_shorts_without_a_day_get_one_a_day_from_today(app, ini, tmp_path):
    from datetime import date, timedelta

    _prefs, tab = _tab()
    _open(tab, tmp_path, 3)
    days = [_short(tab, f"Title {n}").when().date() for n in range(3)]
    first = tab._first_free_day()                                            # today, or tomorrow after 18:00
    assert first in (date.today(), date.today() + timedelta(days=1))
    assert days == [first + timedelta(days=i) for i in range(3)]             # in the recording's order
    assert _titles(tab) == ["Title 2", "Title 1", "Title 0"]                 # the last on top
    assert _short(tab, "Title 0").when().hour == 18
    assert not hasattr(tab, "schedule_button") and not hasattr(tab, "open_button")


def test_save_and_discard_follow_the_edits(app, ini, tmp_path):
    from PySide6.QtCore import QDate, QTime

    _prefs, tab = _tab()
    _open(tab, tmp_path)
    assert not tab.save_button.isEnabled() and not tab.discard_button.isEnabled()
    tab.title_edit.setText("Changed")                  # (setText does not send textEdited: use the signal)
    tab.title_edit.textEdited.emit("Changed")
    assert tab.save_button.isEnabled() and tab.discard_button.isEnabled()
    tab._discard_props()
    assert tab.title_edit.text() == "Title 1" and not tab.save_button.isEnabled()
    tab.description_edit.setPlainText("New text")
    tab.day_edit.setDate(QDate(2031, 5, 6))
    tab.hour_edit.setTime(QTime(9, 30))
    assert tab.save_button.isEnabled()
    assert tab.rows[0].description == "Desc 1"                   # nothing is kept before Save
    tab.save_button.click()
    short = tab.rows[0]
    assert (short.description, short.publish_at) == ("New text", "2031-05-06T09:30")
    assert not tab.save_button.isEnabled() and not tab.discard_button.isEnabled()
    from src import youtube
    saved = {s.title: s for s in youtube.VideoList.load().shorts}
    assert saved["Title 1"].publish_at == "2031-05-06T09:30"                       # on disk too


def test_unsaved_changes_are_offered_before_leaving_the_short(app, ini, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    _prefs, tab = _tab()
    _open(tab, tmp_path)
    tab.description_edit.setPlainText("Draft")
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Cancel)
    tab.table.setCurrentCell(1, 2)
    assert tab.table.currentRow() == 0 and tab.description_edit.toPlainText() == "Draft"   # stayed
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Discard)
    tab.table.setCurrentCell(1, 2)
    assert tab.table.currentRow() == 1 and tab.rows[0].description == "Desc 1"
    tab.description_edit.setPlainText("Second")
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Save)
    tab.table.setCurrentCell(0, 2)
    assert tab.rows[1].description == "Second"


def test_a_new_render_opens_on_its_reel(app, ini, tmp_path):
    _prefs, tab = _tab()
    _open(tab, tmp_path, 3)
    tab.enter(tmp_path / "r0.mp4", 1)
    assert tab.table.currentRow() == 2 and tab._shown_row == 2


def test_a_day_is_not_given_when_its_hour_has_passed(app, ini, tmp_path):
    from datetime import date, timedelta

    prefs, tab = _tab()
    prefs.set("youtube/time", "00:00")                    # today's is always past
    _open(tab, tmp_path, 1)
    assert tab.rows[0].when().date() == date.today() + timedelta(days=1)
    assert tab.table.item(0, 4).text() == ""


def test_a_reel_starts_with_its_games_description_or_none(app, ini):
    from src import steps

    prefs, posts = _posts("gta6")
    posts.description_edit.setPlainText("Follow for more GTA 6!")
    assert steps.start_description(prefs, "gta6") == "Follow for more GTA 6!"
    assert steps.start_description(prefs, "wardogs") == ""
    assert steps.start_description(prefs, "") == "Follow for more GTA 6!"      # no game recorded: the default one
    assert steps.start_description(None, "gta6") == ""


def test_a_draft_survives_the_list_being_reloaded_and_a_rerender(app, ini, tmp_path):
    _prefs, tab = _tab()
    _open(tab, tmp_path)
    tab.description_edit.setPlainText("Draft")               # on Title 1, the top row
    _reels(tmp_path, 1, first=2)                             # Create rendered one more reel meanwhile
    tab.enter(tmp_path / "r1.mp4", 1)
    assert tab.table.rowCount() == 3 and tab.description_edit.toPlainText() == "Draft" and tab.save_button.isEnabled()
    tab.enter(tmp_path / "r1.mp4", 2)                        # re-rendered: same short, same draft
    assert tab.description_edit.toPlainText() == "Draft"


def test_the_player_is_refilled_after_a_render_that_did_not_finish(app, ini, tmp_path):
    _prefs, tab = _tab()
    _open(tab, tmp_path)
    tab.release()
    assert tab._released
    tab.enter(None, 0)
    assert not tab._released


# --------------------------------------------------------------------------- one list with the channel's videos


def _item(video_id, title, published="2026-01-02T12:00:00Z", privacy="public", publish_at=None):
    status = {"privacyStatus": privacy, **({"publishAt": publish_at} if publish_at else {})}
    return {"id": video_id, "snippet": {"title": title, "publishedAt": published, "channelId": "me"}, "status": status}


def _signed_in(monkeypatch, items):
    """A sign-in that reads `items` as the channel's videos; the read runs when `run()` is called."""
    from src import youtube

    youtube.FOLDER.mkdir(parents=True, exist_ok=True)
    youtube.TOKEN_FILE.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(youtube, "credentials", lambda: None)
    monkeypatch.setattr(youtube, "read_channel", lambda _creds, _known, _cancelled: ("me", items))


def _held(tab, monkeypatch):
    """Hold the sync job back, so the test can look at the page while it is running."""
    jobs, busy = [], [False]

    def start(job, _cancel, done, _failed, _cancelled):
        busy[0] = True
        jobs.append((job, done))

    def run():
        job, done = jobs.pop()
        busy[0] = False
        done(job(None, None))

    monkeypatch.setattr(tab.sync_runner, "start", start)
    monkeypatch.setattr(tab.sync_runner, "busy", lambda: busy[0])
    return run


def test_the_list_is_most_recent_first(app, ini, tmp_path, monkeypatch):
    _prefs, tab = _tab()
    _open(tab, tmp_path, 1)
    _signed_in(monkeypatch, [_item("old", "Old one", "2025-01-01T12:00:00Z"),
                             _item("soon", "Scheduled one", privacy="private", publish_at="2099-01-01T12:00:00Z"),
                             _item("new", "New one", "2026-03-01T12:00:00Z")])
    run = _held(tab, monkeypatch)
    tab.sync()
    run()
    assert _titles(tab) == ["Scheduled one", "Title 0", "New one", "Old one"]
    assert [tab.table.item(r, 4).text() for r in range(4)] == ["Scheduled", "", "Public", "Public"]
    assert [tab.table.item(r, 0).data(10) is not None for r in range(4)] == [False, True, False, False]   # ticks
    assert tab.go_button.text() == "Upload 1 short" and tab.refresh_button.isEnabled()
    tab._select(0)
    assert tab.title_edit.isReadOnly() and not tab.remove_button.isEnabled() and tab.studio_button.isEnabled()
    assert tab.posted_label.text() == ""
    # and the next time the app starts, they are there without reading again
    _prefs, again = _tab()
    assert _titles(again) == _titles(tab)


def test_no_upload_while_the_channel_is_being_read(app, ini, tmp_path, monkeypatch):
    _prefs, tab = _tab()
    _open(tab, tmp_path, 1)
    _signed_in(monkeypatch, [])
    run = _held(tab, monkeypatch)
    tab.sync()
    assert not tab.go_button.isEnabled() and not tab.refresh_button.isEnabled() and tab.busy()
    started = []
    monkeypatch.setattr(tab.runner, "start", lambda *a: started.append(a))
    tab._upload()
    assert not started
    run()
    assert tab.go_button.isEnabled() and tab.refresh_button.isEnabled()


def test_a_short_just_posted_stays_scheduled_after_a_read(app, ini, tmp_path, monkeypatch):
    from src import youtube

    _prefs, tab = _tab()
    _open(tab, tmp_path, 2)
    tab.videos.channel = "me"
    monkeypatch.setattr(tab.runner, "busy", lambda: False)
    tab._one_uploaded(0, {"id": "vid1", "snippet": {"title": "GTA6 TITLE 1"},
                          "status": {"publishAt": "2099-01-01T12:00:00Z"}})
    assert tab.table.item(0, 4).text() == "Scheduled" and tab._to_upload() == [1]
    # the uploads list does not show it yet, but videos.list by id still has it (read_channel adds it)
    _signed_in(monkeypatch, [_item("vid1", "GTA6 TITLE 1", privacy="private", publish_at="2099-01-01T12:00:00Z")])
    run = _held(tab, monkeypatch)
    tab.sync()
    run()
    posted = next(s for s in tab.videos.shorts if s.video_id == "vid1")
    assert (posted.status(), posted.removed, len(tab.videos.shorts)) == ("Scheduled", False, 2)
    assert youtube.VideoList.load().file(posted).name == "r1.mp4"      # still knows its file


def test_an_unticked_short_stays_unticked(app, ini, tmp_path):
    from PySide6.QtCore import Qt

    _prefs, tab = _tab()
    _open(tab, tmp_path, 2)
    tab.table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
    assert tab.go_button.text() == "Upload 1 short"
    _prefs, again = _tab()
    assert again.table.item(0, 0).checkState() == Qt.CheckState.Unchecked
    assert again.table.item(1, 0).checkState() == Qt.CheckState.Checked


def test_remove_from_list_asks_first_and_keeps_the_file(app, ini, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from src import youtube

    _prefs, tab = _tab()
    _open(tab, tmp_path, 2)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    tab.remove_button.click()
    assert tab.table.rowCount() == 2
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    tab.remove_button.click()
    assert _titles(tab) == ["Title 0"] and (tmp_path / "r1.mp4").is_file()
    assert [s.title for s in youtube.VideoList.load().shorts] == ["Title 0"]


def test_the_same_day_warning_names_the_videos_that_clash(app, ini, tmp_path, monkeypatch):
    _prefs, tab = _tab()
    _open(tab, tmp_path, 3)
    _signed_in(monkeypatch, [_item("soon", "Scheduled one", privacy="private", publish_at="2099-01-01T12:00:00Z")])
    run = _held(tab, monkeypatch)
    tab.sync()
    run()
    rows = {tab.rows[r].title: r for r in range(len(tab.rows))}
    tab.rows[rows["Title 0"]].publish_at = "2099-01-01T18:00"     # with the channel's video
    tab.rows[rows["Title 1"]].publish_at = "2099-01-02T18:00"     # alone
    tab.rows[rows["Title 2"]].publish_at = "2099-01-03T18:00"
    picked = [rows["Title 0"], rows["Title 1"], rows["Title 2"]]
    assert tab._clashes(picked) == ['Thu 01 Jan: "Title 0", "Scheduled one" (already on the channel)']
    tab.rows[rows["Title 2"]].publish_at = "2099-01-02T20:00"     # two of the picked ones on one day
    assert tab._clashes(picked)[1] == 'Fri 02 Jan: "Title 1", "Title 2"'


def test_no_game_packs_and_old_ids_in_settings_do_not_crash(app, ini, tmp_path, monkeypatch):
    from src import games, steps

    ini.write_text("[app]\ngame=minecraft\n[youtube]\nminecraft\\pattern=x\n", encoding="utf-8")
    monkeypatch.setattr(games, "BUILTIN_DIR", tmp_path / "none")
    monkeypatch.setattr(games, "USER_DIR", tmp_path / "none-either")
    games.reload()
    try:
        prefs, tab = _tab("minecraft")
        assert set(prefs.post_settings("gta6")) >= {"pattern", "tags"}
        assert set(prefs.post_settings("minecraft")) >= {"pattern", "tags"}
        tab._count_title()
        steps.Prefs().post_settings(None)
    finally:
        games.reload()

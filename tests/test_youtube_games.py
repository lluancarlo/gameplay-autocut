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


def test_upload_uses_the_game_of_the_list_not_the_one_analyzed(app, ini, tmp_path):
    from src import youtube

    prefs, tab = _tab("gta6")
    (tmp_path / "w.mp4").write_bytes(b"x")
    path = tmp_path / "war_shorts.json"
    youtube.Manifest(path, game="wardogs", shorts=[youtube.Short(file="w.mp4", title="Ace")]).save()
    tab.open_manifest(path)
    assert tab.posted_label.text().startswith("WARDOGS ACE #wardogs")
    prefs.set("youtube/wardogs/pattern", "$TITLE $PREFIX")
    tab.apply_defaults()                                   # what Settings does after an edit
    assert tab.posted_label.text() == "ACE WARDOGS"
    resource = youtube.body(tab.manifest.shorts[0], tab.defaults, tab.defaults.tags)
    assert resource["snippet"]["title"] == "ACE WARDOGS"


def _open(tab, tmp_path, count=2):
    from src import youtube

    shorts = []
    for n in range(count):
        (tmp_path / f"r{n}.mp4").write_bytes(b"\x00")
        shorts.append(youtube.Short(file=f"r{n}.mp4", title=f"Title {n}", description=f"Desc {n}"))
    path = tmp_path / "rec_shorts.json"
    manifest = youtube.Manifest(path, source="rec.mkv", game="gta6", shorts=shorts)
    manifest.save()
    tab.open_manifest(path)
    return manifest


def test_shorts_without_a_day_get_one_a_day_from_today(app, ini, tmp_path):
    from datetime import date, timedelta

    _prefs, tab = _tab()
    _open(tab, tmp_path, 3)
    days = [s.when().date() for s in tab.manifest.shorts]
    assert days == [date.today() + timedelta(days=i) for i in range(3)]
    assert tab.manifest.shorts[0].when().hour == 18
    assert not hasattr(tab, "schedule_button") and not hasattr(tab, "when_edit")


def test_save_and_discard_follow_the_edits(app, ini, tmp_path):
    from PySide6.QtCore import QDate, QTime

    _prefs, tab = _tab()
    _open(tab, tmp_path)
    assert not tab.save_button.isEnabled() and not tab.discard_button.isEnabled()
    tab.title_edit.setText("Changed")                  # (setText does not send textEdited: use the signal)
    tab.title_edit.textEdited.emit("Changed")
    assert tab.save_button.isEnabled() and tab.discard_button.isEnabled()
    tab._discard_props()
    assert tab.title_edit.text() == "Title 0" and not tab.save_button.isEnabled()
    tab.description_edit.setPlainText("New text")
    tab.day_edit.setDate(QDate(2031, 5, 6))
    tab.hour_edit.setTime(QTime(9, 30))
    assert tab.save_button.isEnabled()
    assert tab.manifest.shorts[0].description == "Desc 0"        # nothing is kept before Save
    tab.save_button.click()
    short = tab.manifest.shorts[0]
    assert (short.description, short.publish_at) == ("New text", "2031-05-06T09:30")
    assert not tab.save_button.isEnabled() and not tab.discard_button.isEnabled()
    from src import youtube
    assert youtube.Manifest.load(tab.manifest.path).shorts[0].publish_at == "2031-05-06T09:30"   # on disk too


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
    assert tab.table.currentRow() == 1 and tab.manifest.shorts[0].description == "Desc 0"
    tab.description_edit.setPlainText("Second")
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Save)
    tab.table.setCurrentCell(0, 2)
    assert tab.manifest.shorts[1].description == "Second"


def test_a_new_render_opens_on_its_reel(app, ini, tmp_path):
    _prefs, tab = _tab()
    manifest = _open(tab, tmp_path, 3)
    tab.enter(manifest.path, tmp_path / "r2.mp4", 1)
    assert tab.table.currentRow() == 2 and tab._shown_row == 2


def test_a_reel_starts_with_its_games_description_or_none(app, ini):
    from src import steps

    prefs, posts = _posts("gta6")
    posts.description_edit.setPlainText("Follow for more GTA 6!")
    assert steps.start_description(prefs, "gta6") == "Follow for more GTA 6!"
    assert steps.start_description(prefs, "wardogs") == ""
    assert steps.start_description(prefs, "") == "Follow for more GTA 6!"      # no game recorded: the default one
    assert steps.start_description(None, "gta6") == ""


def test_a_draft_survives_the_list_being_reloaded_and_a_rerender(app, ini, tmp_path):
    from src import youtube

    _prefs, tab = _tab()
    manifest = _open(tab, tmp_path)
    tab.description_edit.setPlainText("Draft")
    # Create rendered one more reel into the same manifest meanwhile
    (tmp_path / "r2.mp4").write_bytes(b"x")
    other = youtube.Manifest.load(manifest.path)
    other.shorts.append(youtube.Short(file="r2.mp4", title="New"))
    other.save()
    tab.enter(manifest.path, tmp_path / "r0.mp4", 1)
    assert tab.table.rowCount() == 3 and tab.description_edit.toPlainText() == "Draft" and tab.save_button.isEnabled()
    tab.enter(manifest.path, tmp_path / "r0.mp4", 2)             # re-rendered: same short, same draft
    assert tab.description_edit.toPlainText() == "Draft"


def test_the_player_is_refilled_after_a_render_that_did_not_finish(app, ini, tmp_path):
    _prefs, tab = _tab()
    manifest = _open(tab, tmp_path)
    tab.release()
    assert tab._released
    tab.enter(manifest.path, None, 0)
    assert not tab._released

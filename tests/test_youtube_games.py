"""Upload's post template (tags, title prefix, description footer) is kept per game."""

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


def test_gta6_keeps_the_config_values_and_wardogs_has_its_own(app, ini):
    _prefs, tab = _tab("gta6")
    assert tab.prefix_edit.text() == "[GTAVI]" and "gta6" in tab.tags_edit.text()
    tab.set_game("wardogs")
    assert tab.prefix_edit.text() == "" and tab.footer_edit.text() == ""
    assert tab.tags_edit.text().split(",")[0] == "wardogs" and "gta6" not in tab.tags_edit.text()
    tab.set_game("other")
    assert (tab.tags_edit.text(), tab.prefix_edit.text(), tab.footer_edit.text()) == ("", "", "")


def test_edits_round_trip_per_game(app, ini):
    _prefs, tab = _tab("gta6")
    tab.prefix_edit.setText("[A]")
    tab.set_game("wardogs")
    tab.prefix_edit.setText("[W]")
    tab.footer_edit.setText("#wd")
    tab.tags_edit.setText("x,y")
    assert tab.defaults.title_prefix == "[W]" and tab.defaults.description_footer == "#wd"
    tab.set_game("gta6")
    assert tab.prefix_edit.text() == "[A]" and tab.footer_edit.text() != "#wd"
    tab.set_game("wardogs")
    assert (tab.prefix_edit.text(), tab.footer_edit.text(), tab.tags_edit.text()) == ("[W]", "#wd", "x,y")


def test_no_game_means_empty_fields_and_no_crash(app, ini):
    prefs, tab = _tab("")
    assert (tab.tags_edit.text(), tab.prefix_edit.text(), tab.footer_edit.text()) == ("", "", "")
    assert not tab.tags_edit.isEnabled()
    tab.tags_edit.setText("a")          # nothing to save into
    tab.apply_defaults()
    assert tab.defaults.title_prefix == "" and tab.defaults.description_footer == ""
    assert not [k for k in prefs.values if k.startswith("youtube/") and k.count("/") == 2]


def test_old_global_prefs_move_into_the_gta6_slot(app, ini):
    from PySide6.QtCore import QSettings

    old = QSettings(str(ini), QSettings.Format.IniFormat)
    old.setValue("youtube/prefix", "[MINE]")
    old.setValue("youtube/tags", "a,b")
    old.setValue("youtube/footer", "#mine")
    old.sync()
    prefs, tab = _tab("gta6")
    assert (tab.prefix_edit.text(), tab.tags_edit.text(), tab.footer_edit.text()) == ("[MINE]", "a,b", "#mine")
    prefs.save()
    saved = QSettings(str(ini), QSettings.Format.IniFormat)
    assert saved.value("youtube/gta6/prefix") == "[MINE]" and saved.value("youtube/prefix") is None
    tab.set_game("wardogs")
    assert tab.prefix_edit.text() == ""      # not inherited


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


def test_the_game_description_is_kept_per_game_and_replaces_the_ai_one(app, ini):
    from src import steps

    prefs, tab = _tab("gta6")
    tab.game_description_edit.setPlainText("Follow for more GTA 6!")
    tab.set_game("wardogs")
    assert tab.game_description_edit.toPlainText() == ""
    tab.game_description_edit.setPlainText("WarDogs gameplay.")
    ai = {"description": "The AI's words"}
    assert steps.start_description(prefs, "wardogs", ai) == "WarDogs gameplay."
    assert steps.start_description(prefs, "gta6", ai) == "Follow for more GTA 6!"
    assert steps.start_description(prefs, "other", ai) == "The AI's words"      # no game text: the AI's
    assert steps.start_description(None, "gta6", ai) == "The AI's words"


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

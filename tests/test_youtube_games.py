"""Tab 5's post template (tags, title prefix, description footer) is kept per game."""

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


def test_the_schedule_starts_today_and_the_calendar_opens_on_this_month(app, ini):
    from PySide6.QtCore import QDate

    _prefs, tab = _tab()
    today = QDate.currentDate()
    assert tab.first_edit.date() == today and tab._first_free_day() == today
    calendar = tab.when_edit.calendarWidget()
    calendar.parentWidget().show()                    # the popup opens: a short with no date holds the January 2000 marker
    assert (calendar.yearShown(), calendar.monthShown()) == (today.year(), today.month())



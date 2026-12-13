"""Channel > Report: the coach's card and the rows it marks, with a made-up channel and no model."""

import os
import time
from datetime import date, timedelta

import pytest

from src import ai_coach, analysis, channel, coach

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
widgets = pytest.importorskip("PySide6.QtWidgets")


def _video(number, game="GTA", day=None, **values):
    """A public Short; a higher number is newer, and stayed rises with it."""
    day = day or date(2026, 11, 1) + timedelta(days=number)
    values = {"views": 100, "engaged": 10 + number, "percent": 90, "likes": 2, **values}
    return channel.Video(video_id=f"{game}{number}", title=f"[{game}] clip {number}" if game else f"clip {number}",
                         published=day.isoformat(), published_at=f"{day}T18:00:00Z", short=True, length=20,
                         privacy="public", **values)


def _report(days=28):
    end = date(2026, 12, 12)
    videos = [_video(n) for n in range(1, 9)] + [_video(n, "") for n in range(1, 4)]
    start = end - timedelta(days=days - 1) if days else channel.ALL_TIME
    return channel.Report(start, end, channel.Stats(views=1100), channel.Stats(views=1100), videos,
                          all_time=not days)


@pytest.fixture()
def tab(tmp_path, monkeypatch):
    _app = widgets.QApplication.instance() or widgets.QApplication([])
    from src import steps
    from src.channel_tab import ChannelTab

    monkeypatch.setattr(steps, "settings_file", lambda: tmp_path / "t.ini")
    monkeypatch.setattr(ai_coach, "suggest", lambda *_a: ai_coach.Suggestion("Shorter ones hold.", "Cut the start."))
    tab = ChannelTab(steps.Prefs())
    tab.show_report(_report())
    yield tab
    tab.stop_for_close()


def _finish(tab):
    until = time.monotonic() + 20
    while tab.ai_runner.busy() and time.monotonic() < until:
        widgets.QApplication.processEvents()
        time.sleep(0.01)
    assert not tab.ai_runner.busy()


def _parts(tab):
    """What the Coach column says, and whether the row is coloured, by video id."""
    from PySide6.QtCore import Qt
    from src import theme
    from src.channel_tab import COACH

    found = {}
    for row in range(tab.table.rowCount()):
        first = tab.table.item(row, 0)
        coloured = first.background().color().name() == theme.ANALYZED
        said = tab.table.item(row, COACH).text()
        assert coloured == bool(said)
        if said:
            assert first.foreground().color().name() == "#ffffff"
            found[first.data(Qt.ItemDataRole.UserRole)] = said
    return found


def test_nothing_runs_until_analyze_is_pressed(tab):
    card = tab.card
    assert [tab.game_combo.itemText(i) for i in range(tab.game_combo.count())] == ["All games", "GTA", "Untagged"]
    assert tab.game_combo.currentData() == coach.ALL
    assert card.count.value() == coach.COUNT_DEFAULT and card.button.text() == "Analyze"
    assert not tab.ai_runner.busy() and card.content.isHidden() and "Press Analyze" in card.message.text()
    assert _parts(tab) == {} and tab.legend.isHidden()


def test_analyze_fills_the_card_and_marks_its_videos(tab):
    card = tab.card
    card.count.setValue(5)
    card.button.click()
    assert not card.button.isEnabled() and card.button.text() == "Analyzing…"
    _finish(tab)
    found = card.analysis
    assert card.button.isEnabled() and not card.content.isHidden() and card.message.isHidden()
    parts = _parts(tab)
    assert sorted(parts) == [f"GTA{n}" for n in range(4, 9)]            # the newest 5 of the game
    assert parts == {**dict.fromkeys(found.videos, "Analyzed"), **dict.fromkeys(found.best, "Best"),
                     **dict.fromkeys(found.weakest, "Weakest")}
    assert not tab.legend.isHidden()
    assert "Do next:</b> Cut the start." in card.next.text() and "Shorter ones hold." in card.why.text()
    assert "Stayed" in card.scores[0].text() and "✗" in card.scores[0].text() and "focus" in card.scores[0].text()
    assert "✓" in card.scores[1].text() and "focus" not in card.scores[1].text()
    assert "5 videos published" in card.based.text() and "last 28 days" in card.based.text()
    assert "AI compared 2 with 2 on Stayed" in card.based.text() and card.since.isHidden()


def test_no_ai_means_no_claim_that_it_read(tab, monkeypatch):
    def refuse(*_a):
        raise ai_coach.Unavailable("the AI model is not downloaded yet")

    monkeypatch.setattr(ai_coach, "suggest", refuse)
    tab.card.button.click()
    _finish(tab)
    assert "not downloaded" in tab.card.why.text() and "Do next:</b> Start on the action" in tab.card.next.text()
    assert "AI compared" not in tab.card.based.text() and "read:" not in tab.card.based.text()


def test_each_count_game_and_period_shows_its_own(tab):
    card = tab.card
    card.button.click()
    _finish(tab)
    shown = _parts(tab)
    card.count.setValue(6)
    assert card.content.isHidden() and "last 6 videos" in card.message.text() and _parts(tab) == {}
    card.count.setValue(10)
    assert _parts(tab) == shown
    tab.game_combo.setCurrentIndex(2)                                   # Untagged
    assert card.content.isHidden() and _parts(tab) == {} and tab.prefs.get("youtube/report_game") == ""
    assert tab.table.rowCount() == 3 and "Untagged" in tab.period_label.text()
    tab.game_combo.setCurrentIndex(0)
    tab.show_report(_report(7))
    assert card.content.isHidden() and _parts(tab) == {} and tab.period_label.text() == "Shorts · last 7 days"
    tab.show_report(_report())
    assert _parts(tab) == shown and not tab.ai_runner.busy()


def test_a_job_ending_after_the_period_changed_only_saves(tab):
    tab.card.button.click()
    tab.show_report(_report(0))
    _finish(tab)
    assert tab.card.content.isHidden() and _parts(tab) == {} and analysis.load(28, coach.ALL, 10) is not None
    assert tab.period_label.text() == "Shorts · all time"
    tab.show_report(_report())
    assert not tab.card.content.isHidden() and _parts(tab)


def test_shorts_only_is_said_once_and_the_selectors_are_remembered(tab):
    from src import steps

    tab.card.button.click()
    _finish(tab)
    said = " ".join(label.text() for label in tab.card.findChildren(widgets.QLabel))
    assert said.count("Shorts only") == 1
    tab.card.count.setValue(12)
    tab.game_combo.setCurrentIndex(2)
    tab.prefs.save()
    from src.channel_tab import ChannelTab

    again = ChannelTab(steps.Prefs())
    again.show_report(_report())
    assert (again.card.count.value(), again.game_combo.currentData()) == (12, "")


def test_a_refresh_clears_the_analysis_and_the_type_filter_hides_it(tab):
    card = tab.card
    card.button.click()
    _finish(tab)
    assert "Last analyzed at" in card.analyzed.text() and _parts(tab)
    tab.kind_combo.setCurrentIndex(0)                                   # All videos: no coach
    assert card.content.isHidden() and "Pick Shorts" in card.message.text() and not card.button.isEnabled()
    assert _parts(tab) == {}
    tab.kind_combo.setCurrentIndex(1)
    assert _parts(tab)                                                  # back: the same analysis
    fresh = _report()
    fresh.fetched = "2026-12-13T22:40"                                  # new data from a Refresh
    tab.show_report(fresh)
    assert card.content.isHidden() and _parts(tab) == {} and "before the last Refresh" in card.message.text()
    assert "data from 13 Dec 22:40" in tab.period_label.text()


def test_each_period_shows_what_was_read_of_it_without_reading(tab, monkeypatch):
    seven = _report(7)
    seven.fetched = "2026-12-13T10:00"
    channel.save_report(seven)
    channel.save_report(_report())
    monkeypatch.setattr(tab, "refresh", lambda: pytest.fail("the period must not read YouTube"))
    tab.days_combo.setCurrentIndex(tab.days_combo.findData(7))
    assert tab.report == seven and tab.prefs.get("youtube/report_days") == 7
    tab.days_combo.setCurrentIndex(tab.days_combo.findData(90))
    assert tab.report is None and "Press Refresh" in tab.status.text() and "Refresh" in tab.card.message.text()


def test_one_game_filters_the_table_the_tiles_and_the_coach(tab):
    tab.game_combo.setCurrentIndex(1)                                   # GTA
    assert tab.table.rowCount() == 8 and tab.figures[0].text() == "800"     # its 8 videos, added up
    tab.card.count.setValue(5)
    tab.card.button.click()
    _finish(tab)
    assert sorted(_parts(tab)) == [f"GTA{n}" for n in range(4, 9)] and tab.card.analysis.game == "GTA"
    tab.game_combo.setCurrentIndex(0)
    assert tab.table.rowCount() == 11 and tab.figures[0].text() == "1,100" and _parts(tab) == {}

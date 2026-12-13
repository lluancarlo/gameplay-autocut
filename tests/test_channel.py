"""Channel > Report: the channel's reports, with YouTube faked."""

import csv
import os
from datetime import date

import pytest

from src import channel, youtube

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class _Answer:
    status_code = 200

    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


def _table(names, *rows):
    return {"columnHeaders": [{"name": n} for n in names], "rows": [list(r) for r in rows]}


class _Session:
    def __init__(self, _creds):
        pass

    def get(self, url, params, timeout):
        if url != channel.REPORTS_URL:
            return _Answer({"items": [{"id": "a", "snippet": {"title": "=A", "publishedAt": "2026-12-01T18:00:00Z"}}]})
        names = list(channel.METRICS)
        short = ("a", 100, 80, 30, 90.0, 8, 2)
        long = ("b", 300, 120, 30, 50.0, 12, 0)
        if "dimensions" not in params:
            return _Answer(_table(names, (400, 200, 60, 70.0, 20, 2)))
        if params["dimensions"] == "creatorContentType":
            return _Answer(_table(["creatorContentType", *names], ("shorts", *short[1:]),
                                  ("videoOnDemand", *long[1:])))
        assert params["dimensions"] == "video"          # YouTube refuses it with the content type
        rows = (short,) if params.get("filters") == "creatorContentType==shorts" else (short, long)
        return _Answer(_table(["video", *names], *rows))


class _Creds:
    scopes = youtube.SCOPES


@pytest.fixture()
def report(monkeypatch):
    from google.auth.transport import requests as transport

    monkeypatch.setattr(transport, "AuthorizedSession", _Session)
    return channel.fetch(_Creds(), 28)


def test_the_report_has_totals_videos_and_titles(report):
    first, second = report.videos
    assert report.totals.views == 400 and report.totals.stayed == 50
    assert (first.title, first.published, first.short) == ("=A", "2026-12-01", True)
    assert (first.stayed, first.likes_per_1000, first.subscribers_per_1000) == (80, 100, 25)
    assert second.title == "b" and not second.short                 # no title came back: the id
    assert (report.shorts.views, report.shorts.percent) == (100, 90)


def test_the_period_is_full_days_up_to_yesterday():
    assert channel.period(7, date(2026, 12, 8)) == (date(2026, 12, 1), date(2026, 12, 7))


def test_an_older_sign_in_asks_for_a_reconnect():
    class Old:
        scopes = youtube.SCOPES[:2]

    with pytest.raises(youtube.NotConnected, match="Reconnect"):
        channel.fetch(Old(), 28)


def test_the_csv_keeps_a_title_from_being_a_formula(report, tmp_path):
    channel.write_csv(tmp_path / "c.csv", report.videos)
    with open(tmp_path / "c.csv", encoding="utf-8-sig", newline="") as fh:
        assert list(csv.reader(fh))[1][1] == "'=A"


def test_the_tab_shows_sorts_and_filters(report, tmp_path, monkeypatch):
    widgets = pytest.importorskip("PySide6.QtWidgets")
    _app = widgets.QApplication.instance() or widgets.QApplication([])
    from src import steps
    from src.channel_tab import ChannelTab

    monkeypatch.setattr(steps, "settings_file", lambda: tmp_path / "t.ini")
    tab = ChannelTab(steps.Prefs())
    tab.show_report(report)
    assert [tab.table.item(r, 0).text() for r in range(2)] == ["b", "=A"]     # most viewed first
    assert tab.figures[0].text() == "400" and tab.export_button.isEnabled()
    tab.shorts_check.setChecked(True)
    assert tab.table.rowCount() == 1 and tab.figures[0].text() == "100"

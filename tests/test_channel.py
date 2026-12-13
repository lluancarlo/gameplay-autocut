"""Channel > Report: the channel's reports, with YouTube faked."""

import csv
import json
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
    asked: list = []

    def __init__(self, _creds):
        _Session.asked = []

    def get(self, url, params, timeout):
        self.asked.append((url, dict(params)))
        if url.endswith("/channels"):
            return _Answer({"items": [{"id": "ch", "contentDetails": {"relatedPlaylists": {"uploads": "up"}}}]})
        if url.endswith("/playlistItems"):
            first = "pageToken" not in params
            ids = ["a", "b"] if first else ["c"]
            return _Answer({"items": [{"contentDetails": {"videoId": i}} for i in ids],
                            **({"nextPageToken": "two"} if first else {})})
        if url.endswith("/videos"):
            return _Answer({"items": [_item(i) for i in params["id"].split(",")]})
        names = list(channel.METRICS)
        short = ("a", 100, 80, 30, 90.0, 8, 2, 14, 1, 3, 0)
        long = ("b", 300, 120, 30, 50.0, 12, 0, 60, 2, 0, 1)
        if "dimensions" not in params:
            return _Answer(_table(names, (400, 200, 60, 70.0, 20, 2, 30, 3, 3, 1)))
        if params["dimensions"] == "creatorContentType":
            return _Answer(_table(["creatorContentType", *names], ("shorts", *short[1:]),
                                  ("videoOnDemand", *long[1:])))
        assert params["dimensions"] == "video"          # YouTube refuses it with the content type
        rows = (short,) if params.get("filters") == "creatorContentType==shorts" else (long, short)
        return _Answer(_table(["video", *names], *rows))


def _item(video_id):
    snippet = {"title": {"a": "=A", "b": "b", "c": "Next"}[video_id], "publishedAt": "2026-12-01T18:00:00Z"}
    status = {"privacyStatus": "public"}
    if video_id == "c":
        status = {"privacyStatus": "private", "publishAt": "2999-01-01T18:00:00Z"}
    return {"id": video_id, "snippet": snippet, "status": status,
            "contentDetails": {"duration": "PT10M" if video_id == "b" else "PT20S"}}


class _Creds:
    scopes = youtube.SCOPES


@pytest.fixture()
def report(monkeypatch):
    from google.auth.transport import requests as transport

    monkeypatch.setattr(transport, "AuthorizedSession", _Session)
    return channel.fetch(_Creds(), 28)


def test_the_report_lists_every_video_of_the_channel(report):
    first, second, third = report.videos
    assert report.totals.views == 400 and report.totals.stayed == 50
    assert (second.title, second.published, second.short, second.length) == ("=A", "2026-12-01", True, 20)
    assert (second.stayed, second.likes_per_1000, second.subscribers_per_1000) == (80, 100, 25)
    assert (second.duration, second.shares, second.comments, second.lost) == (14, 3, 1, 0)
    assert first.title == "b" and not first.short
    assert (third.title, third.views, third.short, third.published) == ("Next", 0, True, "2999-01-01")
    assert (report.shorts.views, report.shorts.percent, report.long.views) == (100, 90, 300)
    assert not report.all_time


def test_all_time_asks_from_the_first_day(monkeypatch):
    from google.auth.transport import requests as transport

    monkeypatch.setattr(transport, "AuthorizedSession", _Session)
    report = channel.fetch(_Creds(), 0)
    assert report.all_time and report.start == channel.ALL_TIME
    assert not [p for _u, p in _Session.asked if "startDate" in p and p["startDate"] != "2008-07-01"]


def test_a_saved_report_loads_again_also_one_from_before(report, tmp_path, monkeypatch):
    monkeypatch.setattr(channel, "report_file", lambda days: tmp_path / f"r{days}.json")
    channel.save_report(report)
    assert channel.load_report(28) == report and channel.load_report(7) is None and report.fetched
    old = json.loads((tmp_path / "r28.json").read_text(encoding="utf-8"))
    del old["long"], old["all_time"]
    old.update(previous=None, last_upload="2026-12-01", scheduled=1)       # no longer read
    for video in old["videos"]:
        for name in ("duration", "comments", "shares", "lost", "published_at", "length", "privacy"):
            del video[name]
    del old["fetched"]
    (tmp_path / "r28.json").unlink()
    monkeypatch.setattr(channel.config, "DATA_DIR", tmp_path)       # an older build's one file
    (tmp_path / "channel").mkdir()
    (tmp_path / "channel" / "report.json").write_text(json.dumps(old), encoding="utf-8")
    assert channel.load_report(28).videos[0].length == 0 and channel.load_report(7) is None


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
        assert list(csv.reader(fh))[2][1] == "'=A"


def test_the_tab_shows_filters_and_opens_a_video(report, tmp_path, monkeypatch):
    widgets = pytest.importorskip("PySide6.QtWidgets")
    _app = widgets.QApplication.instance() or widgets.QApplication([])
    from src import config, retention, steps
    from src.channel_tab import ChannelTab

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "cache")
    monkeypatch.setattr(steps, "settings_file", lambda: tmp_path / "t.ini")
    retention.save(retention.Retention("a", date.today().isoformat(), [0.5, 1.0], [0.8, 0.4],
                                       sources={"SHORTS": 9, "YT_SEARCH": 1},
                                       start=report.start.isoformat(), end=report.end.isoformat()))
    tab = ChannelTab(steps.Prefs())
    assert tab.kind_combo.currentData() == "short"             # where the coach is
    tab.kind_combo.setCurrentIndex(0)
    tab.show_report(report)
    assert tab.table.rowCount() == 2 and [tab.table.item(r, 0).text() for r in range(2)] == ["b", "=A"]
    assert "2 public videos (1 scheduled not shown: see Upload)" in tab.status.text()    # "Next" is scheduled
    assert tab.figures[0].text() == "400" and tab.export_button.isEnabled()
    tab.kind_combo.setCurrentIndex(1)
    assert tab.table.rowCount() == 1 and tab.figures[0].text() == "100"
    tab.table.selectRow(0)                                    # read today: nothing is asked of YouTube
    assert not tab.detail.isHidden() and not tab.chart.isHidden() and not tab.detail_runner.busy()
    assert "Shorts feed 90%" in tab.detail_label.text() and tab.chart.second_at(10_000) == 20
    tab.kind_combo.setCurrentIndex(2)                         # the long video alone: the Short's curve goes
    assert tab.table.rowCount() == 1 and tab.figures[0].text() == "300" and tab.detail.isHidden()


def test_a_video_analytics_has_not_reached_yet_takes_the_live_counts(monkeypatch, tmp_path):
    """Published inside the period with nothing in Analytics: views, likes and comments as YouTube counts
    them now. An older video with nothing in the period stays at zero: its live count is of all time."""
    from datetime import timedelta

    from google.auth.transport import requests as transport

    from src import coach

    today = date.today().isoformat() + "T10:00:00Z"
    stats = {"statistics": {"viewCount": "995", "likeCount": "40", "commentCount": "3"}}

    original = _item

    def item(video_id):
        found = {**original(video_id), **stats}
        if video_id == "c":                                   # public, posted this morning
            found["status"], found["snippet"] = {"privacyStatus": "public"}, {"title": "New", "publishedAt": today}
        return found

    monkeypatch.setattr(transport, "AuthorizedSession", _Session)
    monkeypatch.setitem(globals(), "_item", item)
    report = channel.fetch(_Creds(), 7)
    new = next(v for v in report.videos if v.title == "New")
    assert new.live and (new.views, new.likes, new.comments, new.engaged) == (995, 40, 3, 0)
    assert not any(v.live for v in report.videos if v.title != "New")     # Analytics had them
    assert new not in coach._public_shorts(report)

    old = {**item("c"), "snippet": {"title": "Old", "publishedAt": (date.today() - timedelta(days=30)).isoformat()
                                    + "T10:00:00Z"}}
    monkeypatch.setitem(globals(), "_item", lambda i: old if i == "c" else item(i))
    report = channel.fetch(_Creds(), 7)
    assert next(v for v in report.videos if v.title == "Old").views == 0

    widgets = pytest.importorskip("PySide6.QtWidgets")
    _app = widgets.QApplication.instance() or widgets.QApplication([])
    from src import config, steps
    from src.channel_tab import COLUMNS, ChannelTab

    monkeypatch.setitem(globals(), "_item", item)
    report = channel.fetch(_Creds(), 7)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "cache")
    monkeypatch.setattr(steps, "settings_file", lambda: tmp_path / "t.ini")
    tab = ChannelTab(steps.Prefs())
    tab.show_report(report)
    row = next(r for r in range(tab.table.rowCount()) if tab.table.item(r, 0).text() == "New")
    shown = {c[0]: tab.table.item(row, n).text() for n, c in enumerate(COLUMNS)}
    assert (shown["Views"], shown["Comments"], shown["★ Stayed"], shown["Hours"]) == ("995", "3", "—", "—")
    assert "Live count" in tab.table.item(row, 3).toolTip()

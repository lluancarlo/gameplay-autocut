"""Retention of one video, with YouTube faked."""

from datetime import date

import pytest

from src import config, retention, youtube
from src.channel import Video

TODAY = date(2026, 1, 28)


def _table(names, *rows):
    return {"columnHeaders": [{"name": n} for n in names], "rows": [list(r) for r in rows]}


class _Get:
    def __init__(self, curve=True, refuse=""):
        self.curve, self.refuse, self.asked = curve, refuse, []

    def __call__(self, _url, params):
        self.asked.append(params)
        dimension = params["dimensions"]
        if dimension == self.refuse:
            raise youtube.UploadError("YouTube said: not supported")
        if dimension == "elapsedVideoTimeRatio":
            rows = [(i / 100, 1.5 if i == 80 else (1.0 if i < 30 else 0.5), 0.6) for i in range(1, 101)]
            return _table([dimension, "audienceWatchRatio", "relativeRetentionPerformance"],
                          *(rows if self.curve else []))
        if dimension == "insightTrafficSourceType":
            return _table([dimension, "views"], ("SHORTS", 90), ("YT_SEARCH", 10))
        return _table([dimension, "views", "averageViewPercentage"], ("SUBSCRIBED", 5, 80.0))


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)


VIDEO = Video(video_id="abc", published="2026-01-01", length=20)


def test_the_curve_and_its_figures():
    get = _Get()
    found = retention.fetch(get, VIDEO, TODAY)
    assert (get.asked[0]["filters"], get.asked[0]["startDate"], get.asked[0]["endDate"]) == (
        "video==abc", "2026-01-01", "2026-01-28")
    assert len(found.watching) == 100 and found.sources == {"SHORTS": 90, "YT_SEARCH": 10}
    assert found.viewers == {"SUBSCRIBED": [5, 80.0]}
    said = retention.summary(found, 20)
    assert (said.at_2s, said.at_end, said.drop) == (1.0, 0.5, 1.0)
    assert 15 < said.drop_second <= 16 and said.replay_second == pytest.approx(16)      # the fall off the replay
    assert said.relative == pytest.approx(0.6) and retention.summary(found, 0) is None


def test_a_video_scheduled_ahead_is_not_asked_past_today():
    get = _Get()
    retention.fetch(get, Video(video_id="abc", published="2027-01-01"), TODAY)
    assert get.asked[0]["startDate"] == "2026-01-28"


def test_no_curve_is_an_answer_and_is_kept_for_the_day():
    get = _Get(curve=False)
    found = retention.read(get, VIDEO, TODAY)
    assert retention.summary(found, 20) is None and not found.problem
    assert retention.read(get, VIDEO, TODAY) == found and len(get.asked) == 3
    retention.read(get, VIDEO, date(2026, 1, 29))
    assert len(get.asked) == 6


def test_a_refusal_is_told_and_not_kept():
    found = retention.read(_Get(refuse="elapsedVideoTimeRatio"), VIDEO, TODAY)
    assert "not supported" in found.problem and not found.watching and found.sources
    assert retention.load() == {}


def test_without_a_replay_the_drop_is_where_people_leave():
    times = [i / 100 for i in range(1, 101)]
    said = retention.summary(retention.Retention(times=times, watching=[1.0 if t < 0.3 else 0.5 for t in times]), 20)
    assert said.drop == 0.5 and 4.5 < said.drop_second < 6 and said.replay_second is None and said.relative is None

"""The AI suggestion, with the model faked."""

from datetime import date

import pytest

from src import ai_coach, video_io, youtube
from src.channel import Report, Stats, Video


def _report():
    videos = [Video(video_id=str(i), title=f"Clip {i} #gta6", short=True, views=100, engaged=e)
              for i, e in enumerate([5, 10, 20, 30, 40])]
    shorts = Stats(views=500, engaged=105)
    return Report(date(2026, 1, 1), date(2026, 1, 28), shorts, shorts, videos, Stats(views=100, engaged=10))


def _reels(tmp_path):
    for i in range(5):
        (tmp_path / f"{i}.mp4").write_bytes(b"x")
    shorts = [youtube.Short(file=f"{i}.mp4", title="t", video_id=str(i)) for i in range(5)]
    youtube.Manifest(tmp_path / "rec_shorts.json", game="gta6", shorts=shorts).save()


class _Server:
    asked: list = []
    answer = {"observation": "Video A starts mid-crash.", "experiment": "Open on action.", "videos_used": ["A"]}

    def start(self, _cancel):
        pass

    def stop(self):
        pass

    def ask(self, content, _tokens, schema, raw):
        self.asked.append(content)
        if "observation" in schema["properties"]:
            return self.answer
        return {"shows": "a car", "action": "some"}


@pytest.fixture()
def fake(tmp_path, monkeypatch):
    monkeypatch.setattr(youtube, "FOLDER", tmp_path / "yt")
    monkeypatch.setattr(ai_coach, "_server", lambda _cancel: _Server())
    monkeypatch.setattr(ai_coach, "pictures", lambda *a: [b"jpg"])
    _Server.asked = []
    _reels(tmp_path)
    return tmp_path


def test_openings_are_described_blind_then_compared_and_cached(fake):
    result = ai_coach.suggest(_report(), [fake], video_io.Canceller())
    assert result.observation == "\u201cClip 4\u201d starts mid-crash." and result.videos == ["Clip 4"]
    assert (result.seen, result.compared) == (4, 4) and len(_Server.asked) == 5
    assert all("%" not in call[0]["text"] for call in _Server.asked[:4])      # no results while looking
    last = _Server.asked[-1][0]["text"]
    assert "a car" in last and "all_shorts_previous_period" in last and "#gta6" not in last
    assert ai_coach.suggest(_report(), [fake], video_io.Canceller()) == result
    assert len(_Server.asked) == 5                                           # from the cache


def test_an_invented_percentage_is_thrown_away(fake, monkeypatch):
    monkeypatch.setattr(_Server, "answer", {"observation": "Better ones keep 87%.", "experiment": "x",
                                            "videos_used": []})
    with pytest.raises(ai_coach.Unavailable, match="not in your data"):
        ai_coach.suggest(_report(), [fake], video_io.Canceller())

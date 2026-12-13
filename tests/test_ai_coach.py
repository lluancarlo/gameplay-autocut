"""The AI suggestion, with the model faked."""

from datetime import date

import pytest

from src import ai_coach, config, retention, video_io
from src.channel import Report, Stats, Video


def _report():
    videos = [Video(video_id=str(i), title=f"Clip {i} #gta6", short=True, views=100, engaged=e, length=20,
                    published_at="2026-01-05T18:00:00Z")
              for i, e in enumerate([5, 10, 20, 30, 40])]
    shorts = Stats(views=500, engaged=105)
    return Report(date(2026, 1, 1), date(2026, 1, 28), shorts, shorts, videos, Stats(views=100, engaged=10))


class _Server:
    asked: list = []
    answer = {"observation": "Video A is posted later.", "experiment": "Post later.", "videos_used": ["A"]}

    def start(self, _cancel):
        pass

    def stop(self):
        pass

    def ask(self, content, _tokens, schema, raw):
        self.asked.append(content)
        return self.answer


@pytest.fixture()
def fake(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ai_coach, "_server", lambda _cancel: _Server())
    _Server.asked = []
    retention.save(retention.Retention("4", "2026-01-28", [0.1, 0.5, 1.0], [0.9, 1.2, 0.4]))


def test_the_model_is_told_youtubes_numbers_once_and_the_answer_is_kept(fake):
    result = ai_coach.suggest(_report(), video_io.Canceller())
    assert result.observation == "\u201cClip 4\u201d is posted later." and result.videos == ["Clip 4"]
    assert (result.compared, result.curves) == (4, 1) and len(_Server.asked) == 1
    [content] = _Server.asked
    assert [part["type"] for part in content] == ["text"]                    # no pictures
    said = content[0]["text"]
    assert all(word in said for word in ("length_seconds", "published_day", "watching_at_the_end", '"40%"',
                                         "all_shorts_previous_period"))
    assert "#gta6" not in said
    assert ai_coach.suggest(_report(), video_io.Canceller()) == result and len(_Server.asked) == 1
    assert ai_coach.last() == result


def test_an_invented_percentage_is_thrown_away(fake, monkeypatch):
    monkeypatch.setattr(_Server, "answer", {"observation": "Better ones keep 87%.", "experiment": "x",
                                            "videos_used": []})
    with pytest.raises(ai_coach.Unavailable, match="not in your data"):
        ai_coach.suggest(_report(), video_io.Canceller())

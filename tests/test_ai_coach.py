"""The AI suggestion, with the model faked."""

from datetime import date

import pytest

from src import ai_coach, coach, retention, video_io
from src.channel import Report, Stats, Video


def _report():
    videos = [Video(video_id=str(i), title=f"Clip {i} #gta6", short=True, privacy="public", views=100, engaged=e,
                    length=20, shares=2, duration=14, description=f"Jump number {i} https://x.y #Stunt",
                    published_at=f"2026-01-0{i + 1}T18:00:00Z")
              for i, e in enumerate([5, 10, 20, 30, 40])]
    return Report(date(2026, 1, 1), date(2026, 1, 28), Stats(), Stats(), videos)


CURVES = {"4": retention.Retention("4", "2026-01-28", [0.1, 0.5, 1.0], [0.9, 1.2, 0.4], [0.7, 0.7, 0.7],
                                   {"SHORTS": 9, "YT_SEARCH": 1}, {"SUBSCRIBED": [5, 80.0]})}
BEFORE = {"date": "2026-01-10", "metric": "stayed", "then": "14%", "now": "21%", "suggested": "Start on the jump."}


class _Server:
    asked: list = []
    answer = {"observation": "Video A is posted later.", "experiment": "Post later."}

    def start(self, _cancel):
        pass

    def stop(self):
        pass

    def ask(self, content, _tokens, schema, raw):
        self.asked.append(content)
        return self.answer


@pytest.fixture()
def fake(monkeypatch):
    monkeypatch.setattr(ai_coach, "_server", lambda _cancel: _Server())
    _Server.asked = []


def _suggest(previous=None):
    report = _report()
    return ai_coach.suggest(report, coach.select(report, "", 10), CURVES, previous, video_io.Canceller())


def test_the_model_is_told_youtubes_numbers_and_the_advice_before(fake):
    assert _suggest(BEFORE) == ai_coach.Suggestion("“Clip 4” is posted later.", "Post later.")
    [content] = _Server.asked
    assert [part["type"] for part in content] == ["text"]                    # no pictures
    said = content[0]["text"]
    for word in ('"Stayed":"40%"', '"Average viewed"', '"Likes per 1,000"', '"Subscribers per 1,000"',
                 '"shares":2', '"average_view_seconds":14', "Jump number 4", "#stunt", "published_day",
                 "watching_at_the_end", "against_similar_length", '"shorts":"90%"', "5 views, 80% watched",
                 '"last_time"', "Start on the jump.", '"Stayed then":"14%"', "(target 50%)", '"differences"'):
        assert word in said, word
    assert "https://" not in said and "Clip 4 #gta6" not in said
    _suggest()                                                              # no cache here: asked again
    assert len(_Server.asked) == 2 and "last_time\":" not in _Server.asked[1][0]["text"]


def test_at_most_three_of_each_side_and_their_differences():
    report = _report()
    videos = [Video(video_id=str(i), title="t " * (1 if i < 4 else 6), short=True, privacy="public", views=100,
                    engaged=i * 10, length=10 if i > 3 else 30, published_at=f"2026-01-0{i + 1}T18:00:00Z")
              for i in range(8)]
    report.videos = videos
    data, ids = ai_coach.facts(coach.select(report, "", 20), {}, None)
    assert len(ids) == 6 and len(data["better"]) == len(data["weaker"]) == 3
    assert data["differences"]["length_seconds"] == {"better": "10", "weaker": "30"}
    assert data["differences"]["words_in_title"] == {"better": "6", "weaker": "1"}
    assert "published_hour" not in data["differences"]


def test_an_invented_percentage_is_thrown_away(fake, monkeypatch):
    monkeypatch.setattr(_Server, "answer", {"observation": "Better ones keep 87%.", "experiment": "x"})
    with pytest.raises(ai_coach.Unavailable, match="not in your data"):
        _suggest()


def test_a_title_of_hashtags_alone_is_still_named():
    video = Video(video_id="a", title="#gta6 #shorts")
    said = ai_coach.check({"observation": "Video A is shorter.", "experiment": "x"}, {}, {"A": video})
    assert said.observation == "\u201c#gta6 #shorts\u201d is shorter."

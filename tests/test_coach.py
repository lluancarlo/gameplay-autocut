"""The videos the coach takes and what their figures say."""

from datetime import date

from src import coach
from src.channel import Report, Stats, Video


def _video(number, **more):
    said = {"video_id": str(number), "title": f"v{number}", "short": True, "privacy": "public", "views": 100,
            "engaged": 60, "percent": 90, "likes": 3, "subscribers": 1,
            "published_at": f"2026-01-{number + 1:02d}T18:00:00Z"}
    return Video(**{**said, **more})


def _report(videos, **more):
    return Report(date(2026, 1, 1), date(2026, 1, 28), Stats(), Stats(), videos, **more)


def test_a_low_stayed_makes_the_opening_the_focus():
    report = _report([_video(n, engaged=e) for n, e in enumerate([5, 20, 21, 22, 23, 60])])
    said = coach.select(report, "", 10)
    assert (said.days, said.requested, said.metric, said.headline) == (28, 10, "stayed", "Fix the opening")
    assert [v.video_id for v in said.videos] == ["5", "4", "3", "2", "1", "0"]
    assert [v.video_id for v in said.best] == ["5", "4", "3"]
    assert [v.video_id for v in said.weakest] == ["0", "1", "2"]
    assert [s.metric for s in said.scores] == ["stayed", "percent", "likes_per_1000", "subscribers_per_1000"]
    assert (said.scores[0].name, said.scores[0].target, said.scores[0].passed) == ("Stayed", 50, False)
    assert said.scores[1].passed


def test_the_scores_come_from_the_videos_taken_weighted_by_views():
    videos = [_video(n) for n in range(5)] + [_video(5, views=500, engaged=300, percent=40)]
    scores = {s.metric: s.value for s in coach.select(_report(videos), "", 20).scores}
    assert scores["stayed"] == 60 and scores["percent"] == 65          # (5*100*90 + 500*40) / 1000


def test_the_newest_count_of_public_shorts_with_views_of_that_game():
    videos = [_video(n) for n in range(8)]
    videos[7].privacy, videos[6].short, videos[5].views, videos[4].title = "private", False, 29, "[ONE] v4"
    said = coach.select(_report(videos + [_video(8), _video(9)]), "", 5)
    assert [v.video_id for v in said.videos] == ["9", "8", "3", "2", "1"]


def test_the_focus_is_the_first_score_under_target_else_the_healthy_text():
    assert coach.select(_report([_video(n, percent=50) for n in range(5)]), "", 5).metric == "percent"
    good = [_video(n, engaged=70, percent=95, likes=4, subscribers=1) for n in range(5)]
    said = coach.select(_report(good), "", 5)
    assert said.metric == "stayed" and said.headline.startswith("Doing well")
    assert all(s.passed for s in said.scores)


def test_likes_rank_only_videos_with_enough_engaged_views():
    videos = [_video(n, percent=95, likes=1) for n in range(6)]
    videos[0].engaged, videos[0].likes = 10, 3
    said = coach.select(_report(videos), "", 10)
    assert said.metric == "likes_per_1000" and len(said.best) == len(said.weakest) == 2
    assert "0" not in [v.video_id for v in said.best + said.weakest]


def test_too_few_shorts_gives_no_scores():
    said = coach.select(_report([_video(0), _video(1)], all_time=True), "", 10)
    assert (said.days, said.metric, said.scores, said.best, said.weakest) == (0, "", [], [], [])
    assert "Not enough" in said.headline and ": 2." in said.tip and "needs 5" in said.tip
    assert len(said.videos) == 2


def test_the_games_are_listed_with_the_newest_videos_game_first():
    videos = [_video(0, title="[one] a"), _video(1, title="b"), _video(2, title="[TWO] c"),
              _video(3, title="[PRIVATE] d", privacy="private"), _video(4, title="[LONG] e", short=False)]
    assert coach.games(_report(videos)) == ["LONG", "TWO", "", "ONE"]           # long videos too: a filter of the page
    every = coach.select(_report(videos), coach.ALL, 10)
    assert {v.title for v in every.videos} == {"[one] a", "b", "[TWO] c"}
    assert coach.game_of(Video(title=" [gtavi] Jump")) == "GTAVI" and coach.game_of(Video(title="Jump")) == ""

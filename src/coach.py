"""What to work on next, from the newest Shorts of one game: no Qt here (coach_card.py shows it).

Their four figures are held against targets; the first one missed is the focus. The targets and texts
are in config/coach.json; they are this app's rules of thumb, not YouTube's numbers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import config
from .channel import Report, Stats, Video

COUNT_MIN, COUNT_MAX, COUNT_DEFAULT = 5, 20, 10      # how many videos the user may have analyzed

NAMES = {"stayed": "Stayed", "percent": "Average viewed", "likes_per_1000": "Likes per 1,000",
         "subscribers_per_1000": "Subscribers per 1,000"}


def shown(metric: str, value: float) -> str:
    if metric in ("stayed", "percent"):
        return f"{value:.0f}%"
    return f"{value:.1f}" if metric == "likes_per_1000" else f"{value:.2f}"


@dataclass
class Score:
    metric: str
    name: str
    value: float
    target: float

    @property
    def passed(self) -> bool:
        return self.value >= self.target


@dataclass
class Selection:
    days: int                    # the report's period, 0 = all time
    game: str
    requested: int               # how many videos were asked for
    videos: list[Video]          # the ones taken, newest first
    scores: list[Score]          # in the order of config/coach.json's focuses
    metric: str                  # the focus; "" = not enough to analyze
    headline: str
    tip: str
    best: list[Video]            # by `metric`
    weakest: list[Video]


ALL = "*"           # every game ("" is the untagged videos)


def of_game(video: Video, game: str) -> bool:
    return game == ALL or game_of(video) == game


def game_of(video: Video) -> str:
    """The "[GAME]" tag a title starts with, else "" (untagged)."""
    tag = re.match(r"\s*\[([^\]]{1,40})\]", video.title)
    return tag[1].strip().upper() if tag else ""


def period_days(report: Report) -> int:
    """The days of the report's period; 0 is all time."""
    return 0 if report.all_time else (report.end - report.start).days + 1


def _public_shorts(report: Report) -> list[Video]:
    """Newest first."""
    return sorted((v for v in report.videos if v.short and v.privacy == "public" and not v.live),
                  key=lambda v: v.published_at or v.published, reverse=True)


def games(report: Report) -> list[str]:
    """The games the public videos are tagged with ("" = untagged), the newest video's first."""
    public = sorted((v for v in report.videos if v.privacy in ("public", "")),
                    key=lambda v: v.published_at or v.published, reverse=True)
    return list(dict.fromkeys(game_of(v) for v in public))


def together(videos: list[Video]) -> Stats:
    """The videos as one: the counts added up, the percentage viewed weighted by views."""
    views = sum(v.views for v in videos)
    return Stats(views=views, engaged=sum(v.engaged for v in videos),
                 percent=sum(v.percent * v.views for v in videos) / views if views else 0.0,
                 likes=sum(v.likes for v in videos), subscribers=sum(v.subscribers for v in videos),
                 minutes=sum(v.minutes for v in videos))


def select(report: Report, game: str, count: int) -> Selection:
    """The newest `count` public Shorts of `game` (ALL: of any) with enough views, and what they say."""
    rules = config.load("coach")
    videos = [v for v in _public_shorts(report) if of_game(v, game) and v.views >= rules["min_views"]][:count]
    days = period_days(report)
    if len(videos) < rules["min_shorts"]:
        said = rules["not_enough"]
        tip = said["tip"].format(count=len(videos), needed=rules["min_shorts"], min_views=rules["min_views"])
        return Selection(days, game, count, videos, [], "", said["headline"], tip, [], [])

    total = together(videos)
    scores = [Score(f["metric"], NAMES[f["metric"]], getattr(total, f["metric"]), f["below"])
              for f in rules["focuses"]]
    missed = next((f for f, score in zip(rules["focuses"], scores) if not score.passed), None)
    metric, said = (missed["metric"], missed) if missed else ("stayed", rules["healthy"])

    ranked = [v for v in videos if metric in ("stayed", "percent") or v.engaged >= rules["min_engaged"]]
    ranked.sort(key=lambda v: getattr(v, metric), reverse=True)
    side = min(3, len(ranked) // 2)                    # never the same video on both sides
    return Selection(days, game, count, videos, scores, metric, said["headline"], said["tip"],
                     ranked[:side], ranked[::-1][:side])

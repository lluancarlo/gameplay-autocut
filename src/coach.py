"""What to work on next, from the channel's own Shorts: no Qt here (channel_tab.py shows it).

Videos are compared with the user's own typical (median) Short of the same game. The cut-offs and texts
are in config/coach.json; they are this app's rules of thumb, not YouTube's numbers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from statistics import median

from . import config
from .channel import Report, Video

NAMES = {"stayed": "Stayed", "percent": "Average viewed", "likes_per_1000": "Likes per 1,000",
         "subscribers_per_1000": "Subscribers per 1,000"}


def shown(metric: str, value: float) -> str:
    if metric in ("stayed", "percent"):
        return f"{value:.0f}%"
    return f"{value:.1f}" if metric == "likes_per_1000" else f"{value:.2f}"


@dataclass
class Advice:
    headline: str
    detail: str
    metric: str = ""             # "" = nothing to compare yet
    best: list[Video] = field(default_factory=list)
    worst: list[Video] = field(default_factory=list)
    notes: dict[str, list[str]] = field(default_factory=dict)     # by video id
    also: str = ""               # a second line: posting gap, reach, a video to follow up
    pool: list[Video] = field(default_factory=list)   # the Shorts best and worst were chosen from
    game: str = ""               # their game, when the channel has more than one


def game_of(video: Video, made: dict[str, dict]) -> str:
    """The "[GAME]" tag a title starts with, else the game noted at upload, else ""."""
    tag = re.match(r"\s*\[([^\]]{1,40})\]", video.title)
    return tag[1].strip().upper() if tag else str((made.get(video.video_id) or {}).get("game") or "").upper()


def _notes(group: list[Video], min_engaged: int) -> dict[str, list[str]]:
    stayed = median(v.stayed for v in group)
    percent = median(v.percent for v in group)
    views = median(v.views for v in group)
    liked = [v.likes_per_1000 for v in group if v.engaged >= min_engaged]
    likes = median(liked) if liked else 0.0
    notes: dict[str, list[str]] = {}
    for v in group:
        found = []
        if v.stayed < 0.75 * stayed:
            found.append("Weak opening")
        elif v.stayed > 1.25 * stayed:
            found.append("Strong opening")
        if v.percent >= 100 and v.percent > 1.15 * percent:
            found.append("Replayed")
        if likes and v.engaged >= min_engaged and v.likes_per_1000 > 1.5 * likes and v.views < views:
            found.append("Liked, few views")
        if found:
            notes[v.video_id] = found
    return notes


def _also(report: Report, groups: list[list[Video]], rules: dict, today: date) -> str:
    """The one most pressing thing besides the focus: a posting gap, falling reach, a hit, rising reach."""
    if report.last_upload and not report.scheduled:
        days = (today - date.fromisoformat(report.last_upload)).days
        if days > rules["quiet_days"]:
            return rules["quiet"].format(days=days)
    change = None
    before = report.previous
    if before is not None and before.views >= rules["reach_min_views"]:
        change = 100.0 * (report.shorts.views - before.views) / before.views
    if change is not None and change <= -rules["reach_change_percent"]:
        return rules["falling"].format(change=f"{-change:.0f}")
    hits = []
    for group in groups:
        if len(group) >= rules["min_per_game"]:
            typical = median(v.views for v in group)
            hits += [(v.views / typical, v) for v in group if typical and v.views >= rules["breakout_times"] * typical]
    if hits:
        times, video = max(hits, key=lambda h: h[0])
        title = " ".join(w for w in video.title.split() if not w.startswith("#"))[:60]
        return rules["breakout"].format(title=title, times=f"{times:.0f}")
    if change is not None and change >= rules["reach_change_percent"]:
        return rules["rising"].format(change=f"{change:.0f}")
    return ""


def advise(report: Report, made: dict[str, dict] | None = None, today: date | None = None) -> Advice:
    """`made`: history.load(), for the game of a video whose title does not say it."""
    rules = config.load("coach")
    made, today = made or {}, today or date.today()
    shorts = [v for v in report.videos if v.short]
    judged = [v for v in shorts if v.views >= rules["min_views"]]
    by_game: dict[str, list[Video]] = {}
    for video in judged:
        by_game.setdefault(game_of(video, made), []).append(video)
    also = _also(report, list(by_game.values()), rules, today)

    def only(case: str, **values) -> Advice:
        return Advice(rules[case]["headline"], rules[case]["tip"].format(**values), also=also)

    if not report.videos:
        return only("no_views" if report.last_upload or report.scheduled else "first_shorts")
    if not shorts:
        return only("long_only")
    if len(judged) < rules["min_shorts"] or not report.shorts.views:
        return only("not_enough", count=len(judged), needed=rules["min_shorts"], min_views=rules["min_views"])

    focus = next((f for f in rules["focuses"] if getattr(report.shorts, f["metric"]) < f["below"]), None)
    if focus is None:
        metric, headline, detail = "stayed", rules["healthy"]["headline"], rules["healthy"]["tip"]
    else:
        metric, headline = focus["metric"], focus["headline"]
        detail = f"{NAMES[metric]} is {shown(metric, getattr(report.shorts, metric))} across your Shorts. {focus['tip']}"
    detail += f" (From {len(judged)} Shorts: a hint, not proof.)"

    # Best and weakest from one game, the one with the most Shorts: games do not compare with each other.
    game, pool = max(by_game.items(), key=lambda g: len(g[1]))
    ranked = [v for v in pool if metric in ("stayed", "percent") or v.engaged >= rules["min_engaged"]]
    ranked.sort(key=lambda v: getattr(v, metric), reverse=True)
    count = min(3, len(ranked) // 2)                    # never the same video on both sides
    notes: dict[str, list[str]] = {}
    for group in by_game.values():
        if len(group) >= rules["min_per_game"]:
            notes.update(_notes(group, rules["min_engaged"]))
    return Advice(headline, detail, metric, ranked[:count], ranked[::-1][:count], notes, also, pool,
                  game if len(by_game) > 1 else "")

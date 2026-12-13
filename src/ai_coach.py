"""The local AI's two sentences for the coach's report: no Qt here (analysis.py runs it).

coach.py's rules choose the videos and the focus. Everything the model is told comes from YouTube (titles,
descriptions, length, publish time, numbers and, when there is one, the retention curve), worked out
here; the model (the one the clip review uses, offline, given text only) says what differs between the
better and the weaker Shorts and proposes one experiment. It never sees a video. An answer quoting a
percentage that is not in the data is thrown away.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from datetime import datetime
from statistics import mean, median
from typing import Callable

from . import coach, config, retention, video_io
from .channel import Report, Video
from .moments import judge

PER_SIDE = 3                     # at most this many best and this many weakest Shorts

ADVISE = """You coach a small gaming Shorts channel. The thing to improve is already chosen: {focus} \
({meaning}). Do not choose another.

DATA (the only facts you have):
{data}

"better" and "weaker" are the videos with the highest and lowest {focus}; "differences" sets the two groups \
side by side. In "observation", say in one short sentence what differs between them. If nothing clearly \
differs, say exactly that. In "experiment", give one concrete thing to do in the next 5 uploads, in one \
short sentence. When "last_time" is given and its score did not improve, suggest something else. Call a \
video "video A". You have not seen or heard the videos: never describe what is on screen. Write plain \
English. Never invent numbers, never say that something caused a result, never mention anything that is \
not in the data."""
MEANING = {"stayed": "the share of viewers who did not swipe away at the start",
           "percent": "how much of each video is watched",
           "likes_per_1000": "likes per 1,000 engaged views",
           "subscribers_per_1000": "subscribers gained per 1,000 engaged views"}


class Unavailable(RuntimeError):
    """No AI suggestion this time; the reason is for the user."""


@dataclass
class Suggestion:
    observation: str
    experiment: str


def _title(title: str) -> str:
    return " ".join(w for w in title.split() if not w.startswith("#"))[:90]


def _description(video: Video) -> str:
    """Its first words, without links and hashtags."""
    return " ".join(w for w in video.description.split() if not w.startswith(("#", "http")))[:150]


def _hashtags(video: Video) -> list[str]:
    return list(dict.fromkeys(tag.lower() for tag in re.findall(r"#\w+", f"{video.title} {video.description}")))[:8]


def _when(video: Video) -> datetime | None:
    """The local moment it went public."""
    try:
        when = datetime.fromisoformat(video.published_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when.astimezone() if when.tzinfo is not None else when


def _retention(video: Video, curve: retention.Retention | None) -> dict:
    """The curve in words, where the views came from and who watched."""
    if curve is None:
        return {}
    said = {}
    found = retention.summary(curve, video.length)
    if found is not None:
        said = {"watching_at_2_seconds": f"{found.at_2s:.0%}", "watching_at_the_end": f"{found.at_end:.0%}"}
        if found.drop_second is not None:
            said["biggest_drop"] = f"{found.drop:.0%} leave from second {found.drop_second:.0f}"
        if found.replay_second is not None:
            said["replayed_around_second"] = round(found.replay_second)
        if found.relative is not None:
            said["against_similar_length"] = f"{found.relative:.2f} (0.5 is typical)"
    total = sum(curve.sources.values())
    if total:
        top = sorted(curve.sources.items(), key=lambda s: s[1], reverse=True)[:3]
        said["views_from"] = {k.replace("_", " ").lower(): f"{v / total:.0%}" for k, v in top}
    for key, name in (("SUBSCRIBED", "subscribers"), ("UNSUBSCRIBED", "others")):
        if key in curve.viewers:
            views, percent = curve.viewers[key]
            said[name] = f"{views:.0f} views, {percent:.0f}% watched"
    return said


def _entry(key: str, video: Video, curves: dict) -> dict:
    said = {"id": key, "title": _title(video.title)}
    said.update({name: coach.shown(metric, getattr(video, metric)) for metric, name in coach.NAMES.items()})
    said.update(views=video.views, shares=video.shares, comments=video.comments)
    if video.duration:
        said["average_view_seconds"] = round(video.duration)
    if video.length:
        said["length_seconds"] = round(video.length)
    when = _when(video)
    if when is not None:
        said.update(published_day=when.strftime("%A"), published_hour=f"{when:%H}:00")
    for name, value in (("description", _description(video)), ("hashtags", _hashtags(video)),
                        ("retention", _retention(video, curves.get(video.video_id)))):
        if value:
            said[name] = value
    return said


def _differences(better: list[Video], weaker: list[Video], curves: dict) -> dict:
    """What sets the two groups apart, worked out here: a small model compares badly."""
    def at_2s(video: Video) -> float | None:
        found = retention.summary(curves.get(video.video_id), video.length)
        return None if found is None else 100 * found.at_2s

    # (name, the figure of one video, how the group's is taken, the least gap worth saying, unit)
    measures = (
        ("length_seconds", lambda v: v.length or None, mean, 4, ""),
        ("published_hour", lambda v: getattr(_when(v), "hour", None), median, 3, ""),
        ("words_in_title", lambda v: len(_title(v.title).split()), mean, 2, ""),
        ("words_in_description", lambda v: len(_description(v).split()), mean, 5, ""),
        ("hashtags", lambda v: len(_hashtags(v)), mean, 2, ""),
        ("titles_asking_a_question", lambda v: int("?" in v.title), sum, 2, ""),
        ("watching_at_2_seconds", at_2s, mean, 8, "%"),
    )
    said = {}
    for name, figure, together, gap, unit in measures:
        groups = [[x for v in group if (x := figure(v)) is not None] for group in (better, weaker)]
        if all(groups):
            high, low = (together(group) for group in groups)
            if abs(high - low) >= gap:
                said[name] = {"better": f"{high:.0f}{unit}", "weaker": f"{low:.0f}{unit}"}
    return said


def facts(selection: coach.Selection, curves: dict,
          previous: dict | None) -> tuple[dict, dict[str, Video]]:
    """What the model is told, and its short ids ("A", "B"...) back to the videos."""
    better, weaker = selection.best[:PER_SIDE], selection.weakest[:PER_SIDE]
    ids = dict(zip("ABCDEF", better + weaker))
    entries = [_entry(key, video, curves) for key, video in ids.items()]
    data = {"all_analyzed": {s.name: f"{coach.shown(s.metric, s.value)} (target {coach.shown(s.metric, s.target)})"
                             for s in selection.scores}}
    if selection.days:
        data["period_days"] = selection.days
    data.update(differences=_differences(better, weaker, curves),
                better=entries[:len(better)], weaker=entries[len(better):])
    if previous:
        data["last_time"] = {"date": previous["date"], "you_suggested": previous["suggested"],
                             f"{coach.NAMES[previous['metric']]} then": previous["then"], "now": previous["now"]}
    return data, ids


def check(answer: dict, data: dict, ids: dict[str, Video]) -> Suggestion:
    """The answer, or Unavailable when it cannot be trusted."""
    observation = str(answer.get("observation", "")).strip()
    experiment = str(answer.get("experiment", "")).strip()
    if not observation or not experiment:
        raise Unavailable("the answer was empty")
    known = set(re.findall(r"\d+(?:\.\d+)?%", json.dumps(data)))
    if set(re.findall(r"\d+(?:\.\d+)?%", f"{observation} {experiment}")) - known:
        raise Unavailable("the answer quoted a number that is not in your data")
    for key, video in ids.items():          # "video A" means nothing on screen: give the title
        name = f"“{_title(video.title) or video.title[:90]}”"      # a title can be hashtags alone
        observation, experiment = (re.sub(rf"\b[Vv]ideos? {key}\b", lambda _m: name, t)
                                   for t in (observation, experiment))
    return Suggestion(observation, experiment)


def _server(cancel: video_io.Canceller) -> "judge.Server":
    cfg = config.load("moments")["judge"]
    model = judge.model_for(cfg)
    folder = judge._folder()
    exe = folder / "llama" / "llama-server.exe"
    paths = [folder / name for name in model["files"]]
    if not exe.is_file() or not all(p.is_file() for p in paths):
        raise Unavailable("the AI model is not downloaded yet: analyze a recording once to get it")
    return judge.Server(exe, paths[0], paths[1], cfg)


def suggest(report: Report, selection: coach.Selection, curves: dict[str, retention.Retention],
            previous: dict | None, cancel: video_io.Canceller,
            log: Callable[[str], None] = lambda _m: None) -> Suggestion:
    """Ask the model about `selection`. `previous`: {"date", "metric", "then", "now", "suggested"} of the
    report before."""
    if not selection.metric or not selection.best:
        raise Unavailable("there are not enough Shorts to compare yet")
    data, ids = facts(selection, curves, previous)
    server = _server(cancel)
    finished = threading.Event()

    def watch() -> None:               # a request cannot be interrupted: stopping the model ends it
        while not finished.wait(0.2):
            if cancel.cancelled:
                server.stop()
                return

    threading.Thread(target=watch, daemon=True).start()
    try:
        log("Starting the local AI…")
        server.start(cancel)
        schema = {"type": "object",
                  "properties": {"observation": {"type": "string", "maxLength": 240},
                                 "experiment": {"type": "string", "maxLength": 200}},
                  "required": ["observation", "experiment"]}
        log("The AI is writing its suggestion…")
        text = ADVISE.format(focus=coach.NAMES[selection.metric], meaning=MEANING[selection.metric],
                             data=json.dumps(data, ensure_ascii=False, separators=(",", ":")))
        answer = server.ask([{"type": "text", "text": text}], 300, schema=schema, raw=True)
        return check(answer, data, ids)
    except (video_io.Cancelled, Unavailable):
        raise
    except Exception as error:  # noqa: BLE001 -- the rules' advice stays; say why there is no more
        cancel.check()
        raise Unavailable(f"the AI did not answer ({error})") from error
    finally:
        finished.set()
        server.stop()

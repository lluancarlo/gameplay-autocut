"""The local AI's suggestion under "Focus now": no Qt here (channel_tab.py runs it on a worker).

coach.py's rules still choose the focus. Everything the model is told comes from YouTube (titles,
length, publish time, numbers and, when there is one, the retention curve), worked out here; the model
(the one the clip review uses, offline, given text only) says what differs between the better and the
weaker Shorts and proposes one experiment. It never sees a video. An answer quoting a percentage that
is not in the data is thrown away.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import coach, config, retention, video_io, youtube
from .channel import Report, Video
from .moments import judge

VERSION = 5                      # part of the cache key: change it with the prompt
PER_SIDE = 3                     # at most this many best and this many weakest Shorts

ADVISE = """You coach a small gaming Shorts channel. The thing to improve is already chosen: {focus} \
({meaning}). Do not choose another.

DATA (the only facts you have):
{data}

Compare the videos in "better" with the ones in "weaker". In "observation", say in at most 2 sentences what \
differs between their titles, lengths, publish day and hour, or where viewers leave ("retention", when \
given). If nothing clearly differs, say exactly that. In "experiment", give one concrete thing to do in the \
next 5 uploads, in at most 2 sentences. List in "videos_used" the ids you relied on. You have not seen the \
videos: never describe what is on screen. Write plain English. Never invent numbers, never say that \
something caused a result, never mention anything that is not in the data."""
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
    videos: list[str]            # titles the model relied on
    compared: int                # videos it compared
    curves: int = 0              # of them, with a retention curve


def pick(pool: list[Video], metric: str) -> tuple[list[Video], list[Video]]:
    """(better, weaker) by `metric`, among the Shorts the coach compares (one game's)."""
    ranked = sorted(pool, key=lambda v: getattr(v, metric), reverse=True)
    count = min(PER_SIDE, len(ranked) // 2)
    return ranked[:count], ranked[::-1][:count]


def _title(title: str) -> str:
    return " ".join(w for w in title.split() if not w.startswith("#"))[:90]


def _published(video: Video) -> dict:
    """The local day and hour it went public."""
    try:
        when = datetime.fromisoformat(video.published_at.replace("Z", "+00:00"))
    except ValueError:
        return {}
    if when.tzinfo is not None:
        when = when.astimezone()
    return {"published_day": when.strftime("%A"), "published_hour": f"{when:%H}:00"}


def _curve(video: Video, curves: dict) -> dict:
    found = retention.summary(curves.get(video.video_id), video.length)
    if found is None:
        return {}
    said = {"watching_at_2_seconds": f"{found.at_2s:.0%}", "watching_at_the_end": f"{found.at_end:.0%}"}
    if found.drop_second is not None:
        said["biggest_drop"] = f"{found.drop:.0%} leave from second {found.drop_second:.0f}"
    if found.replay_second is not None:
        said["replayed_around_second"] = round(found.replay_second)
    return said


def facts(report: Report, metric: str, better: list[Video], weaker: list[Video],
          curves: dict) -> tuple[dict, dict[str, Video]]:
    """What the model is told, and its short ids ("A", "B"...) back to the videos."""
    ids: dict[str, Video] = {}

    def entry(video: Video) -> dict:
        key = "ABCDEFGH"[len(ids)]
        ids[key] = video
        said = {"id": key, "title": _title(video.title),
                coach.NAMES[metric]: coach.shown(metric, getattr(video, metric)), "views": video.views}
        if video.length:
            said["length_seconds"] = round(video.length)
        said.update(_published(video))
        curve = _curve(video, curves)
        if curve:
            said["retention"] = curve
        return said

    data = {"all_shorts_now": coach.shown(metric, getattr(report.shorts, metric)),
            "better": [entry(v) for v in better], "weaker": [entry(v) for v in weaker]}
    if not report.all_time:
        data["period_days"] = (report.end - report.start).days + 1
    if report.previous is not None and report.previous.views:
        data["all_shorts_previous_period"] = coach.shown(metric, getattr(report.previous, metric))
    return data, ids


def check(answer: dict, data: dict, ids: dict[str, Video]) -> tuple[str, str, list[str]]:
    """(observation, experiment, titles used), or Unavailable when the answer cannot be trusted."""
    observation = str(answer.get("observation", "")).strip()
    experiment = str(answer.get("experiment", "")).strip()
    if not observation or not experiment:
        raise Unavailable("the answer was empty")
    known = set(re.findall(r"\d+(?:\.\d+)?%", json.dumps(data)))
    if set(re.findall(r"\d+(?:\.\d+)?%", f"{observation} {experiment}")) - known:
        raise Unavailable("the answer quoted a number that is not in your data")
    used = [_title(ids[k].title) for k in dict.fromkeys(answer.get("videos_used") or []) if k in ids]
    for key, video in ids.items():          # "video A" means nothing on screen: give the title
        name = f"“{_title(video.title)}”"
        observation, experiment = (re.sub(rf"\b[Vv]ideos? {key}\b", lambda _m: name, t)
                                   for t in (observation, experiment))
    return observation, experiment, used


def _cache() -> Path:
    return config.DATA_DIR / "channel" / "coach.json"


def _load_cache() -> dict:
    try:
        data = json.loads(_cache().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _server(cancel: video_io.Canceller) -> "judge.Server":
    cfg = config.load("moments")["judge"]
    model = judge.model_for(cfg)
    folder = judge._folder()
    exe = folder / "llama" / "llama-server.exe"
    paths = [folder / name for name in model["files"]]
    if not exe.is_file() or not all(p.is_file() for p in paths):
        raise Unavailable("the AI model is not downloaded yet: analyze a recording once to get it")
    return judge.Server(exe, paths[0], paths[1], cfg)


def last() -> Suggestion | None:
    """The suggestion made last time, to show again without starting the model."""
    try:
        return Suggestion(**_load_cache()["last"]["suggestion"])
    except (KeyError, TypeError):
        return None


def suggest(report: Report, cancel: video_io.Canceller,
            log: Callable[[str], None] = lambda _m: None) -> Suggestion:
    advice = coach.advise(report)
    if not advice.metric:
        raise Unavailable("there are not enough Shorts to compare yet")
    better, weaker = pick(advice.pool, advice.metric)
    if not better:
        raise Unavailable("there are not enough Shorts to compare yet")
    data, ids = facts(report, advice.metric, better, weaker, retention.load())
    key = hashlib.sha256(json.dumps([VERSION, advice.metric, data]).encode()).hexdigest()
    previous = _load_cache().get("last") or {}
    if previous.get("key") == key:
        return Suggestion(**previous["suggestion"])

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
                  "properties": {"observation": {"type": "string", "maxLength": 400},
                                 "experiment": {"type": "string", "maxLength": 300},
                                 "videos_used": {"type": "array", "items": {"type": "string", "enum": list(ids)},
                                                 "maxItems": len(ids)}},
                  "required": ["observation", "experiment", "videos_used"]}
        log("The AI is writing its suggestion…")
        text = ADVISE.format(focus=coach.NAMES[advice.metric], meaning=MEANING[advice.metric],
                             data=json.dumps(data, indent=1, ensure_ascii=False))
        answer = server.ask([{"type": "text", "text": text}], 500, schema=schema, raw=True)
        observation, experiment, used = check(answer, data, ids)
    except (video_io.Cancelled, Unavailable):
        raise
    except Exception as error:  # noqa: BLE001 -- the rules' advice stays; say why there is no more
        cancel.check()
        raise Unavailable(f"the AI did not answer ({error})") from error
    finally:
        finished.set()
        server.stop()
    result = Suggestion(observation, experiment, used, compared=len(ids),
                        curves=sum("retention" in v for side in ("better", "weaker") for v in data[side]))
    try:
        _cache().parent.mkdir(parents=True, exist_ok=True)
        youtube._write_atomic(_cache(), json.dumps({"last": {"key": key, "suggestion": vars(result)}},
                                                   ensure_ascii=False, indent=1))
    except OSError:
        pass
    return result

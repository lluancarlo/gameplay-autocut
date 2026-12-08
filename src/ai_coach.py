"""The local AI's suggestion under "Focus now": no Qt here (channel_tab.py runs it on a worker).

coach.py's rules still choose the focus. The model (the one the clip review uses, offline) then works in
two steps, so that it cannot invent differences to fit the results:
  1. it describes the first seconds of each of a few reels, not knowing how any of them did;
  2. from those descriptions and the numbers, it says what differs and proposes one experiment.
An opening is 3 frames of the reel's file when it is on this PC (listed with its video id in a
`_shorts.json`), else the one first-frame picture YouTube serves for a public Short.
An answer quoting a percentage that is not in the data is thrown away.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import coach, config, history, video_io, youtube
from .channel import Report, Video
from .moments import judge

VERSION = 4                      # part of the cache key: change it with the prompts
SECONDS = (0.0, 1.0, 2.0)        # the frames of an opening
WIDTH = 336
PER_SIDE = 3                     # at most this many best and this many weakest openings

# frame0.jpg is not part of the Data API: should YouTube drop it, only reels with a file are seen.
FIRST_FRAME_URL = "https://i.ytimg.com/vi/{}/frame0.jpg"
LOOK = ("{what} of a vertical gaming video ({game}). Describe only what is visible in the sharp middle "
        "picture, not the blurred bars. Do not read or quote any text. Do not guess what happens next.")
SEVERAL, ONE = "These are 3 frames, at 0, 1 and 2 seconds,", "This is the very first frame"
LOOK_SCHEMA = {
    "type": "object",
    "properties": {
        "shows": {"type": "string", "maxLength": 200},
        "action": {"type": "string", "enum": ["none", "some", "intense"]},
    },
    "required": ["shows", "action"],
}
ADVISE = """You coach a small gaming Shorts channel. The thing to improve is already chosen: {focus} \
({meaning}). Do not choose another.

DATA (the only facts you have):
{data}

Compare the videos in "better" with the ones in "weaker". In "observation", say in at most 2 sentences what \
differs between their openings, titles or how they were made. "openings_with_no_action" is already counted: when both groups are alike there, say so and do not call \
the better ones more dynamic. If nothing clearly differs, say exactly that. \
In "experiment", give one concrete thing to do in the next 5 uploads, in at most 2 sentences. List in \
"videos_used" the ids you relied on. Write plain English. Never invent numbers, never say that something \
caused a result, never mention anything that is not in the data."""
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
    seen: int                    # openings it looked at
    compared: int                # videos it compared
    still: int = 0               # openings in which it saw no action


def files(folders: list[Path]) -> tuple[dict[str, Path], dict[str, str]]:
    """(video id -> reel file, video id -> game), from every `_shorts.json` in `folders`."""
    found: dict[str, Path] = {}
    games: dict[str, str] = {}
    for folder in dict.fromkeys(Path(f) for f in folders):
        for path in sorted(folder.glob(f"*{youtube.MANIFEST_SUFFIX}")) if folder.is_dir() else []:
            try:
                manifest = youtube.Manifest.load(path)
                for short in manifest.shorts:
                    if short.video_id and manifest.file(short).is_file():
                        found[short.video_id] = manifest.file(short)
                        games[short.video_id] = manifest.game
            except (OSError, ValueError, TypeError, AttributeError):
                continue
    return found, games


def pick(pool: list[Video], metric: str) -> tuple[list[Video], list[Video]]:
    """(better, weaker) by `metric`, among the Shorts the coach compares (one game's)."""
    ranked = sorted(pool, key=lambda v: getattr(v, metric), reverse=True)
    count = min(PER_SIDE, len(ranked) // 2)
    return ranked[:count], ranked[::-1][:count]


def pictures(video_id: str, file: Path | None, cancel: video_io.Canceller) -> list[bytes]:
    """The opening as JPEG pictures; none when it cannot be had."""
    if file is not None:
        return judge.frames_at(file, 0.0, SECONDS[-1] + 0.5, list(SECONDS), WIDTH, cancel)[0]
    import requests

    try:
        response = requests.get(FIRST_FRAME_URL.format(video_id), timeout=15)
    except requests.RequestException:
        return []
    return [response.content] if response.status_code == 200 and response.content[:2] == bytes((0xFF, 0xD8)) else []


def _title(title: str) -> str:
    return " ".join(w for w in title.split() if not w.startswith("#"))[:90]


def facts(report: Report, metric: str, better: list[Video], weaker: list[Video], looks: dict[str, dict],
          made: dict[str, dict]) -> tuple[dict, dict[str, Video]]:
    """What step 2 is told, and its short ids ("A", "B"...) back to the videos."""
    ids: dict[str, Video] = {}

    def entry(video: Video) -> dict:
        key = "ABCDEFGH"[len(ids)]
        ids[key] = video
        said = {"id": key, "title": _title(video.title),
                coach.NAMES[metric]: coach.shown(metric, getattr(video, metric)), "views": video.views}
        if video.video_id in looks:
            said["opening"] = looks[video.video_id]
        how = history.describe(made.get(video.video_id))
        if how:
            said["made"] = how
        return said

    data = {"period_days": (report.end - report.start).days + 1,
            "all_shorts_now": coach.shown(metric, getattr(report.shorts, metric)),
            "better": [entry(v) for v in better], "weaker": [entry(v) for v in weaker]}
    for side, videos in (("better", better), ("weaker", weaker)):
        looked = [looks[v.video_id] for v in videos if v.video_id in looks]
        if looked:
            still = sum(look.get("action") == "none" for look in looked)
            data.setdefault("openings_with_no_action", {})[side] = f"{still} of {len(looked)}"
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


def suggest(report: Report, folders: list[Path], cancel: video_io.Canceller,
            log: Callable[[str], None] = lambda _m: None) -> Suggestion:
    made = history.load()
    advice = coach.advise(report, made)
    if not advice.metric:
        raise Unavailable("there are not enough Shorts to compare yet")
    have, games = files(folders)
    better, weaker = pick(advice.pool, advice.metric)
    if not better:
        raise Unavailable("there are not enough Shorts to compare yet")
    shown = better + weaker
    cache = _load_cache()
    openings = cache.get("openings") or {}
    stamp = {v.video_id: f"{VERSION}|{have[v.video_id]}|{have[v.video_id].stat().st_mtime_ns}"
             if v.video_id in have else f"{VERSION}|{v.video_id}" for v in shown}
    looks = {v: openings[s]["look"] for v, s in stamp.items() if s in openings}
    key = hashlib.sha256(json.dumps([VERSION, advice.metric, str(report.start), str(report.end),
                                     [(v.video_id, v.views, v.engaged, v.percent, v.likes, v.subscribers)
                                      for v in better + weaker], sorted(stamp.values())]).encode()).hexdigest()
    last = cache.get("last") or {}
    if last.get("key") == key:
        return Suggestion(**last["suggestion"])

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
        for number, video in enumerate([v for v in shown if v.video_id not in looks], 1):
            cancel.check()
            log(f"The AI is looking at an opening ({number})…")
            seen = pictures(video.video_id, have.get(video.video_id), cancel)
            if not seen:
                continue
            game = games.get(video.video_id) or "video game"
            content = [{"type": "text", "text": LOOK.format(what=SEVERAL if len(seen) > 1 else ONE, game=game)}]
            content += [{"type": "image_url", "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(p).decode()}} for p in seen]
            looks[video.video_id] = server.ask(content, 300, schema=LOOK_SCHEMA, raw=True)
            openings[stamp[video.video_id]] = {"look": looks[video.video_id]}
        cancel.check()
        data, ids = facts(report, advice.metric, better, weaker, looks, made)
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
    result = Suggestion(observation, experiment, used, seen=len(looks), compared=len(ids),
                        still=sum(look.get("action") == "none" for look in looks.values()))
    try:
        _cache().parent.mkdir(parents=True, exist_ok=True)
        youtube._write_atomic(_cache(), json.dumps(
            {"openings": openings, "last": {"key": key, "suggestion": vars(result)}}, ensure_ascii=False, indent=1))
    except OSError:
        pass
    return result

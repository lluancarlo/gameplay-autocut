"""The coach's saved reports, one per period, game and number of videos: no Qt here (coach_card.py shows them).

`run` is what Analyze does: coach.py picks the videos and works out the scores, their retention is
read, the local AI (ai_coach.py) adds its two sentences, and the whole is kept in cache/channel/.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from . import ai_coach, coach, config, retention, video_io, youtube
from .channel import Report, Video


@dataclass
class Analysis:
    days: int                        # the period, 0 = all time
    game: str
    requested: int
    analyzed_on: str                 # "YYYY-MM-DD"
    videos: list[str]                # ids, newest first
    best: list[str]
    weakest: list[str]
    published_from: str              # of the oldest and the newest video, "" without videos
    published_to: str
    metric: str                      # the focus; "" = there was not enough to analyze
    headline: str
    tip: str
    scores: list[coach.Score]
    observation: str = ""
    experiment: str = ""
    problem: str = ""                # why there are no AI sentences
    compared: int = 0                # videos sent to the AI
    curves: int = 0                  # of them, with a retention curve
    since: dict | None = None        # {"date", "metric", "then", "now"}: against the report before
    fetched: str = ""                # Report.fetched of the data it was made from
    analyzed_at: str = ""            # local "YYYY-MM-DDTHH:MM"


def _file() -> Path:
    return config.DATA_DIR / "channel" / "coach.json"


def _load_all() -> dict:
    """The saved reports by "days count game"; {} from a missing, damaged or older file."""
    try:
        reports = json.loads(_file().read_text(encoding="utf-8"))["reports"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return reports if isinstance(reports, dict) else {}


def _key(days: int, game: str, count: int) -> str:
    return f"{days} {count} {game}"


def load(days: int, game: str, count: int) -> Analysis | None:
    """The report saved for this period, game and number of videos, or None."""
    try:
        raw = _load_all()[_key(days, game, count)]
        return Analysis(**{**raw, "scores": [coach.Score(**s) for s in raw["scores"]]})
    except (KeyError, TypeError):
        return None


def _save(analysis: Analysis) -> None:
    reports = _load_all()
    reports[_key(analysis.days, analysis.game, analysis.requested)] = asdict(analysis)
    _file().parent.mkdir(parents=True, exist_ok=True)
    youtube._write_atomic(_file(), json.dumps({"reports": reports}, ensure_ascii=False, indent=1))


def _moved(before: Analysis | None, scores: list[coach.Score]) -> dict | None:
    """Where the score the report before was about stands now."""
    if before is None:
        return None
    then = next((s.value for s in before.scores if s.metric == before.metric), None)
    now = next((s.value for s in scores if s.metric == before.metric), None)
    if then is None or now is None:
        return None
    return {"date": before.analyzed_on, "metric": before.metric, "then": then, "now": now}


def _curves(report: Report, videos: list[Video], get, cancel: video_io.Canceller,
            log: Callable[[str], None], today: date) -> dict[str, retention.Retention]:
    """By video id. Without a sign-in (`get` None), only what was already read today."""
    found = {}
    log("Reading where viewers leave…")
    for video in videos:
        cancel.check()
        try:
            curve = (retention.read(get, video, report.start, report.end, today) if get else
                     retention.cached(video.video_id, report.start, report.end, today))
        except video_io.Cancelled:
            raise
        except Exception as error:  # noqa: BLE001 -- the report stands without it
            log(f"No retention this time: {error}")
            break
        if curve is not None:
            found[video.video_id] = curve
    return found


def run(report: Report, game: str, count: int, get, cancel: video_io.Canceller,
        log: Callable[[str], None] = lambda _m: None, today: date | None = None) -> Analysis:
    """Analyze and save. `get`: youtube.api_get, or None when not signed in. With the same videos and
    scores as the saved report, its sentences are kept and the model is not started."""
    today = today or date.today()
    now = datetime.now().isoformat(timespec="minutes")
    selection = coach.select(report, game, count)
    ids = [v.video_id for v in selection.videos]
    old = load(selection.days, game, count)
    same = (old is not None and bool(old.metric) and old.videos == ids
            and [s.value for s in old.scores] == [s.value for s in selection.scores])
    if same and not old.problem:
        old = replace(old, fetched=report.fetched, analyzed_at=now)
        _save(old)
        return old

    before = None if same else old
    result = Analysis(
        selection.days, game, count, today.isoformat(), ids,
        [v.video_id for v in selection.best], [v.video_id for v in selection.weakest],
        selection.videos[-1].published if ids else "", selection.videos[0].published if ids else "",
        selection.metric, selection.headline, selection.tip, selection.scores,
        since=old.since if same else _moved(before, selection.scores), fetched=report.fetched, analyzed_at=now)

    if selection.metric:
        compared = selection.best + selection.weakest
        curves = _curves(report, compared, get, cancel, log, today)
        previous = None
        moved = _moved(before, selection.scores)
        if moved:
            previous = {"date": moved["date"], "metric": moved["metric"],
                        "then": coach.shown(moved["metric"], moved["then"]),
                        "now": coach.shown(moved["metric"], moved["now"]),
                        "suggested": before.experiment or before.tip}
        try:
            suggestion = ai_coach.suggest(report, selection, curves, previous, cancel, log)
        except ai_coach.Unavailable as error:
            result.problem = str(error)
        else:
            result.observation, result.experiment = suggestion.observation, suggestion.experiment
            result.compared = len(compared)
            result.curves = sum(retention.summary(curves.get(v.video_id), v.length) is not None for v in compared)

    cancel.check()
    _save(result)
    return result

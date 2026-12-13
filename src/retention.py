"""Where viewers stay and leave, one video at a time: no Qt here (channel_tab.py draws it).

The YouTube Analytics audience retention report gives 100 points of a video, over the report's period. A
video with few views, or one YouTube keeps no curve for, comes back empty; that and a refused request
are shown as they are and never stop the report. What was read today is kept in cache/channel/, a
video and period at a time.
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

from . import config, youtube
from .channel import REPORTS_URL, Video, _rows

WINDOW = 5      # points (hundredths of the video) a drop is measured over
_saving = threading.Lock()      # Refresh and a selected video may be read at the same time


@dataclass
class Retention:
    video_id: str = ""
    fetched: str = ""                                    # "YYYY-MM-DD"
    times: list[float] = field(default_factory=list)     # share of the video gone by, 0.01 to 1
    watching: list[float] = field(default_factory=list)  # views of that point / views of the video
    relative: list[float] = field(default_factory=list)  # against videos of similar length, 0 to 1
    sources: dict[str, int] = field(default_factory=dict)       # views by traffic source
    viewers: dict[str, list[float]] = field(default_factory=dict)   # SUBSCRIBED...: [views, average % viewed]
    problem: str = ""                                    # why YouTube did not answer
    start: str = ""                                      # the period asked for, "YYYY-MM-DD"
    end: str = ""


@dataclass
class Summary:
    at_2s: float                 # share still watching, 1.0 = as many as views
    at_end: float
    drop_second: float | None    # where the steepest fall starts
    drop: float                  # how much of the audience it loses
    replay_second: float | None  # the most replayed moment, when one is watched more than once a view
    relative: float | None       # average against similar videos


def _value(retention: Retention, share: float) -> float:
    """The curve at `share` of the video (the nearest point)."""
    index = min(range(len(retention.times)), key=lambda i: abs(retention.times[i] - share))
    return retention.watching[index]


def summary(retention: Retention | None, length: float) -> Summary | None:
    """The curve in a few figures; None without a curve or the video's length."""
    if retention is None or not retention.watching or length <= 0:
        return None
    times, watching = retention.times, retention.watching
    span = min(WINDOW, len(watching) - 1)
    drops = [watching[i] - watching[i + span] for i in range(len(watching) - span)] if span else []
    worst = max(range(len(drops)), key=drops.__getitem__) if drops else None
    drop = drops[worst] if worst is not None else 0.0
    after = range(len(watching) // 10, len(watching))        # the start is always high
    peak = max(after, key=watching.__getitem__, default=None)
    return Summary(at_2s=_value(retention, min(2.0 / length, 1.0)), at_end=watching[-1],
                   drop_second=times[worst] * length if worst is not None and drop > 0 else None,
                   drop=max(drop, 0.0),
                   replay_second=times[peak] * length if peak is not None and watching[peak] > 1.0 else None,
                   relative=sum(retention.relative) / len(retention.relative) if retention.relative else None)


def fetch(get, video: Video, start: date, end: date, today: date | None = None) -> Retention:
    """Ask YouTube about one video from `start` to `end` (`get`: youtube.api_get). A refusal is kept in
    `problem`."""
    today = today or date.today()
    result = Retention(video.video_id, today.isoformat(), start=start.isoformat(), end=end.isoformat())
    query = {"ids": "channel==MINE",        # not before the video was out, and never past `end`
             "startDate": min(max(result.start, video.published), result.end),
             "endDate": result.end, "filters": f"video=={video.video_id}"}

    def ask(dimensions: str, metrics: str) -> list[dict]:
        try:
            return _rows(get(REPORTS_URL, {**query, "dimensions": dimensions, "metrics": metrics}))
        except (youtube.UploadError, youtube.QuotaExceeded) as error:
            result.problem = result.problem or str(error)
            return []

    for row in ask("elapsedVideoTimeRatio", "audienceWatchRatio,relativeRetentionPerformance"):
        result.times.append(float(row.get("elapsedVideoTimeRatio") or 0))
        result.watching.append(float(row.get("audienceWatchRatio") or 0))
        if row.get("relativeRetentionPerformance") is not None:
            result.relative.append(float(row["relativeRetentionPerformance"]))
    result.sources = {r["insightTrafficSourceType"]: int(r.get("views") or 0)
                      for r in ask("insightTrafficSourceType", "views")}
    result.viewers = {r["subscribedStatus"]: [int(r.get("views") or 0), float(r.get("averageViewPercentage") or 0)]
                      for r in ask("subscribedStatus", "views,averageViewPercentage")}
    return result


def _file() -> Path:
    return config.DATA_DIR / "channel" / "retention.json"


def _load_all() -> dict:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _key(video_id: str, start: str, end: str) -> str:
    return f"{video_id} {start} {end}"


def cached(video_id: str, start: date, end: date, today: date | None = None) -> Retention | None:
    """What was read today about the video in this period, or None."""
    try:
        kept = Retention(**_load_all()[_key(video_id, start.isoformat(), end.isoformat())])
    except (KeyError, TypeError):
        return None
    return kept if kept.fetched == (today or date.today()).isoformat() else None


def save(retention: Retention) -> None:
    """Keep what YouTube answered; a refusal is not kept, so it is asked again."""
    if retention.problem:
        return
    with _saving:
        data = {k: v for k, v in _load_all().items()                 # an older day's is never read again
                if isinstance(v, dict) and v.get("fetched") == retention.fetched}
        data[_key(retention.video_id, retention.start, retention.end)] = asdict(retention)
        try:
            _file().parent.mkdir(parents=True, exist_ok=True)
            youtube._write_atomic(_file(), json.dumps(data, ensure_ascii=False))
        except OSError:
            pass


def read(get, video: Video, start: date, end: date, today: date | None = None) -> Retention:
    """The video's retention in the period: what was read today, else asked for now."""
    today = today or date.today()
    kept = cached(video.video_id, start, end, today)
    if kept is not None:
        return kept
    result = fetch(get, video, start, end, today)
    save(result)
    return result

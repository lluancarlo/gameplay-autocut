"""The channel's own reports for the Channel tab (channel_tab.py): no Qt here.

Numbers come from the YouTube Analytics API (reports.query), the videos from the Data API: every video
of the channel is listed, also one with no views in the period. Analytics runs 48-72 hours behind.
Studio's "Stayed to watch" is not in the API: engaged views / views stands in for it, a rough figure of
our own. Retention curves are read apart, a video at a time (retention.py).
"""

from __future__ import annotations

import csv
import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

from . import config, youtube

REPORTS_URL = "https://youtubeanalytics.googleapis.com/v2/reports"
METRICS = ("views", "engagedViews", "estimatedMinutesWatched", "averageViewPercentage", "likes",
           "subscribersGained", "averageViewDuration", "comments", "shares", "subscribersLost")
BASE_METRICS = METRICS[:6]      # asked for alone when YouTube refuses the rest
ALL_TIME = date(2008, 7, 1)     # the period of 0 days starts here: before any channel's first numbers
TOP = 200                       # the most videos one per-video report answers with
SHORT_SECONDS = 180             # without numbers to say so, a video up to this long counts as a Short


@dataclass
class Stats:
    views: int = 0
    engaged: int = 0
    minutes: float = 0.0
    percent: float = 0.0      # average percentage viewed; over 100 when people replay
    likes: int = 0
    subscribers: int = 0      # gained
    duration: float = 0.0     # average view duration, seconds
    comments: int = 0
    shares: int = 0
    lost: int = 0             # subscribers lost

    @property
    def stayed(self) -> float:
        return 100.0 * self.engaged / self.views if self.views else 0.0

    @property
    def likes_per_1000(self) -> float:
        return 1000.0 * self.likes / self.engaged if self.engaged else 0.0

    @property
    def subscribers_per_1000(self) -> float:
        return 1000.0 * self.subscribers / self.engaged if self.engaged else 0.0


@dataclass
class Video(Stats):
    video_id: str = ""
    title: str = ""
    published: str = ""       # "YYYY-MM-DD"; the day it goes public when scheduled
    short: bool = False
    published_at: str = ""    # the same moment as YouTube writes it (UTC)
    length: float = 0.0       # seconds
    privacy: str = ""
    description: str = ""
    live: bool = False        # Analytics had nothing yet: views, likes and comments are the live counts


@dataclass
class Report:
    start: date
    end: date
    totals: Stats             # the whole channel
    shorts: Stats             # its Shorts alone
    videos: list[Video]
    long: Stats | None = None         # its long videos alone
    all_time: bool = False
    basic: bool = False               # YouTube refused the extra numbers (BASE_METRICS only)
    fetched: str = ""                 # when it was read, local "YYYY-MM-DDTHH:MM"; "" = before this was kept

    @property
    def days(self) -> int:
        """The period asked for, 0 = all time."""
        return 0 if self.all_time else (self.end - self.start).days + 1


def period(days: int, today: date | None = None) -> tuple[date, date]:
    """The last `days` full days; 0 is all time."""
    end = (today or date.today()) - timedelta(days=1)
    return (end - timedelta(days=days - 1) if days else ALL_TIME), end


def _rows(response: dict) -> list[dict]:
    names = [c["name"] for c in response.get("columnHeaders", [])]
    return [dict(zip(names, row)) for row in response.get("rows") or []]


def _numbers(row: dict) -> dict:
    return {"views": int(row.get("views") or 0), "engaged": int(row.get("engagedViews") or 0),
            "minutes": float(row.get("estimatedMinutesWatched") or 0),
            "percent": float(row.get("averageViewPercentage") or 0), "likes": int(row.get("likes") or 0),
            "subscribers": int(row.get("subscribersGained") or 0),
            "duration": float(row.get("averageViewDuration") or 0), "comments": int(row.get("comments") or 0),
            "shares": int(row.get("shares") or 0), "lost": int(row.get("subscribersLost") or 0)}


def _of_type(rows: list[dict], kind: str) -> Stats:
    return Stats(**_numbers(next((r for r in rows if r.get("creatorContentType") == kind), {})))


def fetch(creds, days: int, log: Callable[[str], None] = lambda _m: None,
          cancelled: Callable[[], bool] = lambda: False) -> Report:
    """The channel's totals for the last `days` days (0: all time) and every video's numbers in them."""
    if not youtube.can_read_reports(creds):
        raise youtube.NotConnected("The sign-in does not include reports yet: press Reconnect in Settings.")
    get = youtube.api_get(creds, cancelled)

    start, end = period(days)
    query = {"ids": "channel==MINE", "startDate": start.isoformat(), "endDate": end.isoformat()}
    metrics = METRICS

    def ask(params: dict) -> list[dict]:
        nonlocal metrics
        try:
            return _rows(get(REPORTS_URL, {**params, "metrics": ",".join(metrics)}))
        except youtube.UploadError:
            if metrics == BASE_METRICS:
                raise
            metrics = BASE_METRICS
            return ask(params)

    log("Reading the channel totals…")
    rows = ask(query)
    totals = Stats(**_numbers(rows[0] if rows else {}))

    # YouTube refuses "video" and "creatorContentType" as dimensions together (400, "not supported"),
    # so the Shorts are asked for apart. The values are camelCase ("shorts"), whatever the docs say.
    rows = ask({**query, "dimensions": "creatorContentType"})
    shorts, long = _of_type(rows, "shorts"), _of_type(rows, "videoOnDemand")

    log("Reading your videos…")
    _channel, items = youtube.channel_videos(get)
    log("Reading the videos' numbers…")
    numbers, short_ids = _per_video(ask, query, [item["id"] for item in items])

    videos = []
    for item in items:
        video_id, snippet, status = item["id"], item.get("snippet", {}), item.get("status", {})
        privacy = status.get("privacyStatus", "")
        published = str(status.get("publishAt") or snippet.get("publishedAt", ""))
        length = youtube.duration_seconds(item.get("contentDetails", {}).get("duration", ""))
        row = numbers.get(video_id)
        short = video_id in short_ids if row and short_ids is not None else 0 < length <= SHORT_SECONDS
        videos.append(Video(video_id=video_id, title=snippet.get("title") or video_id, published=published[:10],
                            published_at=published, short=short, length=length, privacy=privacy,
                            description=snippet.get("description") or "",
                            **_numbers(row or {})))
        if not videos[-1].views and (not days or published[:10] >= start.isoformat()):
            _live(videos[-1], item.get("statistics", {}))
    videos.sort(key=lambda v: (v.views, v.published_at), reverse=True)
    return Report(start, end, totals, shorts, videos, long, not days, metrics == BASE_METRICS,
                  datetime.now().isoformat(timespec="minutes"))


def _live(video: Video, statistics: dict) -> None:
    """Analytics runs days behind: a video published inside the period, with nothing there yet, takes the
    live counts of the Data API. All of them fall in the period, as the video is younger than it."""
    views = int(statistics.get("viewCount") or 0)
    if views:
        video.views, video.live = views, True
        video.likes, video.comments = int(statistics.get("likeCount") or 0), int(statistics.get("commentCount") or 0)


def _per_video(ask, query: dict, ids: list[str]) -> tuple[dict[str, dict], set[str] | None]:
    """(numbers by video id, the ids that are Shorts or None when YouTube will not say). Up to 200
    videos the channel's top 200 are asked for, which is all of them; a larger channel is asked for by
    id, 200 at a time, and gets the top 200 alone when that is refused."""
    per_video = {**query, "dimensions": "video", "sort": "-views", "maxResults": TOP}
    batches = [""] if len(ids) <= TOP else ["video==" + ",".join(ids[i:i + TOP]) for i in range(0, len(ids), TOP)]
    numbers: dict[str, dict] = {}
    try:
        for only in batches:
            numbers.update((r["video"], r) for r in ask({**per_video, "filters": only} if only else per_video))
    except youtube.UploadError:
        if batches == [""]:
            raise
        batches = [""]
        numbers = {r["video"]: r for r in ask(per_video)}
    short_ids: set[str] = set()
    try:
        for only in batches:
            filters = ";".join(filter(None, (only, "creatorContentType==shorts")))
            short_ids.update(r["video"] for r in ask({**per_video, "filters": filters}))
    except youtube.UploadError:
        return numbers, None
    return numbers, short_ids


def report_file(days: int) -> Path:
    return config.DATA_DIR / "channel" / f"report-{days}.json"


def save_report(report: Report) -> None:
    data = asdict(report)
    data.update(start=report.start.isoformat(), end=report.end.isoformat())
    try:
        report_file(report.days).parent.mkdir(parents=True, exist_ok=True)
        report_file(report.days).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def load_report(days: int) -> Report | None:
    """The report of this period read last time, or None. An older build kept one, of any period."""
    found = _read(report_file(days))
    if found is None:
        found = _read(config.DATA_DIR / "channel" / "report.json")
    return found if found is not None and found.days == days else None


def _read(path: Path) -> Report | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        for gone in ("previous", "last_upload", "scheduled"):      # an older build saved these too
            data.pop(gone, None)
        data.update(start=date.fromisoformat(data["start"]), end=date.fromisoformat(data["end"]),
                    totals=Stats(**data["totals"]), shorts=Stats(**data["shorts"]),
                    long=Stats(**data["long"]) if data.get("long") else None,
                    videos=[Video(**v) for v in data["videos"]])
        return Report(**data)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_csv(path: Path, videos: list[Video]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:      # the BOM is for Excel
        out = csv.writer(fh)
        out.writerow(["Video id", "Title", "Published", "Short", "Views", "Engaged views", "Stayed % (approx)",
                      "Average % viewed", "Minutes watched", "Likes", "Likes per 1000 engaged",
                      "Subscribers gained", "Subscribers per 1000 engaged", "Length (s)", "Average view (s)",
                      "Shares", "Comments", "Subscribers lost", "Live count"])
        for v in videos:
            title = "'" + v.title if v.title.startswith(("=", "+", "-", "@")) else v.title   # not a formula
            out.writerow([v.video_id, title, v.published, "yes" if v.short else "no", v.views, v.engaged,
                          round(v.stayed, 1), round(v.percent, 1), round(v.minutes), v.likes,
                          round(v.likes_per_1000, 1), v.subscribers, round(v.subscribers_per_1000, 2),
                          round(v.length), round(v.duration, 1), v.shares, v.comments, v.lost,
                          "yes" if v.live else "no"])

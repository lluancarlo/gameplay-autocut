"""The channel's own reports for the Channel tab (channel_tab.py): no Qt here.

Numbers come from the YouTube Analytics API (reports.query), titles from the Data API. Analytics runs
48-72 hours behind. Studio's "Stayed to watch" is not in the API: engaged views / views stands in for
it, a rough figure of our own. The per-video report stops at 200 videos, the most viewed ones.
"""

from __future__ import annotations

import csv
import json
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import config, youtube

REPORTS_URL = "https://youtubeanalytics.googleapis.com/v2/reports"
METRICS = ("views", "engagedViews", "estimatedMinutesWatched", "averageViewPercentage", "likes",
           "subscribersGained")


@dataclass
class Stats:
    views: int = 0
    engaged: int = 0
    minutes: float = 0.0
    percent: float = 0.0      # average percentage viewed; over 100 when people replay
    likes: int = 0
    subscribers: int = 0      # gained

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
    published: str = ""       # "YYYY-MM-DD"
    short: bool = False


@dataclass
class Report:
    start: date
    end: date
    totals: Stats             # the whole channel
    shorts: Stats             # its Shorts alone
    videos: list[Video]
    previous: Stats | None = None     # the Shorts of the same number of days before
    last_upload: str | None = None    # "YYYY-MM-DD" of the newest public video, whatever the period
    scheduled: int = 0                # videos waiting for their publish time


def period(days: int, today: date | None = None) -> tuple[date, date]:
    """The last `days` full days."""
    end = (today or date.today()) - timedelta(days=1)
    return end - timedelta(days=days - 1), end


def _rows(response: dict) -> list[dict]:
    names = [c["name"] for c in response.get("columnHeaders", [])]
    return [dict(zip(names, row)) for row in response.get("rows") or []]


def _numbers(row: dict) -> dict:
    return {"views": int(row.get("views") or 0), "engaged": int(row.get("engagedViews") or 0),
            "minutes": float(row.get("estimatedMinutesWatched") or 0),
            "percent": float(row.get("averageViewPercentage") or 0), "likes": int(row.get("likes") or 0),
            "subscribers": int(row.get("subscribersGained") or 0)}


def fetch(creds, days: int, log: Callable[[str], None] = lambda _m: None,
          cancelled: Callable[[], bool] = lambda: False) -> Report:
    """The channel's totals and per-video numbers for the last `days` days."""
    import requests
    from google.auth.exceptions import RefreshError, TransportError
    from google.auth.transport.requests import AuthorizedSession

    from .video_io import Cancelled

    if not youtube.can_read_reports(creds):
        raise youtube.NotConnected("The sign-in does not include reports yet: press Reconnect in Settings.")
    session = AuthorizedSession(creds)

    def get(url: str, params: dict) -> dict:
        if cancelled():
            raise Cancelled("Cancelled")
        try:
            response = session.get(url, params=params, timeout=30)
        except RefreshError as error:
            raise youtube.NotConnected("Google ended the sign-in. Connect again.") from error
        except (requests.RequestException, TransportError) as error:
            raise youtube.UploadError(f"Could not reach YouTube: {error}") from error
        if response.status_code != 200:
            youtube._raise(response)
        return response.json()

    start, end = period(days)
    query = {"ids": "channel==MINE", "startDate": start.isoformat(), "endDate": end.isoformat(),
             "metrics": ",".join(METRICS)}
    log("Reading the channel totals…")
    rows = _rows(get(REPORTS_URL, query))
    totals = Stats(**_numbers(rows[0] if rows else {}))

    # YouTube refuses "video" and "creatorContentType" as dimensions together (400, "not supported"),
    # so the Shorts are asked for apart. The values are camelCase ("shorts"), whatever the docs say.
    rows = _rows(get(REPORTS_URL, {**query, "dimensions": "creatorContentType"}))
    shorts = Stats(**_numbers(next((r for r in rows if r.get("creatorContentType") == "shorts"), {})))

    before = {**query, "startDate": (start - timedelta(days=days)).isoformat(),
              "endDate": (start - timedelta(days=1)).isoformat(), "dimensions": "creatorContentType"}
    rows = _rows(get(REPORTS_URL, before))
    previous = Stats(**_numbers(next((r for r in rows if r.get("creatorContentType") == "shorts"), {})))

    log("Reading the videos…")
    per_video = {**query, "dimensions": "video", "sort": "-views", "maxResults": 200}
    rows = _rows(get(REPORTS_URL, per_video))
    short_ids = {r["video"] for r in _rows(get(REPORTS_URL, {**per_video, "filters": "creatorContentType==shorts"}))}
    videos = [Video(video_id=row["video"], title=row["video"], short=row["video"] in short_ids, **_numbers(row))
              for row in rows]

    log("Reading the titles…")
    by_id = {v.video_id: v for v in videos}
    ids = list(by_id)
    for first in range(0, len(ids), 50):          # videos.list takes 50 ids a call
        found = get(f"{youtube.API_URL}/videos", {"part": "snippet", "id": ",".join(ids[first:first + 50])})
        for item in found.get("items", []):
            video, snippet = by_id.get(item["id"]), item.get("snippet", {})
            if video is not None:
                video.title = snippet.get("title") or video.video_id
                video.published = str(snippet.get("publishedAt", ""))[:10]
    log("Reading the latest uploads…")
    last_upload, scheduled = _uploads(get)
    return Report(start, end, totals, shorts, videos, previous, last_upload, scheduled)


def _uploads(get) -> tuple[str | None, int]:
    """(date of the newest public video, number scheduled), among the 50 latest uploads."""
    found = get(f"{youtube.API_URL}/channels", {"part": "contentDetails", "mine": "true"}).get("items") or [{}]
    playlist = found[0].get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
    if not playlist:
        return None, 0
    listed = get(f"{youtube.API_URL}/playlistItems",
                 {"part": "contentDetails", "playlistId": playlist, "maxResults": 50}).get("items", [])
    ids = [item["contentDetails"]["videoId"] for item in listed]
    if not ids:
        return None, 0
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    public, scheduled = [], 0
    for item in get(f"{youtube.API_URL}/videos", {"part": "snippet,status", "id": ",".join(ids)}).get("items", []):
        status = item.get("status", {})
        if status.get("privacyStatus") == "public":
            public.append(str(item.get("snippet", {}).get("publishedAt", ""))[:10])
        elif status.get("publishAt", "") > now:
            scheduled += 1
    return max(filter(None, public), default=None), scheduled


def _report_file() -> Path:
    return config.DATA_DIR / "channel" / "report.json"


def save_report(report: Report) -> None:
    data = asdict(report)
    data.update(start=report.start.isoformat(), end=report.end.isoformat())
    try:
        _report_file().parent.mkdir(parents=True, exist_ok=True)
        _report_file().write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def load_report() -> Report | None:
    """The report read last time, or None."""
    try:
        data = json.loads(_report_file().read_text(encoding="utf-8"))
        data.update(start=date.fromisoformat(data["start"]), end=date.fromisoformat(data["end"]),
                    totals=Stats(**data["totals"]), shorts=Stats(**data["shorts"]),
                    previous=Stats(**data["previous"]) if data.get("previous") else None,
                    videos=[Video(**v) for v in data["videos"]])
        return Report(**data)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_csv(path: Path, videos: list[Video]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:      # the BOM is for Excel
        out = csv.writer(fh)
        out.writerow(["Video id", "Title", "Published", "Short", "Views", "Engaged views", "Stayed % (approx)",
                      "Average % viewed", "Minutes watched", "Likes", "Likes per 1000 engaged",
                      "Subscribers gained", "Subscribers per 1000 engaged"])
        for v in videos:
            title = "'" + v.title if v.title.startswith(("=", "+", "-", "@")) else v.title   # not a formula
            out.writerow([v.video_id, title, v.published, "yes" if v.short else "no", v.views, v.engaged,
                          round(v.stayed, 1), round(v.percent, 1), round(v.minutes), v.likes,
                          round(v.likes_per_1000, 1), v.subscribers, round(v.subscribers_per_1000, 2)])

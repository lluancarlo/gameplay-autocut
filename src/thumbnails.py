"""The pictures of the channel's videos, for Upload's preview of one with no file on this PC.

Downloaded the first time a video is looked at and kept in cache/channel/thumbnails, one JPEG each;
downloaded again once a month, in case it was changed on YouTube.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from . import config

MAX_AGE = 30 * 24 * 3600          # seconds


def path(video_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", video_id):          # it names a file
        raise ValueError(f"not a video id: {video_id!r}")
    return config.DATA_DIR / "channel" / "thumbnails" / f"{video_id}.jpg"


def stale(video_id: str) -> bool:
    """Not downloaded, or downloaded too long ago."""
    try:
        return time.time() - path(video_id).stat().st_mtime > MAX_AGE
    except OSError:
        return True


def download(video_id: str, url: str = "") -> bool:
    """Fetch and keep the picture. False if it could not be had; an older copy then stays."""
    import requests

    target = path(video_id)
    try:
        response = requests.get(url or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg", timeout=15)
        if response.status_code != 200 or not response.content.startswith(b"\xff\xd8"):
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(".part")
        partial.write_bytes(response.content)
        partial.replace(target)
    except (requests.RequestException, OSError):
        return False
    return True


def remove(video_ids) -> None:
    """Drop the pictures of videos that are gone."""
    for video_id in video_ids:
        try:
            path(video_id).unlink(missing_ok=True)
        except (OSError, ValueError):
            pass

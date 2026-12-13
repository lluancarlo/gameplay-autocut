"""How each uploaded reel was made, by YouTube video id, to compare with its numbers later.

Create notes it in the recording's `_shorts.json`; when Upload posts it, it is copied here, in one file
in cache/channel/, because manifests sit in whatever folder the reels went to.
"""

from __future__ import annotations

import json
from datetime import datetime

from . import config, pipeline, reel_elements, youtube


def path():
    return config.DATA_DIR / "channel" / "history.json"


def made(item: dict, label: str, ai: dict, edits, mode: str, zoom: float) -> dict:
    """One reel's record. `item` is what make_shorts renders, `edits` the reel's ReelEdits or None."""
    start, end = item["start"], item["end"]
    template = reel_elements.reel_template(edits)
    best, segments = pipeline.plan_pieces(item)
    kept = sum(b - a for a, b in segments)
    teaser = 0.0
    if template.teaser:
        t0, t1 = reel_elements.teaser_span(start, end, best, edits)
        teaser = t1 - t0
    return {"at": datetime.now().isoformat(timespec="seconds"), "length_s": round(kept + teaser, 1),
            "teaser_s": round(teaser, 1), "subtitles": template.caption is not None,
            "title_on_screen": template.title is not None, "framing": mode, "zoom": round(zoom, 2),
            "menus_cut_s": round(end - start - kept, 1), "moment": label,
            "ai_score": ai.get("score"), "ai_event": ai.get("event")}


def load() -> dict[str, dict]:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def remember(short: youtube.Short, game: str, source: str, posted_title: str) -> None:
    """Add an uploaded short. Never raises: the upload itself has already happened."""
    if not short.video_id:
        return
    entry = {"title": posted_title, "game": game, "source": source, "start": short.start, "end": short.end,
             "publish_at": short.publish_at, "made": short.made}
    try:
        data = load()
        if not data and path().is_file():           # unreadable: keep it aside rather than write over it
            path().replace(path().with_name("history.json.bad"))
        data[short.video_id] = entry
        path().parent.mkdir(parents=True, exist_ok=True)
        youtube._write_atomic(path(), json.dumps(data, indent=1, ensure_ascii=False))
    except OSError:
        pass


def describe(entry: dict | None) -> str:
    """"17 s · teaser · subtitles", or "" when nothing was noted."""
    how = (entry or {}).get("made")
    if not how:
        return ""
    parts = [f"{how.get('length_s', 0):.0f} s", how.get("moment") or ""]
    parts += [name for key, name in (("teaser_s", "teaser"), ("subtitles", "subtitles"),
                                     ("title_on_screen", "title on screen")) if how.get(key)]
    return " · ".join(p for p in parts if p)

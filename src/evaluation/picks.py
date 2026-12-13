"""Your reels as labels: every clip you make into a reel in the app becomes a rating-3 moment.

The clips you check in Select and the cuts you trim in AI Moments are exactly what the detector and the AI
review should find. Each render writes them into the evaluation set (eval/labels/<id>.json), so a
change to the detector or the AI prompt can be measured against what you actually chose:

    precision@k   how many of the top k were clips you made into reels
    recall        how many of your reels it found at all
    nDCG          whether your reels come first

The whole recording is marked as reviewed, so a highly ranked clip you did not use counts as a miss.
That is the point -- "would you have used it?" -- but it also means a recording where you only made a
few reels sets a low ceiling on precision: compare runs with each other, not with 100 %.

The recording is registered once (split "tune"), found again by its path. A re-render of a clip
(say with a trimmed cut) replaces its earlier label; labels written by hand are never touched.
"""

from __future__ import annotations

from pathlib import Path

from .dataset import EvalSet, default_folder, slug
from .metrics import LABELS, iou

SOURCE = "reel"
METHOD = ("Written by the app: every clip made into a reel is rating 3, with the cut as rendered. The whole "
          "recording counts as reviewed, so clips that were not made into reels count as not picked. Not a "
          "complete labelling (good moments you skipped are missing): compare runs, not absolute numbers.")


def find(es: EvalSet, video: Path) -> str | None:
    """The id this recording is registered under, by its path."""
    target = Path(video).resolve()
    for rec_id, entry in es.entries().items():
        try:
            if es.video(entry).resolve() == target:
                return rec_id
        except OSError:
            continue
    return None


def record(video: Path, game: str, duration: float, clips: list[dict], *, voice_track: int | None = None,
           folder: Path | None = None) -> str:
    """Add the reels just made ({start, end, label, title}) to the recording's labels. Returns its id."""
    es = EvalSet(folder or default_folder())
    rec_id = find(es, video)
    if rec_id is None:
        base = slug(f"{game or 'game'}-{Path(video).stem}")[:48].strip("-")
        rec_id, n = base, 2
        while rec_id in es.entries() or es.labels_file(rec_id).exists():
            rec_id, n = f"{base}-{n}", n + 1
        rec_id = es.add_recording(Path(video), rec_id, game or "game", "tune", duration, voice_track=voice_track,
                                  note="Reels made in the app (labels written by src/evaluation/picks.py).")
    data = es.read_labels(rec_id)
    data.setdefault("annotator", "")
    if not data["annotator"]:
        data["annotator"] = "your reels (app)"
    data["method"] = METHOD
    data["duration"] = round(max(float(data.get("duration") or 0), duration), 2)
    data["reviewed_spans"] = [[0, data["duration"]]]
    moments = data.setdefault("moments", [])
    for clip in clips:
        span = (float(clip["start"]), float(clip["end"]))
        moments[:] = [m for m in moments
                      if m.get("source") != SOURCE or iou((m["start"], m["end"]), span) < 0.3]
        label = clip.get("label")
        moments.append({"start": round(span[0], 2), "end": round(span[1], 2), "rating": 3,
                        "label": label if label in LABELS else None,
                        "note": f"reel: {clip.get('title') or ''}".strip(), "source": SOURCE})
    es.write_labels(rec_id, data)
    return rec_id

"""Where everything about a recording is kept: cache/videos/<name>-<id>/, no Qt here.

    video.json   the recording's path, name, game, when it was last used
    analysis/    what listening and looking found, and the thumbnails
    clips.json   cuts changed in Moments
    reels.json   an older build's teaser, captions and title of each reel (now in each reel's reel.json)
    reels/<id>/  one folder per reel: its recipe, its cut, its preview and the finished reel (cuts.py)
    reels/       also <stem>_titles.txt, and an older build's finished videos until they are moved

The id comes from the file's size and a sample of its content, so a recording that is renamed or moved
keeps its work. There is no index: the folders are the list, and deleting one forgets that recording.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

from . import config

SAMPLE = 1 << 20          # bytes read at the start and at the end of a recording
PENDING = ".remove"       # what to delete at the next start, when it cannot be deleted while in use
_ids: dict[tuple, str] = {}


def videos_dir() -> Path:
    return config.DATA_DIR / "videos"


def video_id(path: Path) -> str:
    path = Path(path)
    try:
        stat = path.stat()
        key = (str(path), stat.st_size, stat.st_mtime_ns)
        if key not in _ids:
            digest = hashlib.sha1(str(stat.st_size).encode())
            with open(path, "rb") as fh:
                digest.update(fh.read(SAMPLE))
                if stat.st_size > SAMPLE:
                    fh.seek(max(SAMPLE, stat.st_size - SAMPLE))
                    digest.update(fh.read(SAMPLE))
            _ids[key] = digest.hexdigest()[:12]
        return _ids[key]
    except OSError:       # gone: all that is left to go by is where it was
        return hashlib.sha1(os.path.abspath(path).lower().encode()).hexdigest()[:12]


def folder(recording: Path) -> Path:
    """The recording's folder (not created here)."""
    key = video_id(recording)
    found = next(iter(videos_dir().glob(f"*-{key}")), None) if videos_dir().is_dir() else None
    if found is not None:
        return found
    name = re.sub(r"[^\w .()-]+", "_", Path(recording).stem).strip(" .")[:40].rstrip(" .") or "video"
    return videos_dir() / f"{name}-{key}"


def reels_dir(recording: Path) -> Path:
    return folder(recording) / "reels"


def info(video_folder: Path) -> dict:
    try:
        data = json.loads((video_folder / "video.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def remember(recording: Path, game: str = "") -> Path:
    """Note that this recording was used now; returns its folder."""
    target = folder(recording)
    target.mkdir(parents=True, exist_ok=True)
    data = info(target)
    data.update(source=str(Path(recording)), name=Path(recording).name, game=game or data.get("game", ""),
                used=datetime.now().isoformat(timespec="microseconds"))
    (target / "video.json").write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    return target


def recordings() -> list[tuple[Path, dict]]:
    """(folder, video.json), the one used last first."""
    if not videos_dir().is_dir():
        return []
    found = [(f, info(f)) for f in videos_dir().iterdir() if f.is_dir()]
    return sorted(((f, d) for f, d in found if d.get("source")), key=lambda p: p[1].get("used", ""), reverse=True)


def reel_folders() -> list[Path]:
    return [f / "reels" for f in videos_dir().iterdir() if (f / "reels").is_dir()] if videos_dir().is_dir() else []


# -- cuts and selections (Moments and Select), keyed by the moment's peak second --------------------------


def load_clips(recording: Path) -> dict[str, dict]:
    try:
        data = json.loads((folder(recording) / "clips.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_clips(recording: Path, clips: dict[str, dict]) -> None:
    path = folder(recording) / "clips.json"
    try:
        if clips:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(clips, indent=1), encoding="utf-8")
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass


# -- deleting ---------------------------------------------------------------------------------------


def remove_later(target: Path) -> None:
    """Delete `target` (a recording's folder, or all of cache/) at the next start, before anything
    opens it: Windows will not delete a video that is playing."""
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.DATA_DIR / PENDING, "a", encoding="utf-8") as fh:
        fh.write(f"{target}\n")


def apply_removals() -> list[Path]:
    """Do what remove_later noted; only inside cache/. Returns what could not be deleted."""
    marker = config.DATA_DIR / PENDING
    try:
        wanted = [Path(line) for line in marker.read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return []
    marker.unlink(missing_ok=True)
    root, left = config.DATA_DIR.resolve(), []
    for target in wanted:
        if target.resolve() != root and root not in target.resolve().parents:
            continue
        for _attempt in range(20):             # the app that asked may still be closing
            shutil.rmtree(target, ignore_errors=True)
            if not target.exists():
                break
            import time

            time.sleep(0.25)
        else:
            left.append(target)
    return left

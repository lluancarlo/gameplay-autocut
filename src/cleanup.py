"""What cache/ no longer needs to keep, and deleting it: no Qt here (storage_panel.py shows it).

Only what can be made again, or is on YouTube for good, is ever chosen: the picture and sound index of a
recording not used for INDEX_DAYS, a finished reel public on YouTube for REEL_DAYS, the analyses an older
build left, and half-downloaded files. Over the size limit for recordings, younger indexes go too, the
oldest first; the reels' folders (their cuts and previews, cuts.py) do not count towards it and are only
deleted by Clear cache or Remove. Cuts, AI reviews, reels not public yet, the video list, the sign-in and
the settings are never touched.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from . import config, library, youtube

INDEX_DAYS = 30
REEL_DAYS = 14
LIMIT_GB = 2                    # for cache/videos, by default; 0 = no limit
INDEX = ("vision-*.npz", "sounds.npz")      # by far the largest of an analysis, and made again from the recording
GB = 1024 ** 3


@dataclass
class Item:
    path: Path
    size: int
    when: datetime              # last used, or the day it went public


def size_of(path: Path) -> int:
    """The bytes of a file, or of everything under a folder."""
    try:
        if path.is_file():
            return path.stat().st_size
        return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    except OSError:
        return 0


def usage() -> list[tuple[str, int]]:
    """(what, bytes) of cache/, the parts adding up to the whole."""
    root = config.DATA_DIR
    reels = reels_size()
    parts = [("AI models", size_of(root / "models") + size_of(root / "cuda")),
             ("recordings", max(size_of(library.videos_dir()) - reels, 0)),
             ("reels", reels),
             ("older version", size_of(root / "old-analysis"))]
    return parts + [("other", max(size_of(root) - sum(size for _name, size in parts), 0))]


def reels_size() -> int:
    """The bytes of every recording's reels/ folder: their cuts, previews and finished reels."""
    return sum(size_of(folder) for folder in library.reel_folders())


def _time(stamp: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(stamp) if stamp else None
    except ValueError:
        return None


def _used(folder: Path) -> datetime:
    return _time(library.info(folder).get("used")) or datetime.fromtimestamp(folder.stat().st_mtime)


def _indexes(skip: set[Path]) -> list[Item]:
    """The index files of every recording, the longest unused first."""
    found = []
    if library.videos_dir().is_dir():
        for folder in library.videos_dir().iterdir():
            if not folder.is_dir() or folder.resolve() in skip:
                continue
            used = _used(folder)
            found += [Item(f, f.stat().st_size, used)
                      for name in INDEX for f in (folder / "analysis").rglob(name)]
    return sorted(found, key=lambda item: item.when)


def _public_reels(now: datetime, skip: set[Path]) -> list[Item]:
    """Reels YouTube has said are public for REEL_DAYS. A file rendered again after its upload stays: that
    one was never sent."""
    videos = youtube.VideoList.load()
    root = library.videos_dir().resolve()
    due: dict[Path, datetime] = {}
    keep: set[Path] = set()
    for short in videos.shorts:
        file = videos.file(short)
        if file is None or not file.is_file():
            continue
        file = file.resolve()
        public, sent = _time(short.publish_at or short.uploaded_at), _time(short.uploaded_at)
        # a reel's 4_final in its own folder (reels/<id>/), or an older build's, straight in reels/
        reels = file.parent.parent if file.parent.parent.name == "reels" else file.parent
        ours = reels.name == "reels" and reels.parent.parent == root and reels.parent not in skip
        if (ours and short.uploaded and not short.removed and short.privacy == "public" and public and sent
                and public <= now - timedelta(days=REEL_DAYS)
                and datetime.fromtimestamp(file.stat().st_mtime) <= sent + timedelta(minutes=1)):
            due[file] = public
        else:
            keep.add(file)
    return [Item(f, f.stat().st_size, when) for f, when in due.items() if f not in keep]


def plan(limit_gb: int = LIMIT_GB, open_folders: list[Path] = (), now: datetime | None = None) -> list[Item]:
    """What would be deleted now. `open_folders`: recordings in use, left alone."""
    now = now or datetime.now()
    skip = {Path(f).resolve() for f in open_folders}
    indexes = _indexes(skip)
    old = [i for i in indexes if i.when <= now - timedelta(days=INDEX_DAYS)]
    chosen = old + _public_reels(now, skip)

    if limit_gb:
        over = size_of(library.videos_dir()) - reels_size() - sum(i.size for i in chosen) - limit_gb * GB
        for item in indexes[len(old):]:
            # not what was used today, nor what could not be made again
            source = library.info(_recording(item.path)).get("source", "")
            if over <= 0:
                break
            if item.when <= now - timedelta(days=1) and source and Path(source).is_file():
                chosen.append(item)
                over -= item.size

    older = config.DATA_DIR / "old-analysis"
    if older.is_dir():
        chosen += [Item(f, f.stat().st_size, now) for f in older.rglob("*") if f.is_file()]
    stale = (now - timedelta(days=1)).timestamp()
    chosen += [Item(f, f.stat().st_size, now) for f in (config.DATA_DIR / "models").rglob("*.part")
               if f.stat().st_mtime < stale]
    return chosen


def _recording(path: Path) -> Path:
    """The recording's folder a file of cache/videos is in."""
    root = library.videos_dir()
    return root / path.relative_to(root).parts[0]


def delete(items: list[Item]) -> int:
    """Delete them; returns the bytes freed. A file in use stays for next time. Nothing outside cache/."""
    root = config.DATA_DIR.resolve()
    freed = 0
    for item in items:
        if root not in item.path.resolve().parents:
            continue
        try:
            item.path.unlink()
            freed += item.size
        except OSError:
            continue
    older = config.DATA_DIR / "old-analysis"
    if older.is_dir():                                  # its empty folders
        for folder in sorted(older.rglob("*"), reverse=True) + [older]:
            try:
                folder.rmdir()
            except OSError:
                pass
    return freed


def human(size: int) -> str:
    if size >= GB:
        return f"{size / GB:.1f} GB"
    return f"{size / 1024 ** 2:.0f} MB"

"""Once: move what earlier builds wrote (GameplayAutoCut-data/, the .ini, reels in Videos, _reels.json
beside recordings) into cache/. No Qt here; gui.run asks first.

Files outside the app's folder are copied, checked, and only then deleted.
"""

from __future__ import annotations

import filecmp
import json
import shutil
from pathlib import Path

from . import config, library, reel_elements, youtube


def old_data() -> Path:
    return config._home() / f"{config.FILE_NAME}-data"


def needed() -> bool:
    return old_data().is_dir()


def _ini(key: str) -> str:
    from PySide6.QtCore import QSettings

    path = config._home() / f"{config.FILE_NAME}.ini"
    return str(QSettings(str(path), QSettings.Format.IniFormat).value(key) or "") if path.is_file() else ""


def _read(path: Path) -> dict:
    """A reel list of an older build."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not a reel list")
    return data


def reel_lists(output: Path) -> list[Path]:
    folders = [output, Path(_ini("youtube/manifest")).parent if _ini("youtube/manifest") else output]
    return sorted({p for f in folders if f.is_dir() for p in f.glob(f"*{youtube.MANIFEST_SUFFIX}")})


def _source_folders(output: Path) -> list[Path]:
    folders = [Path(_ini("app/source_dir"))] if _ini("app/source_dir") else []
    for path in reel_lists(output):
        try:
            folders.append(Path(_read(path).get("source", "")).parent)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    folders += [f / "done" for f in folders]
    return [f for f in dict.fromkeys(folders) if f.is_dir() and f != Path(".")]


def _find(source: str, folders: list[Path]) -> Path:
    """The recording, also when it was moved to another of the known folders."""
    path = Path(source)
    return path if path.is_file() else next((f / path.name for f in folders if (f / path.name).is_file()), path)


def _move(source: Path, target: Path) -> None:
    """Copy, compare, then delete the original."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        part = target.with_name(target.name + ".part")
        shutil.copy2(source, part)
        part.replace(target)
    if not filecmp.cmp(source, target, shallow=False):
        raise OSError(f"{target} differs from {source}: the original was kept")
    source.unlink()


def _merge(source: Path, target: Path) -> None:
    """Rename `source` to `target`; into an existing folder, item by item. Nothing is overwritten."""
    if not target.exists():
        source.rename(target)
    elif source.is_dir() and target.is_dir():
        for child in list(source.iterdir()):
            _merge(child, target / child.name)
        source.rmdir()
    else:
        raise OSError(f"{target} already exists: the old one was kept")


def output_folder(default: Path) -> Path:
    """Where the older build put the reels."""
    return Path(_ini("app/dest")) if _ini("app/dest") else default


def run(output: Path, log=lambda _line: None) -> list[str]:
    """Returns what could not be moved. `output`: the folder reels went to."""
    problems: list[str] = []
    cache, old = config.DATA_DIR, old_data()
    cache.mkdir(parents=True, exist_ok=True)
    folders, lists = _source_folders(output), reel_lists(output)

    # -- the reels and their lists
    for path in lists:
        try:
            data = _read(path)
            source = _find(data.get("source") or path.name[:-len(youtube.MANIFEST_SUFFIX)], folders)
            target = library.remember(source, data.get("game", "")) / "reels"
            log(f"Moving the reels of {source.name}")
            for short in data.get("shorts", []):
                file = path.parent / short.get("file", "")
                if file.is_file():
                    _move(file, target / file.name)
                    short["file"] = file.name
            titles = path.with_name(path.name[:-len(youtube.MANIFEST_SUFFIX)] + "_titles.txt")
            if titles.is_file():
                _move(titles, target / titles.name)
            target.mkdir(parents=True, exist_ok=True)
            youtube._write_atomic(target / path.name, json.dumps(data, indent=2, ensure_ascii=False))
            path.unlink()
        except (OSError, ValueError, TypeError, AttributeError) as error:
            problems.append(f"{path}: {error}")

    # -- the reel settings beside the recordings
    for folder in folders:
        for sidecar in folder.glob("*_reels.json"):
            stem = sidecar.name[:-len("_reels.json")]
            video = next((p for p in folder.glob(f"{stem.replace('[', '[[]')}.*")
                          if p.suffix.lower() in (".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".ts", ".flv")), None)
            if video is None:
                continue
            try:
                target = reel_elements.sidecar(video)
                library.remember(video)
                _move(sidecar, target)
            except OSError as error:
                problems.append(f"{sidecar}: {error}")

    # -- the app's own folder: renames on the same drive, nothing is copied or deleted
    shutil.rmtree(old / "captions", ignore_errors=True)          # remade at every render
    names = {"youtube": "account", "cache": "old-analysis"}
    for source in list(old.iterdir()):
        try:
            _merge(source, cache / names.get(source.name, source.name))
        except OSError as error:
            problems.append(f"{source}: {error}")
    for name in ("history.json", "coach.json"):
        source = cache / "account" / name
        if source.is_file():
            (cache / "channel").mkdir(exist_ok=True)
            source.replace(cache / "channel" / name)

    # -- the preferences
    ini = config._home() / f"{config.FILE_NAME}.ini"
    if ini.is_file():
        from PySide6.QtCore import QSettings

        ini.replace(cache / "settings.ini")
        settings = QSettings(str(cache / "settings.ini"), QSettings.Format.IniFormat)
        settings.remove("app/dest")
        settings.remove("youtube/manifest")
        settings.sync()

    try:
        old.rmdir()                                  # only when empty: otherwise it is tried again
    except OSError:
        pass
    return problems

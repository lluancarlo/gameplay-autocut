"""The games Gameplay AutoCut knows: one "game pack" per game (config/games.json says how they work).

A pack is a folder, config/games/<id>/ (built in) or <DATA_DIR>/games/<id>/ (the user's own), with a
game.json of settings only -- no code -- and optional data files beside it (menus.npz, events.json/.npz).
A user pack with a built-in pack's id is merged over it, so it only needs what it changes. "other" is
the generic pack: an id with no pack of its own gets it.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import config

BUILTIN_DIR = config.CONFIG_DIR / "games"
USER_DIR = config.DATA_DIR / "games"
GENERIC = "other"
# Merge exceptions, matched on the end of a key path: these dicts are replaced whole, not key by key.
WHOLE = {("ocr", "lexicon")}


@dataclass(frozen=True)
class Game:
    id: str
    name: str            # shown in the window
    judge_name: str      # what the AI review is told the game is
    menus: str | None    # the id whose menu detector (menus.npz in its pack) to use, or None
    webcam: tuple[float, float, float, float] | None = None   # facecam overlay [x, y, w, h], 0..1, or None
    pack: dict = field(default_factory=dict, compare=False, repr=False)   # the merged game.json
    folder: Path | None = field(default=None, compare=False)              # where its files are looked up first


def merge(base: dict, over: dict, path: tuple = ()) -> dict:
    """`over` merged into a copy of `base`: dicts key by key, everything else (lists, values) replaced,
    and the dicts in WHOLE replaced whole."""
    out = copy.deepcopy(base)
    for key, value in over.items():
        here = path + (key,)
        if isinstance(value, dict) and isinstance(out.get(key), dict) and here[-2:] not in WHOLE:
            out[key] = merge(out[key], value, here)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _read(folder: Path) -> dict | None:
    """game.json in `folder`, or None when it is missing or not valid JSON (a broken pack is skipped)."""
    try:
        data = json.loads((folder / "game.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


@lru_cache(maxsize=None)
def _packs(builtin: Path, user: Path) -> dict[str, tuple[dict, tuple[Path, ...]]]:
    """id -> (merged game.json, folders to look for its files in, the user's first)."""
    out: dict[str, tuple[dict, tuple[Path, ...]]] = {}
    for root in (builtin, user):
        if not root.is_dir():
            continue
        for folder in sorted(p for p in root.iterdir() if p.is_dir()):
            data = _read(folder)
            if data is None:
                continue
            base, folders = out.get(folder.name, ({}, ()))
            out[folder.name] = (merge(base, data), (folder, *folders))
    return out


# When no pack loads at all (a broken install): the generic game, so the game list is never empty.
FALLBACK = {GENERIC: ({"name": "Other game", "judge_name": "video game"}, ())}


def _all() -> dict[str, tuple[dict, tuple[Path, ...]]]:
    return _packs(BUILTIN_DIR, USER_DIR) or FALLBACK


def reload() -> None:
    """Read the packs again (after one was added or edited while the app runs)."""
    _packs.cache_clear()


def default_id() -> str:
    """config/games.json's default when that pack exists; else "other"; else the first pack."""
    packs = _all()
    try:
        wanted = config.load("games").get("default")
    except (OSError, ValueError, AttributeError):
        wanted = None
    if wanted in packs:
        return wanted
    return GENERIC if GENERIC in packs else sorted(packs)[0]


def _game(game_id: str, pack: dict, folders: tuple[Path, ...]) -> Game:
    name = str(pack.get("name") or game_id)
    menus = game_id if pack.get("menus", True) is not False and _find(folders, "menus.npz") else None
    return Game(game_id, name, str(pack.get("judge_name") or name), menus, _rect(pack.get("webcam")), pack,
                folders[0] if folders else None)


def _rect(value) -> tuple[float, float, float, float] | None:
    """[x, y, w, h] as floats; None for none, or for one that is not four numbers (a pack typo)."""
    try:
        rect = tuple(float(x) for x in value) if value else None
    except (TypeError, ValueError):
        return None
    return rect if rect is None or len(rect) == 4 else None


def _find(folders: tuple[Path, ...], name: str) -> Path | None:
    return next((f / name for f in folders if (f / name).is_file()), None)


def all_games() -> list[Game]:
    """Every pack: the default game first, "other" last, the rest by name."""
    default = default_id()
    games = [_game(key, pack, folders) for key, (pack, folders) in _all().items()]
    return sorted(games, key=lambda g: (g.id != default, g.id == GENERIC, g.name.lower()))


def get(game_id: str | None) -> Game:
    """The game with this id; the default game for None; "other" for an id with no pack
    (never another game's detector)."""
    packs = _all()
    key = game_id or default_id()
    if key not in packs:
        key = GENERIC if GENERIC in packs else default_id()
    return _game(key, *packs[key])


def pack_file(game_id: str | None, name: str) -> Path | None:
    """A data file of the game's pack (e.g. "menus.npz", "events.npz"): the user's pack first, then the
    built-in one; None when neither has it."""
    game = get(game_id)
    return _find(_all().get(game.id, ({}, ()))[1], name)


def setting(game_id: str | None, key: str, default=None):
    """One top-level value of the game's pack (e.g. "game_language", "rules"), or `default`."""
    value = get(game_id).pack.get(key)
    return default if value is None else value


def rules(game_id: str | None, kind: str) -> list[dict]:
    """The pack's rules of one type ("start_on", "relabel_on")."""
    return [dict(r) for r in setting(game_id, "rules", []) if isinstance(r, dict) and r.get("type") == kind]


def moments_config(game_id: str | None) -> dict:
    """config/moments.json with the game's pack merged over it (see merge), as the engine uses it.

    The old per-game sections ("games" at the top and in "ocr") are dropped: packs replace them. The pack's
    game_language becomes voice.game_language."""
    base = copy.deepcopy(config.load("moments"))
    base.pop("games", None)
    if isinstance(base.get("ocr"), dict):
        base["ocr"].pop("games", None)
    pack = get(game_id).pack
    over = pack.get("moments")
    cfg = merge(base, over if isinstance(over, dict) else {})      # a pack's "moments" that is not a dict is ignored
    language = pack.get("game_language")
    if language and isinstance(cfg.get("voice"), dict):
        cfg["voice"]["game_language"] = language
    return cfg

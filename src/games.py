"""The games Gameplay AutoCut knows (config/games.json): what each one is called and what it supports."""

from __future__ import annotations

from dataclasses import dataclass

from . import config


@dataclass(frozen=True)
class Game:
    id: str
    name: str            # shown in the window
    judge_name: str      # what the AI review is told the game is
    menus: str | None    # menu detector id (config/menus/<id>.npz), or None
    webcam: tuple[float, float, float, float] | None = None   # facecam overlay [x, y, w, h], 0..1, or None


def _data() -> dict:
    return config.load("games")


def default_id() -> str:
    return _data()["default"]


def all_games() -> list[Game]:
    return [Game(key, v["name"], v.get("judge_name", v["name"]), v.get("menus"), _rect(v.get("webcam")))
            for key, v in _data()["games"].items()]


def _rect(value) -> tuple[float, float, float, float] | None:
    return tuple(float(x) for x in value) if value else None


def get(game_id: str | None) -> Game:
    """The game with this id; the default game for None; "other" for an id this build does not know
    (never another game's detector)."""
    games = {g.id: g for g in all_games()}
    if not game_id:
        return games[default_id()]
    return games.get(game_id) or games.get("other") or Game(game_id, game_id, "video game", None)

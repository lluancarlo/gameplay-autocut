"""What a reel shows besides the clip: Caption, Title and Teaser.

Everything is per reel (one cut of a recording), kept in ReelEdits in a sidecar file
beside the recording (<stem>_reels.json): which elements the reel has (its Template),
their styles, the teaser span and transition, the title text.
A reel with no Template of its own starts from the game's legacy Template, which lives
in the app's Prefs (one JSON value) and is no longer written by the panel.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from . import config

CANVAS_W, CANVAS_H = 1080, 1920
TEASER_DEFAULT_S = 1.5       # the automatic teaser: the best moment +- 0.75 s


@dataclass(frozen=True)
class TextStyle:
    """x, y: the CENTRE of the text box on the 1080x1920 canvas. size and border in canvas pixels."""
    x: int
    y: int
    size: int
    color: str = "#ffffff"
    border: int = 6
    border_color: str = "#000000"
    font: str = "Arial Black"


CAPTION_DEFAULT = TextStyle(x=540, y=1620, size=76)
TITLE_DEFAULT = TextStyle(x=540, y=150, size=64)


@dataclass
class Template:
    caption: TextStyle | None = None     # None = the element is not added
    title: TextStyle | None = None
    teaser: bool = False


@dataclass
class ReelEdits:
    teaser: tuple[float, float] | None = None    # (start, stop) in recording seconds; None = automatic
    title: str | None = None                     # None = the reel's own title
    transition: str | None = None                # teaser -> clip: "cut" = dry cut; None = fade (the default)
    fade_s: float | None = None                  # seconds of that fade; None = shorts.json teaser.fade_s
    template: Template | None = None             # this reel's own elements; None = the game's legacy template


def reel_template(edits: ReelEdits | None, legacy: Template) -> Template:
    """The elements of one reel: its own when it has them, else the game's legacy template."""
    return edits.template if edits is not None and edits.template is not None else legacy


# --------------------------------------------------------------------------- template (per game, in Prefs)

OVERLAYS = ("captions", "title", "none")     # the older shorts/overlay pref, still read to migrate


def overlay_of(value, captions_flag=True) -> str:
    """The older overlay choice; an unset value follows the even older Captions checkbox."""
    value = str(value or "").strip().lower()
    if value in OVERLAYS:
        return value
    return "captions" if captions_flag else "none"


PREF_KEY = "reels/templates"     # JSON: {game id: {"caption": {...}|null, "title": {...}|null, "teaser": bool}}


def _slot(prefs) -> dict:
    """The saved templates of every game (steps.Prefs registers the pref)."""
    try:
        data = json.loads(prefs.get(PREF_KEY) or "{}")
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def _style_of(data) -> TextStyle | None:
    if not isinstance(data, dict):
        return None
    try:
        return TextStyle(**data)
    except TypeError:
        return None


def load_template(prefs, game_id) -> Template:
    """The game's saved template; with none saved, one made from the older shorts/overlay and shorts/teaser."""
    saved = _slot(prefs).get(game_id or "")
    if isinstance(saved, dict):
        return Template(_style_of(saved.get("caption")), _style_of(saved.get("title")), bool(saved.get("teaser")))
    overlay = prefs.get("shorts/overlay")
    return Template(CAPTION_DEFAULT if overlay == "captions" else None,
                    TITLE_DEFAULT if overlay == "title" else None,
                    bool(prefs.get("shorts/teaser")))


def save_template(prefs, game_id, template: Template) -> None:
    data = _slot(prefs)
    data[game_id or ""] = {"caption": asdict(template.caption) if template.caption else None,
                           "title": asdict(template.title) if template.title else None,
                           "teaser": bool(template.teaser)}
    prefs.set(PREF_KEY, json.dumps(data))


# --------------------------------------------------------------------------- edits (per reel, sidecar file)


def key(start: float, end: float) -> str:
    return f"{start:.2f}-{end:.2f}"


def sidecar(recording: Path) -> Path:
    return recording.with_name(recording.stem + "_reels.json")


def load_edits(recording: Path) -> dict[str, ReelEdits]:
    try:
        raw = json.loads(sidecar(recording).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    edits = {}
    for k, v in (raw.items() if isinstance(raw, dict) else []):
        try:
            span = v.get("teaser")
            fade = v.get("fade_s")
            els = v.get("elements")
            own = Template(_style_of(els.get("caption")), _style_of(els.get("title")), bool(els.get("teaser"))) \
                if isinstance(els, dict) else None
            edits[k] = ReelEdits(None if span is None else (float(span[0]), float(span[1])), v.get("title"),
                                 "cut" if v.get("transition") == "cut" else None, None if fade is None else float(fade),
                                 own)
        except (AttributeError, TypeError, ValueError, IndexError):
            continue
    return edits


def is_blank(e: ReelEdits) -> bool:
    return (e.teaser is None and e.title is None and e.transition is None and e.fade_s is None
            and e.template is None)


def save_edits(recording: Path, edits: dict[str, ReelEdits]) -> None:
    """Writes the sidecar; edits that say nothing are left out, and no edits at all means no file."""
    data = {k: {"teaser": list(e.teaser) if e.teaser else None, "title": e.title,
                **({"transition": e.transition} if e.transition else {}),
                **({"fade_s": e.fade_s} if e.fade_s is not None else {}),
                **({"elements": {"caption": asdict(e.template.caption) if e.template.caption else None,
                                 "title": asdict(e.template.title) if e.template.title else None,
                                 "teaser": bool(e.template.teaser)}} if e.template is not None else {})}
            for k, e in edits.items() if not is_blank(e)}
    path = sidecar(recording)
    if data:
        path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


# --------------------------------------------------------------------------- teaser span


def teaser_limits() -> tuple[float, float]:
    cfg = config.load("shorts").get("teaser", {})
    return float(cfg.get("min_s", 0.5)), float(cfg.get("max_s", 8.0))


def default_fade() -> float:
    """Seconds of the teaser -> clip fade when a reel does not say (shorts.json teaser.fade_s)."""
    return max(0.0, float(config.load("shorts").get("teaser", {}).get("fade_s", 0.4)))


def teaser_fade(edits: ReelEdits | None) -> float:
    """Seconds of fade at the teaser -> clip boundary of a reel: 0 for a dry cut."""
    if edits is not None and edits.transition == "cut":
        return 0.0
    return default_fade() if edits is None or edits.fade_s is None else max(0.0, edits.fade_s)


def teaser_span(item_start: float, item_end: float, auto_best_at: float, edits: ReelEdits | None) -> tuple[float, float]:
    """(start, stop) of the teaser in recording seconds: the edit when there is one, else the best moment
    +- 0.75 s; kept inside the cut and between the minimum and maximum length."""
    low, high = teaser_limits()
    if edits is not None and edits.teaser is not None:
        t0, t1 = edits.teaser
    else:
        half = TEASER_DEFAULT_S / 2
        best = min(max(auto_best_at, item_start + half), item_end - half)    # a whole 1.5 s, even at the cut's edge
        t0, t1 = best - half, best + half
    t0 = min(max(t0, item_start), item_end)
    t1 = min(max(t1, t0), item_end)
    length = min(max(t1 - t0, low), high, item_end - item_start)
    t1 = t0 + length
    if t1 > item_end:
        t0, t1 = item_end - length, item_end
    return t0, t1

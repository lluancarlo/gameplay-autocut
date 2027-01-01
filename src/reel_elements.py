"""What a reel shows besides the clip: Caption, Title and Teaser.

Everything is per reel (one cut of a recording), kept in ReelEdits in a sidecar file
beside the recording (<stem>_reels.json): which elements the reel has (its Template),
their styles, the teaser span and transition, the title text.
A reel with no Template of its own has no elements. The per-game templates an older
build saved in Prefs only give the look a newly added caption or title starts with.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from . import config, library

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
TITLE_DEFAULT = TextStyle(x=540, y=300, size=64, border=3)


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
    template: Template | None = None             # this reel's own elements; None = none added


def reel_template(edits: ReelEdits | None) -> Template:
    """The elements of one reel: the ones the user gave it, else none."""
    return edits.template if edits is not None and edits.template is not None else Template()


# --------------------------------------------------------------------------- styles


def _style_of(data) -> TextStyle | None:
    if not isinstance(data, dict):
        return None
    try:
        return TextStyle(**data)
    except TypeError:
        return None


def game_styles(prefs, game_id) -> dict[str, TextStyle]:
    """The look a newly added "caption" and "title" start with: the one an older build saved for the game
    (the "reels/templates" pref, JSON by game id), else the default. It never adds an element."""
    try:
        saved = json.loads(prefs.get("reels/templates") or "{}").get(game_id or "")
    except (ValueError, AttributeError):
        saved = None
    saved = saved if isinstance(saved, dict) else {}
    return {kind: _style_of(saved.get(kind)) or default
            for kind, default in (("caption", CAPTION_DEFAULT), ("title", TITLE_DEFAULT))}


# --------------------------------------------------------------------------- edits (per reel, sidecar file)


def key(start: float, end: float) -> str:
    return f"{start:.2f}-{end:.2f}"


def sidecar(recording: Path) -> Path:
    return library.folder(recording) / "reels.json"


def edits_from(v) -> ReelEdits:
    """One reel's edits from what edits_data wrote. Raises on data that is not that."""
    span = v.get("teaser")
    fade = v.get("fade_s")
    els = v.get("elements")
    own = Template(_style_of(els.get("caption")), _style_of(els.get("title")), bool(els.get("teaser"))) \
        if isinstance(els, dict) else None
    return ReelEdits(None if span is None else (float(span[0]), float(span[1])), v.get("title"),
                     "cut" if v.get("transition") == "cut" else None, None if fade is None else float(fade), own)


def edits_data(e: ReelEdits) -> dict:
    """One reel's edits as JSON data."""
    return {"teaser": list(e.teaser) if e.teaser else None, "title": e.title,
            **({"transition": e.transition} if e.transition else {}),
            **({"fade_s": e.fade_s} if e.fade_s is not None else {}),
            **({"elements": {"caption": asdict(e.template.caption) if e.template.caption else None,
                             "title": asdict(e.template.title) if e.template.title else None,
                             "teaser": bool(e.template.teaser)}} if e.template is not None else {})}


def load_edits(recording: Path) -> dict[str, ReelEdits]:
    """An older build's edits of every reel of a recording (reels.json), keyed key(start, end). Reels now
    keep theirs in their own folder (cuts.py); this only seeds a new one and moves old reels."""
    try:
        raw = json.loads(sidecar(recording).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    edits = {}
    for k, v in (raw.items() if isinstance(raw, dict) else []):
        try:
            edits[k] = edits_from(v)
        except (AttributeError, TypeError, ValueError, IndexError):
            continue
    return edits


def is_blank(e: ReelEdits) -> bool:
    return (e.teaser is None and e.title is None and e.transition is None and e.fade_s is None
            and e.template is None)


def save_edits(recording: Path, edits: dict[str, ReelEdits]) -> None:
    """Writes the sidecar; edits that say nothing are left out, and no edits at all means no file."""
    data = {k: edits_data(e) for k, e in edits.items() if not is_blank(e)}
    path = sidecar(recording)
    if data:
        path.parent.mkdir(parents=True, exist_ok=True)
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

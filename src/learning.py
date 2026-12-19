"""What works on this channel: the shorts' YouTube results held against what was in each clip. No Qt here.

At render each reel gets a fingerprint (`fingerprint`): how strong every curve of the analysis was inside
the clip, its label, the AI's score and event, its length and how soon the action starts. Upload carries it
on the short (youtube.Short.moment). After each Channel > Report Refresh `update` compares the mature shorts
(public a week, some views) with each other:

* success of a short = the mean of its z-scores against the channel's median (stayed, viewed, likes,
  subscribers and shares per 1,000, views);
* per curve: the clips where it was strongest against the rest -> a weight multiplier, kept within bounds
  and shrunk while there are few shorts;
* per kind of moment and per length: a few score points and one line for the AI review.

Per game once that game has enough shorts, else channel-wide; nothing changes before that. The analysis
asks `weights`, `bonus` and `note`, which are neutral when learning is off or knows nothing yet. Every
number is in config/learning.json; what was learned is in cache/learning.json.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

from . import config

ALL = "*"           # the channel-wide model
VERSION = 1         # of the fingerprint


def settings() -> dict:
    return config.load("learning")


def path() -> Path:
    return config.DATA_DIR / "learning.json"


# --------------------------------------------------------------------------- the fingerprint


def fingerprint(analysis, start: float, end: float, label: str = "", ai: dict | None = None,
                kept: float | None = None) -> dict:
    """What was in the clip [start, end) of `analysis` (an engine Analysis): small and JSON-safe.

    Every curve of analysis.signals (seconds of the recording) gives [mean, max] inside the clip, whatever
    curves the analysis had. `kept`: the short's seconds once menus are cut (default end - start)."""
    cfg = settings()
    ai = ai or {}
    first, last = max(int(start), 0), max(int(math.ceil(end)), int(start) + 1)
    menus = getattr(analysis, "menus", None) or []
    # The seconds the short shows: a menu cut out of it counts for nothing.
    seconds = np.array([t for t in range(first, last) if not any(a <= t + 0.5 < b for a, b in menus)], dtype=int)
    found: dict[str, list[float]] = {}
    for name, curve in (getattr(analysis, "signals", None) or {}).items():
        if name in cfg["skip_signals"] or curve is None:
            continue
        values = np.asarray(curve, dtype=float)
        inside = values[seconds[seconds < len(values)]]
        inside = inside[np.isfinite(inside)]
        if inside.size:
            found[name] = [round(float(inside.mean()), 3), round(float(inside.max()), 3)]
    whole = getattr(analysis, "curve", None)
    whole = np.asarray(whole if whole is not None else [], dtype=float)
    over = np.flatnonzero(whole[seconds[seconds < len(whole)]] >= cfg["first_action_level"])
    length = float(kept if kept is not None else end - start)
    voice = getattr(analysis, "voice", None) or {}
    moment = {"v": VERSION, "game": str(getattr(analysis, "game", "") or ""), "label": str(label or ""),
              "length": round(length, 2),
              "first_action": round(max(float(over[0]) + first - start, 0.0), 2) if over.size else round(length, 2),
              "has_mic": voice.get("mode") in ("track", "mixed"), "signals": found}
    for key, field in (("ai_score", "score"), ("ai_event", "event"), ("hook", "hook")):
        value = ai.get(field)
        if value not in (None, ""):
            moment[key] = value if isinstance(value, str) else round(float(value), 2)
    return moment


def event_of(moment: dict) -> str:
    """The kind of moment a fingerprint is: the AI's event, else the detector's label."""
    return str(moment.get("ai_event") or moment.get("label") or "").strip().lower()


# --------------------------------------------------------------------------- success


def _metric(video, name: str) -> float:
    if name == "shares_per_1000":
        return 1000.0 * video.shares / video.engaged if video.engaged else 0.0
    if name == "log_views":
        return math.log10(1 + video.views)
    return float(getattr(video, name))


def _day(video) -> date | None:
    try:
        return date.fromisoformat((video.published_at or video.published)[:10])
    except (TypeError, ValueError):
        return None


def _public_shorts(videos) -> list:
    """Newest first, with Analytics' numbers (a live count is not enough)."""
    found = [v for v in videos if v.short and v.privacy in ("public", "") and not v.live and v.views > 0]
    return sorted(found, key=lambda v: v.published_at or v.published, reverse=True)


def success(videos, baseline, metrics: list[str]) -> np.ndarray:
    """Each video's mean z-score against the median of `baseline` (MAD scale; a metric that never varies
    counts 0). Clipped to +-3 so one viral short does not decide everything."""
    scores = np.zeros((len(videos), len(metrics)))
    for column, name in enumerate(metrics):
        base = np.array([_metric(v, name) for v in baseline], dtype=float)
        if not base.size:
            continue
        median = float(np.median(base))
        scale = 1.4826 * float(np.median(np.abs(base - median))) or float(base.std())
        if scale > 0:
            scores[:, column] = [(_metric(v, name) - median) / scale for v in videos]
    return np.clip(scores, -3, 3).mean(axis=1) if metrics else scores.sum(axis=1)


# --------------------------------------------------------------------------- learning


def mature(report, shorts, today: date | None = None, since: str = "") -> list[tuple[object, dict, str]]:
    """(video, fingerprint, game) of the shorts old enough and seen enough to judge."""
    cfg = settings()
    today = today or date.today()
    by_id = {v.video_id: v for v in report.videos}
    found = []
    for short in shorts:
        video = by_id.get(short.video_id or "")
        moment = getattr(short, "moment", None) or {}
        if video is None or not moment or not video.short or video.live or video.privacy not in ("public", ""):
            continue
        day = _day(video)
        if day is None or day > today - timedelta(days=cfg["min_age_days"]) or video.views < cfg["min_views"]:
            continue
        if since and day.isoformat() < since:
            continue
        found.append((video, moment, short.game or moment.get("game", "")))
    return found


def _name(signal: str) -> str:
    return settings()["names"].get(signal, signal.replace("_", " "))


def _lift(values: np.ndarray, scores: np.ndarray, shrink: float) -> float | None:
    """Mean success of the top half by `values` minus the rest, shrunk by n / (n + shrink)."""
    if values.size < 4:
        return None
    middle = float(np.median(values))
    strong = values > middle
    if strong.all() or not strong.any():
        return None
    lift = float(scores[strong].mean() - scores[~strong].mean())
    return lift * values.size / (values.size + shrink)


def _group(mask: np.ndarray, scores: np.ndarray, shrink: float) -> float | None:
    if mask.all() or not mask.any():
        return None
    lift = float(scores[mask].mean() - scores[~mask].mean())
    return lift * mask.sum() / (mask.sum() + shrink)


def _bins(edges: list[float]) -> list[tuple[float, float, str]]:
    bounds = [0.0, *edges, math.inf]
    return [(a, b, f"under {b:g} s" if a == 0 else f"over {a:g} s" if b == math.inf else f"{a:g}-{b:g} s")
            for a, b in zip(bounds, bounds[1:])]


def model(moments: list[dict], scores: np.ndarray) -> dict:
    """What `moments` (fingerprints) and their `scores` (success) say: weights, bonuses, lessons, note."""
    cfg = settings()
    shrink, column = cfg["shrink"], 1 if cfg["feature"] == "max" else 0
    weights, lessons = {}, []
    names = sorted({k for m in moments for k in m.get("signals", {})})
    for signal in names:
        have = [i for i, m in enumerate(moments) if signal in m.get("signals", {})]
        if len(have) < cfg["min_shorts"]:
            continue
        values = np.array([moments[i]["signals"][signal][column] for i in have], dtype=float)
        lift = _lift(values, scores[have], shrink)
        if lift is None:
            continue
        factor = round(float(min(max(1 + cfg["gain"] * lift, cfg["multiplier_min"]), cfg["multiplier_max"])), 2)
        if abs(factor - 1) <= cfg["min_effect"]:
            continue
        weights[signal] = factor
        better = "better" if factor > 1 else "worse"
        lessons.append((abs(factor - 1), f"Clips with more {_name(signal)} did {better} than the rest -> "
                                         f"weighted {'up' if factor > 1 else 'down'} (x{factor:.2f})"))

    events = np.array([event_of(m) for m in moments])
    bonuses: dict[str, float] = {}
    for event in sorted({str(e) for e in events} - {""}):
        mask = events == event
        lift = _group(mask, scores, shrink) if mask.sum() >= cfg["event_min"] else None
        points = round(float(min(max(cfg["bonus_per_lift"] * (lift or 0), -cfg["bonus_max"]), cfg["bonus_max"])), 1)
        if abs(points) >= 0.5:
            bonuses[event] = points
            lessons.append((abs(points) / 10, f"{event.capitalize()} clips did {'better' if points > 0 else 'worse'} "
                                              f"than your other shorts -> {points:+g} points"))

    lengths = np.array([float(m.get("length") or 0) for m in moments])
    best_length, best = "", 0.0
    for low, high, text in _bins(cfg["length_bins"]):
        mask = (lengths >= low) & (lengths < high)
        lift = _group(mask, scores, shrink) if mask.sum() >= cfg["event_min"] else None
        if lift is not None and lift > best and lift * cfg["gain"] > cfg["min_effect"]:
            best_length, best = text, lift
    if best_length:
        lessons.append((best * cfg["gain"], f"Shorts of {best_length} did best -> told to the AI review"))

    starts = np.array([float(m.get("first_action", m.get("length") or 0)) for m in moments])
    start_lift = _lift(starts, scores, shrink)
    if start_lift is not None and abs(start_lift * cfg["gain"]) <= cfg["min_effect"]:
        start_lift = None
    if start_lift is not None:
        lessons.append((abs(start_lift) * cfg["gain"], "Clips that get to the action "
                        f"{'faster' if start_lift < 0 else 'later'} did better -> told to the AI review"))

    lessons.sort(key=lambda pair: -pair[0])
    return {"shorts": len(moments), "weights": weights, "bonus": bonuses,
            "lessons": [text for _, text in lessons],
            "note": _note(bonuses, best_length, start_lift)}


def _note(bonuses: dict[str, float], length: str, start_lift: float | None) -> str:
    """One line for the AI review: what did best and worst on this channel."""
    good = [e for e, p in sorted(bonuses.items(), key=lambda b: -b[1]) if p > 0][:2]
    bad = [e for e, p in sorted(bonuses.items(), key=lambda b: b[1]) if p < 0][:1]
    best = [f"{' and '.join(good)} clips"] if good else []
    best += [f"shorts of {length}"] if length else []
    said = []
    if best:
        said.append(f"{', '.join(best)} do best")
    if bad:
        said.append(f"{bad[0]} clips do worst")
    if start_lift is not None:
        said.append("clips that reach the action " + ("quickly" if start_lift < 0 else "after a build-up") + " do better")
    return ("On this channel " + "; ".join(said) + ".") if said else ""


def learn(report, shorts, today: date | None = None, since: str = "") -> dict:
    """The models `report` (channel.Report) and `shorts` (youtube.Short, with their fingerprints) give."""
    cfg = settings()
    found = mature(report, shorts, today, since)
    baseline = _public_shorts(report.videos)[:cfg["baseline_shorts"]]
    scores = success([v for v, _, _ in found], baseline, cfg["metrics"]) if found else np.zeros(0)
    models = {}
    if len(found) >= cfg["min_shorts"]:
        models[ALL] = model([m for _, m, _ in found], scores)
        for game in sorted({g for _, _, g in found if g}):
            mine = [i for i, (_, _, g) in enumerate(found) if g == game]
            if len(mine) >= cfg["min_shorts"]:
                models[game] = model([found[i][1] for i in mine], scores[mine])
    return {"mature": len(found), "needed": cfg["min_shorts"],
            "fingerprinted": sum(1 for s in shorts if getattr(s, "moment", None)),
            "models": models}


# --------------------------------------------------------------------------- the saved state

_cache: dict = {}


def load() -> dict:
    """cache/learning.json, read again only when it changed; {} when there is none."""
    file = path()
    try:
        stat = file.stat()
        stamp = (str(file), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return {}
    if _cache.get("stamp") != stamp:
        try:
            state = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        _cache.update(stamp=stamp, state=state if isinstance(state, dict) else {})
    return _cache["state"]


def save(state: dict) -> None:
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    data = {"_note": "Written by Gameplay AutoCut: what it learned from your channel (Channel > Report).", **state}
    temp = file.with_name(file.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(file)
    stat = file.stat()
    _cache.update(stamp=(str(file), stat.st_mtime_ns, stat.st_size), state=data)


def enabled() -> bool:
    return bool(load().get("enabled", settings()["enabled"]))


def set_enabled(on: bool) -> None:
    save({**load(), "enabled": bool(on)})


def reset(today: date | None = None) -> None:
    """Forget every lesson and learn again only from shorts published from today on."""
    save({"enabled": enabled(), "since": (today or date.today()).isoformat(), "models": {}, "mature": 0})


def update(report, shorts=None, today: date | None = None) -> dict:
    """Learn again from the channel's all-time report, read at each Channel > Refresh (channel_tab.learn_from),
    and keep it."""
    if shorts is None:
        from . import youtube

        shorts = youtube.VideoList.load().shorts
    state = load()
    learned = learn(report, shorts, today, state.get("since", ""))
    state = {"enabled": enabled(), "since": state.get("since", ""),
             "updated": datetime.now().isoformat(timespec="minutes"), **learned}
    save(state)
    return state


def _model(game: str | None) -> dict:
    if not enabled():
        return {}
    models = load().get("models")
    models = models if isinstance(models, dict) else {}
    found = models.get(game or "") or models.get(ALL)
    return found if isinstance(found, dict) else {}


def _numbers(table, low: float, high: float) -> dict[str, float]:
    """The table's numbers, held within [low, high]; anything else in it (a hand edit) is left out."""
    out = {}
    for key, value in (table if isinstance(table, dict) else {}).items():
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            out[str(key)] = float(min(max(value, low), high))
    return out


def weights(game: str | None) -> dict[str, float]:
    """Multipliers for the analysis' curve weights; a curve not named here is 1.0."""
    cfg = settings()
    return _numbers(_model(game).get("weights"), cfg["multiplier_min"], cfg["multiplier_max"])


def bonus(game: str | None, event: str) -> float:
    """Score points for a moment of this kind (the AI's event or the label); 0 when none."""
    most = settings()["bonus_max"]
    return _numbers(_model(game).get("bonus"), -most, most).get(str(event or "").strip().lower(), 0.0)


def note(game: str | None) -> str:
    """One line for the AI review ("On this channel ..."), "" when none."""
    return str(_model(game).get("note") or "")


def status() -> str:
    """Where learning stands, in a sentence for the Report card."""
    state = load()
    needed = state.get("needed", settings()["min_shorts"])
    if not enabled():
        return "Learning is off (Settings > Learning)."
    if not state.get("models"):
        have = state.get("mature", 0)
        return (f"Learning starts after {needed} mature shorts (you have {have}). A short counts once it has been "
                f"public {settings()['min_age_days']} days, has {settings()['min_views']} views and was made "
                "with this app. Press Refresh to update.")
    when = state.get("updated", "").replace("T", " ")
    return f"From {state.get('mature', 0)} mature shorts" + (f", updated {when}" if when else "") + "."

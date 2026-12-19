"""Which seconds are a menu, map, pause, loading or save screen -- the part of a recording to cut.

The zero-shot score in visual.py compares each frame with phrases like "a video
game map screen". It is good enough to push the score down, but it also calls
the weapon wheel, the car options and the clothing shop a menu, and those are
gameplay. A cut has to be much surer than a score, so this module uses a small
detector trained for one game on that game's own screens: a logistic
regression on the SigLIP 2 frame embeddings the vision pass already computes,
so it costs nothing at analysis time.

    frame probability   sigmoid(embedding . w + b), one per sampled frame
    second probability  median over the frames of that second (one odd frame
                        does not decide a second)
    menu seconds        hysteresis: a run starts at `enter`, continues while
                        >= `stay`, must last `min_s`; gaps up to `gap_s` inside
                        a run are filled; each run grows by `pad_s` both sides
                        to cover the fade in and out

The detector file (menus.npz in the game's pack, config/games/<game>/) is built
by tools/menu_detector.py from labelled recordings. It records which image encoder
it was trained on; a detector for another encoder is refused rather than used.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .. import games
from . import vision

FILE = "menus.npz"


class DetectorMismatch(RuntimeError):
    pass


@dataclass
class Detector:
    game: str
    weights: np.ndarray   # float32 [768]
    bias: float
    encoder: str          # vision.ENCODER_ID it was trained on
    info: dict            # how it was trained (recordings, frames, settings), for reports

    def frame_probs(self, vectors: np.ndarray) -> np.ndarray:
        z = vectors.astype(np.float32) @ self.weights + self.bias
        return 1.0 / (1.0 + np.exp(-np.clip(z, -30, 30)))


def path_for(game: str, folder: Path | None = None) -> Path:
    """menus.npz in `folder`, else in the game's pack (the user's first), else where a new one is written:
    the built-in pack config/games/<game>/."""
    if folder is not None:
        return folder / FILE
    found = games.pack_file(game, FILE) if games.get(game).id == game else None   # never another game's
    return found or games.BUILTIN_DIR / game / FILE


def load(game: str, folder: Path | None = None) -> Detector | None:
    """The detector for `game` (menus.npz in its pack, or in `folder`), or None if there is none.
    Raises DetectorMismatch for another encoder."""
    file = path_for(game, folder)
    if not file.is_file():
        return None
    with np.load(file, allow_pickle=False) as data:
        encoder = str(data["encoder"])
        if encoder != vision.ENCODER_ID:
            raise DetectorMismatch(f"the menu detector {file.name} was trained on encoder {encoder}, "
                                   f"this build uses {vision.ENCODER_ID}; rebuild it with tools/menu_detector.py")
        import json

        return Detector(game, data["weights"].astype(np.float32), float(data["bias"]), encoder,
                        json.loads(str(data["info"])))


def save(det: Detector, folder: Path | None = None) -> Path:
    import json

    file = path_for(det.game, folder)
    file.parent.mkdir(parents=True, exist_ok=True)
    np.savez(file, weights=det.weights.astype(np.float32), bias=np.float32(det.bias), encoder=det.encoder,
             info=json.dumps(det.info, sort_keys=True))
    return file


def second_probs(frame_probs: np.ndarray, times: np.ndarray, n: int) -> np.ndarray:
    """Median frame probability of each second; a second with no frame takes its neighbour's value."""
    out = np.full(n, np.nan)
    seconds = np.minimum(times.astype(int), n - 1)
    order = np.argsort(seconds, kind="stable")
    seconds, probs = seconds[order], frame_probs[order]
    edges = np.flatnonzero(np.diff(seconds)) + 1
    for group_s, group_p in zip(np.split(seconds, edges), np.split(probs, edges)):
        if len(group_s):
            out[group_s[0]] = float(np.median(group_p))
    if np.isnan(out).all():
        return np.zeros(n)
    filled = np.flatnonzero(~np.isnan(out))
    return np.interp(np.arange(n), filled, out[filled])


def spans(prob: np.ndarray, cfg: dict) -> list[tuple[int, int]]:
    """Menu runs as [start, end) seconds, from per-second probabilities (see the module docstring)."""
    enter, stay = float(cfg["enter"]), float(cfg["stay"])
    n = len(prob)
    runs: list[list[int]] = []
    t = 0
    while t < n:
        if prob[t] >= enter:
            a = t
            while a > 0 and prob[a - 1] >= stay:   # a run reaches back over its own build-up
                a -= 1
            b = t
            while b < n and prob[b] >= stay:
                b += 1
            if runs and a <= runs[-1][1]:
                runs[-1][1] = max(runs[-1][1], b)
            else:
                runs.append([a, b])
            t = b
        else:
            t += 1
    gap = int(cfg.get("gap_s", 0))
    merged: list[list[int]] = []
    for run in runs:
        if merged and run[0] - merged[-1][1] <= gap:
            merged[-1][1] = run[1]
        else:
            merged.append(run)
    least, pad = float(cfg["min_s"]), int(cfg.get("pad_s", 0))
    out: list[tuple[int, int]] = []
    for a, b in merged:
        if b - a < least:
            continue
        a, b = max(0, a - pad), min(n, b + pad)
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def mask(prob: np.ndarray, cfg: dict) -> np.ndarray:
    """True on every menu second."""
    out = np.zeros(len(prob), dtype=bool)
    for a, b in spans(prob, cfg):
        out[a:b] = True
    return out


def detect(emb: vision.Embeddings, n: int, det: Detector, cfg: dict) -> tuple[np.ndarray, np.ndarray]:
    """(per-second probability, per-second menu mask) for one recording."""
    prob = second_probs(det.frame_probs(emb.vectors), emb.times, n)
    return prob, mask(prob, cfg)

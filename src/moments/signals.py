from __future__ import annotations

import re
import unicodedata
import warnings

import numpy as np

from .audio import SAMPLE_RATE
from .speech import Word


def clip01(values: np.ndarray) -> np.ndarray:
    return np.clip(values, 0.0, 1.0)


def rolling_median(values: np.ndarray, window: int) -> np.ndarray:
    half = max(1, window // 2)
    view = np.lib.stride_tricks.sliding_window_view(np.pad(values, half, mode="edge"), 2 * half + 1)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanmedian(view, axis=1)[: len(values)]


def smooth(values: np.ndarray, sigma: float) -> np.ndarray:
    radius = max(1, int(3 * sigma))
    kernel = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
    return np.convolve(np.pad(values, radius, mode="edge"), kernel / kernel.sum(), mode="valid")


def loudness_db(samples: np.ndarray, n: int) -> np.ndarray:
    half = SAMPLE_RATE // 2
    frames = np.zeros(n * 2 * half, dtype=np.float32)
    frames[: min(len(samples), len(frames))] = samples[: len(frames)]
    rms = np.sqrt(np.mean(frames.reshape(-1, half) ** 2, axis=1))
    return (20 * np.log10(np.maximum(rms, 1e-5))).reshape(n, 2).max(axis=1)


def envelope(samples: np.ndarray, rate: int = 20) -> np.ndarray:
    """Peak level of every 1/rate second, 0..1, for drawing the waveform: float16, ~0.3 MB for 2 hours."""
    step = SAMPLE_RATE // rate
    count = len(samples) // step
    if count == 0:
        return np.zeros(0, dtype=np.float16)
    peaks = np.abs(samples[: count * step]).reshape(count, step).max(axis=1)
    return np.clip(peaks, 0.0, 1.0).astype(np.float16)


def loudness(db: np.ndarray, cfg: dict) -> np.ndarray:
    return clip01((db - rolling_median(db, cfg["baseline_s"]) - cfg["floor_db"]) / cfg["span_db"])


def reaction(prob: np.ndarray, cfg: dict) -> np.ndarray:
    return clip01(prob / cfg["full"])


def action(prob: np.ndarray, cfg: dict) -> np.ndarray:
    return clip01((prob - rolling_median(prob, cfg["baseline_s"])) / cfg["span"])


def words_per_second(words: list[Word], n: int) -> np.ndarray:
    rate = np.zeros(n)
    for word in words:
        rate[min(n - 1, int(word.start))] += 1
    return rate


def speech(words: list[Word], n: int, cfg: dict) -> np.ndarray:
    rate = np.convolve(words_per_second(words, n), np.ones(3) / 3, mode="same")
    talking = np.where(rate > 0, rate, np.nan)
    base = np.nan_to_num(rolling_median(talking, cfg["baseline_s"]), nan=cfg["burst_rate"] / 2)
    excited = clip01((rate - base) / cfg["span"])
    raw = words_per_second(words, n)
    burst = np.zeros(n)
    for t in range(2, n - 1):
        if raw[t - 2:t].sum() == 0 and raw[t:t + 2].mean() >= cfg["burst_rate"]:
            burst[t] = 1.0
    return np.maximum(excited, burst)


def contrast(values: np.ndarray, window: int, span: float) -> np.ndarray:
    """How far each second rises above the median of the `window` seconds before it, 0..1.

    The same fight counts for more when it breaks out of a calm stretch than in the middle of a long one."""
    values = np.asarray(values, dtype=float)
    n, w = len(values), max(1, int(window))
    if n == 0:
        return values
    before = np.lib.stride_tricks.sliding_window_view(np.pad(values, (w, 0), mode="edge"), w)[:n]
    return clip01((values - np.median(before, axis=1)) / span)


def dialogue(words: list[Word], n: int, db: np.ndarray, cfg: dict) -> np.ndarray:
    """How heated the game's own dialogue is, per second, 0..1: no microphone needed.

    The strongest of: bursts of fast talk (as `speech`), exclamations ("!" in what Whisper wrote) and lines
    said louder than this recording's usual speech level."""
    out = np.zeros(n)
    if not words or n == 0:
        return out
    db = np.asarray(db, dtype=float)
    seconds = [min(n - 1, int(w.start)) for w in words]
    usual = float(np.median(db[seconds]))
    for word, t in zip(words, seconds):
        if "!" in word.text:
            out[t] = max(out[t], cfg["exclaim"])
        out[t] = max(out[t], (db[t] - usual - cfg["loud_floor_db"]) / cfg["loud_span_db"])
    return clip01(np.maximum(out, speech(words, n, cfg)))


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^\w\s]", "", text)
    return re.sub(r"(\w)\1+", r"\1", text).strip()


def keywords(words: list[Word], n: int, phrases: dict[str, float]) -> tuple[np.ndarray, list[tuple[float, str]]]:
    table = {tuple(normalize(p).split()): (p, w) for p, w in phrases.items()}
    tokens = [normalize(w.text) for w in words]
    curve, hits = np.zeros(n), []
    for i in range(len(tokens)):
        for key, (phrase, weight) in table.items():
            if key and tuple(tokens[i:i + len(key)]) == key:
                t = int(words[i].start)
                curve[max(0, t - 1):t + 2] = np.maximum(curve[max(0, t - 1):t + 2], weight)
                hits.append((words[i].start, phrase))
    return curve, hits

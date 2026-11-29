"""The gameplay timeline: the recording with its menu seconds taken out.

Menus, maps, pause and loading screens are not gameplay, and leaving them on
the timeline does damage: a 10-second map check in the middle of a fight splits
it into two halves too short to keep, the "usual level" every curve is measured
against includes the quiet menu, and the walk back to where the action started
stops at the map. So the moments are found on a timeline without those seconds,
and only then mapped back to the recording.

    real time       seconds of the recording, 0..n
    gameplay time   seconds with the menu seconds removed, 0..m (m <= n)

Gameplay second i is real second keep[i]. A menu sits *between* two gameplay
seconds, so one gameplay time maps to two real times there: the end of what
came before (a clip ending at the menu) and the start of what comes after (a
clip starting after it); `to_real(..., end=True)` picks the first.

A menu longer than `join_s` is a wall: the action before and after it is two
different situations, and no clip may span it. Shorter ones are joined over.

The heavy models (sound tagging, speech, the image encoder) still run on the
whole recording -- their caches stay valid whatever the menu detector says --
and only their per-second outputs are condensed. Everything here is per second:
the menu detector decides per second too.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np

Span = tuple[float, float]


@dataclass
class Timeline:
    n: int                                       # real seconds
    keep: np.ndarray                             # int [m]: the real second of each gameplay second
    menus: list[tuple[int, int]] = field(default_factory=list)   # real [a, b) seconds taken out
    walls: list[int] = field(default_factory=list)               # gameplay positions a clip may not cross
    long_menus: list[tuple[int, int]] = field(default_factory=list)  # the real spans behind the walls

    @classmethod
    def identity(cls, n: int) -> "Timeline":
        return cls(n, np.arange(n))

    @classmethod
    def build(cls, n: int, menu: np.ndarray | None, join_s: float) -> "Timeline":
        if menu is None or not np.any(menu):
            return cls.identity(n)
        flags = np.asarray(menu[:n], dtype=bool)
        if len(flags) < n:
            flags = np.pad(flags, (0, n - len(flags)))
        keep = np.flatnonzero(~flags)
        menus = _runs(flags)
        long_menus = [(a, b) for a, b in menus if b - a > join_s]
        walls = sorted({int(np.searchsorted(keep, a)) for a, _b in long_menus})
        return cls(n, keep, menus, walls, long_menus)

    # -- sizes ----------------------------------------------------------------

    @property
    def m(self) -> int:
        return len(self.keep)

    @property
    def cut(self) -> bool:
        return bool(self.menus)

    @property
    def joins(self) -> list[int]:
        """Gameplay positions where a menu was taken out (walls included)."""
        return sorted({int(np.searchsorted(self.keep, a)) for a, _b in self.menus})

    # -- arrays ---------------------------------------------------------------

    def condense(self, values):
        """Rows of a per-second array (or list) that are gameplay. Shorter inputs are padded with their last row."""
        if isinstance(values, list):
            if not self.cut:
                return list(values)
            return [values[i] if i < len(values) else (values[-1] if values else "") for i in self.keep]
        values = np.asarray(values)
        if not self.cut:
            return values
        if len(values) < self.n:
            pad = [(0, self.n - len(values))] + [(0, 0)] * (values.ndim - 1)
            values = np.pad(values, pad, mode="edge" if len(values) else "constant")
        return values[self.keep]

    def expand(self, values, fill=0.0) -> np.ndarray:
        """A gameplay-time per-second array back on the real timeline; menu seconds get `fill`."""
        values = np.asarray(values)
        if not self.cut:
            return values
        out = np.full((self.n,) + values.shape[1:], fill, dtype=np.result_type(values, np.asarray(fill)))
        out[self.keep] = values[: self.m]
        return out

    # -- times ----------------------------------------------------------------

    def to_gameplay(self, t: float) -> float:
        """A real time on the gameplay timeline. A time inside a menu lands where the menu was taken out."""
        if not self.cut:
            return float(t)
        if t <= 0:
            return 0.0
        second = int(t)
        if second >= self.n:
            return float(self.m)
        index = int(np.searchsorted(self.keep, second))
        if index < self.m and self.keep[index] == second:
            return index + (t - second)
        return float(index)

    def to_real(self, c: float, end: bool = False) -> float:
        """A gameplay time on the real timeline; `end` picks the side before a menu at an exact join."""
        if not self.cut:
            return float(c)
        if self.m == 0:
            return 0.0
        c = min(max(float(c), 0.0), float(self.m))
        i = int(np.floor(c))
        if end and c > 0 and c == i:
            return float(self.keep[i - 1] + 1)
        i = min(i, self.m - 1)
        return float(self.keep[i] + (c - i))

    def clamp(self, start: float, end: float, peak: float) -> tuple[float, float]:
        """Gameplay [start, end) cut back so it does not cross a wall on either side of the peak."""
        lo = max((w for w in self.walls if w <= peak), default=0)
        hi = min((w for w in self.walls if w > peak), default=self.m)
        return max(start, float(lo)), min(end, float(hi))

    def crosses_wall(self, a: float, b: float) -> bool:
        return any(a < w < b for w in self.walls)

    def clamp_real(self, start: float, end: float, peak: float) -> tuple[float, float]:
        """Real [start, end) cut back so it does not run into a long menu on either side of the peak."""
        for a, b in self.long_menus:
            if b <= peak and start < b:
                start = float(b)
            if a > peak and end > a:
                end = float(a)
        return start, end

    def pieces(self, start: float, end: float) -> list[Span]:
        return subtract(start, end, self.menus)

    # -- the outputs of the models, condensed ---------------------------------

    def words(self, words: list) -> list:
        """Words spoken during gameplay, moved onto the gameplay timeline (dataclasses with start/end)."""
        if not self.cut:
            return list(words)
        out = []
        for word in words:
            second = int(word.start)
            if 0 <= second < self.n and not self._is_menu(second):
                start = self.to_gameplay(word.start)
                out.append(replace(word, start=start, end=start + max(0.0, word.end - word.start)))
        return out

    def events(self, events: list[dict], key: str = "t") -> list[dict]:
        """Timed dicts that happened during gameplay, on the gameplay timeline."""
        if not self.cut:
            return list(events)
        return [dict(e, **{key: self.to_gameplay(e[key])}) for e in events
                if not self._is_menu(int(e[key]))]

    def embeddings(self, emb):
        """The frames shown during gameplay, re-timed onto the gameplay timeline."""
        if not self.cut or emb is None:
            return emb
        seconds = np.minimum(emb.times.astype(int), self.n - 1)
        index = np.searchsorted(self.keep, seconds)
        index = np.minimum(index, max(self.m - 1, 0))
        kept = (self.m > 0) & (self.keep[index] == seconds)
        times = (index + (emb.times - seconds)).astype(np.float32)
        return replace(emb, vectors=emb.vectors[kept], times=times[kept])

    def _is_menu(self, second: int) -> bool:
        index = int(np.searchsorted(self.keep, second))
        return not (index < self.m and self.keep[index] == second)


def subtract(start: float, end: float, spans, least: float = 0.25) -> list[Span]:
    """[start, end) minus the spans; pieces shorter than `least` seconds are dropped."""
    out, at = [], float(start)
    for a, b in sorted((float(a), float(b)) for a, b in spans):
        if b <= at or a >= end:
            continue
        if a > at:
            out.append((at, min(a, end)))
        at = max(at, b)
        if at >= end:
            break
    if at < end:
        out.append((at, float(end)))
    return [(round(a, 2), round(b, 2)) for a, b in out if b - a >= least]


def inside(t: float, spans) -> bool:
    return any(a <= t < b for a, b in spans)


def _runs(flags: np.ndarray) -> list[tuple[int, int]]:
    out, t = [], 0
    while t < len(flags):
        if flags[t]:
            u = t
            while u < len(flags) and flags[u]:
                u += 1
            out.append((t, u))
            t = u
        else:
            t += 1
    return out

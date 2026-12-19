from __future__ import annotations

import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from .. import games, learning, library, video_io
from ..config import DATA_DIR
from ..pipeline import Span
from . import audio, concepts, judge, labels, menus, motion, ocr, signals, sounds, speech, vision, visual, voice
from .labels import UNLABELLED, Evidence
from .speech import Word
from .timeline import Timeline, inside

REASONS = {"loudness": "loud", "speech": "fast speech", "novelty": "sudden change on screen", "text": "text on screen",
           "voice": "you got loud", "dialogue": "heated dialogue", "contrast": "sudden after a calm"}
# Sound groups whose curve is "how far above this recording's usual level", like `action`.
RELATIVE_GROUPS = ("vehicle", "siren", "crash")


@dataclass
class Moment:
    start: float
    end: float
    peak: float
    score: int
    reasons: list[str]
    label: str = UNLABELLED
    label2: str = ""
    level: str = ""                 # "low" | "medium" | "high": not a calibrated probability
    label_score: float = 0.0        # how far the best evidence clears its rule's bar (>= 1 qualifies)
    evidence: list[Evidence] = field(default_factory=list)
    explanation: str = ""
    motion: dict | None = None      # camera / local optical-flow summary, for the strongest moments only
    motion_track: list = field(default_factory=list)   # [real second, scene, camera] px/frame: for the AI review
    detector_score: int = 0         # the score before the AI review
    marked: float | None = None     # the player said "clipar agora" at this second
    ai: dict | None = None          # the AI review: score 0-10, title, description, event

    @property
    def length(self) -> float:
        return self.end - self.start


@dataclass
class Analysis:
    path: Path
    duration: float
    language: str
    moments: list[Moment]
    curve: list[float]
    cache: Path
    signals: dict[str, list[float]] = field(default_factory=dict)
    vision: dict | None = None   # summary of the visual pass (frames, fps, provider, seconds), None if skipped
    voice: dict | None = None    # whose voice was heard: voice.Voice.summary()
    review: dict | None = None   # the AI review's summary: judge.review()
    player_words: list = field(default_factory=list)   # the player's words, for captions
    game_words: list = field(default_factory=list)     # the game's dialogue as heard (Whisper), for captions
    markers: list = field(default_factory=list)        # "clipar agora" markers [{"t", "end"}]
    menus: list = field(default_factory=list)          # [start, end) seconds taken out as menus; cut from the shorts
    game: str = ""                                     # the config/games.json id the recording was analysed as
    waveform: dict | None = None                       # {"rate", "game", "voice"}: peak levels to draw (signals.envelope)
    title_language: str = ""                           # the language of the AI's titles and descriptions
    min_ai: float | None = None                        # moments the AI scored below this were dropped

    def to_json(self) -> dict:
        return {"path": str(self.path), "duration": self.duration, "language": self.language,
                "moments": [asdict(m) for m in self.moments], "curve": self.curve, "vision": self.vision,
                "voice": self.voice, "review": self.review,
                "menus": self.menus, "game": self.game}


def clock(seconds: float) -> str:
    seconds = int(seconds)
    if seconds >= 3600:
        return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _ignore(*_args) -> None:
    pass


def _cache_dir(path: Path, track: int, voice: int) -> Path:
    folder = library.folder(path) / "analysis" / f"{track}-{voice}"
    # An earlier build's analysis (moved to old-analysis/ by migrate.py) was keyed by path and date.
    stat = path.stat()
    key = hashlib.sha1(f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{track}|{voice}".encode()).hexdigest()
    old = DATA_DIR / "old-analysis" / key[:16]
    if old.is_dir() and not folder.exists():
        folder.parent.mkdir(parents=True, exist_ok=True)
        old.rename(folder)
    return folder


def _sounds(samples, cache: Path, log, span: Span, cancel) -> dict:
    """Every class's probability per second, cached as float16 -- about 4 MB per hour."""
    file = cache / "sounds.npz"
    if file.is_file():
        with np.load(file) as data:
            return {"probs": data["probs"].astype(np.float32), "names": [str(n) for n in data["names"]]}
    log("   🔊 Listening for shouts, gunfire, explosions, engines and sirens…")
    result = sounds.tag(samples, log, span.counting(), cancel)
    np.savez_compressed(file, probs=result["probs"].astype(np.float16), names=np.array(result["names"]))
    return result


def _speech(samples, cache: Path, log, span: Span, cancel,
            whisper: speech.Whisper | None = None) -> tuple[str, list[Word], list[dict]]:
    """v3: words carry their passage's language, plus "clipar agora" markers. Cached under the Whisper model's
    name (speech.load_words): a CPU transcript is redone once the GPU model can be used."""
    data = speech.load_words(cache, "words-v3")
    if data is not None:
        return data["language"], data["words"], data.get("markers", [])
    whisper = whisper or speech.Whisper(log)
    log("   📝 Transcribing…")
    language, words, marks = speech.transcribe(samples, log, span.counting(), cancel, whisper=whisper)
    speech.save_words(cache, "words-v3", {"language": language, "words": words, "markers": marks}, whisper)
    return language, words, marks


def _game_speech(samples, cache: Path, log, span: Span, cancel, whisper: speech.Whisper | None = None) -> list[Word]:
    """The game track's dialogue, when the player's microphone has its own track: for captions."""
    data = speech.load_words(cache, "game-words-v1")
    if data is not None:
        return data["words"]
    whisper = whisper or speech.Whisper(log)
    log("   📝 Transcribing the game's dialogue…")
    _language, words, _marks = speech.transcribe(samples, log, span.counting(), cancel, markers=False, whisper=whisper)
    speech.save_words(cache, "game-words-v1", {"words": words}, whisper)
    return words


def _label(moment: Moment, ctx, motion_summary: dict | None = None) -> None:
    cfg = ctx.cfg
    rules = cfg["labels"]["rules"]
    if motion_summary is None:
        motion_summary = moment.motion
    moment.evidence = labels.collect(moment.start, moment.end, ctx.groups, ctx.curves, ctx.hits, ctx.phrases,
                                     cfg["labels"]["present"], ctx.vis, motion_summary,
                                     cfg.get("visual", {}).get("motion"), ctx.text_events)
    moment.label, moment.label2, moment.label_score, moment.level = labels.classify(moment.evidence, rules)
    supporting = tuple(rules.get(moment.label, {}).get("signals", {}))
    moment.explanation = labels.explain(moment.label, moment.label2, moment.evidence, supporting)


def _visual(seen, n: int, cfg: dict, log, zero_shot_menus: bool = True, game: str | None = None):
    """Concept, novelty and menu curves from the embeddings, or None (sound-only analysis).

    The prompt bank is the game pack's own when it has one (concepts.folder_for). `zero_shot_menus=False`
    when a menu detector already took the menus out: no menu curve then."""
    if seen is None or "visual" not in cfg:
        return None
    try:
        folder = concepts.folder_for(game)
        bank = concepts.load(folder)
        describe = concepts.describe(folder)
    except (concepts.BankMismatch, OSError, KeyError) as error:
        log(f"   ⚠️  Vision scores skipped: {error}")
        return None
    return visual.build(seen, bank, n, cfg["visual"], describe, menus=zero_shot_menus)


def _onset(start: float, end: float, peak: int, activity: np.ndarray, clip: dict) -> tuple[float, float]:
    """Start where the action starts, not where it peaks.

    The fused score peaks at the loudest point -- usually the reaction, near the
    end of a fight or a chase -- so a window built around the peak opens in the
    middle of the action. Walk back from the peak through the run of seconds
    where something is happening (gunfire, explosions, engines, sirens, crashes,
    the picture, loudness), stepping over pauses up to `gap_s`, and open
    `pre_roll_s` before that run begins. The clip may grow to `max` for it; if it
    must be cut, the end is cut, never the build-up.
    """
    cfg = clip["onset"]
    level, gap = cfg["level"], int(cfg["gap_s"])
    limit = max(0, peak - int(cfg["lookback_s"]))
    t = peak
    while t > limit and (activity[max(limit, t - 1 - gap):t] >= level).any():
        t -= 1
        while t > limit and activity[t] < level:
            t -= 1
    begin = max(0.0, t - cfg["pre_roll_s"])
    if begin >= start:
        return start, end
    end = min(end, begin + clip["max"])
    if end < peak + clip["tail"]:  # never cut off the peak itself
        end = peak + clip["tail"]
        begin = max(begin, end - clip["max"])
    return begin, end


def _runs(flags: np.ndarray, length: int) -> np.ndarray:
    """1.0 where `flags` is part of a run of at least `length` consecutive seconds, else 0.0.

    Real menus and maps stay up for several seconds; the vision model also calls
    the odd dark or upside-down gameplay second a menu, and those come alone.
    """
    out = np.zeros(len(flags))
    t = 0
    while t < len(flags):
        if flags[t]:
            u = t
            while u < len(flags) and flags[u]:
                u += 1
            if u - t >= length:
                out[t:u] = 1.0
            t = u
        else:
            t += 1
    return out


def _avoid_menus(start: float, end: float, peak: int, menu: np.ndarray, clip: dict) -> tuple[float, float]:
    """Never open or close a clip on a menu, map or pause screen.

    Walking back to where the action starts can cross into the map the player
    had open a moment before, and nobody wants a short that opens on a map.
    The clip starts right after the last menu second before the peak and ends
    before the first one after it; if that leaves it too short, it grows on
    whichever side is still gameplay.
    """
    n = len(menu)
    lo, hi = max(0, int(start)), min(n, int(np.ceil(end)))
    before = [t for t in range(lo, min(peak, hi)) if menu[t] >= 0.5]
    after = [t for t in range(peak + 1, hi) if menu[t] >= 0.5]
    if before:
        start = float(before[-1] + 1)
    if after:
        end = float(after[0])
    short = clip["min"] - (end - start)
    if short > 0:
        grow_end = 0
        while grow_end < short and int(end) + grow_end < n and menu[int(end) + grow_end] < 0.5:
            grow_end += 1
        end += grow_end
        grow_start = 0
        while grow_start < short - grow_end and int(start) - grow_start - 1 >= 0                 and menu[int(start) - grow_start - 1] < 0.5:
            grow_start += 1
        start -= grow_start
    return start, end


def _lead_in(moment: Moment, vis, cfg: dict, n: int) -> bool:
    """Start a picture-led moment before what the picture shows begins.

    The concept peaks once the thing is on screen -- someone already in the
    water, a car already wrecked -- so the clip has to start where that run of
    seconds starts, plus a few seconds of lead-in, or it shows only the
    aftermath. True if the bounds moved.
    """
    top = next((e for e in moment.evidence if e.signal.startswith(labels.SEE)
                and e.signal[len(labels.SEE):] in vis.relative), None)
    if top is None or moment.label in (UNLABELLED, "reaction"):
        return False
    rel = vis.relative[top.signal[len(labels.SEE):]]
    lead = cfg["visual"]["lead"]
    t, gap = int(top.at), int(lead["gap_s"])
    # Walk back through the run of seconds showing it, stepping over short dropouts
    # (a murky underwater frame, a cut): `gap` seconds without it end the run.
    while t > 0 and (rel[max(0, t - 1 - gap):t] >= lead["level"]).any():
        t -= 1
        while t > 0 and rel[t] < lead["level"]:
            t -= 1
    start = max(0.0, t - lead["seconds"])
    if start >= moment.start:
        return False
    moment.start = round(start, 2)
    longest = cfg["clip"]["max"]
    if moment.end - moment.start > longest:
        moment.end = round(moment.start + longest, 2)
    return True


def _dedupe(moments: list[Moment], per_second: np.ndarray, cfg: dict, tl: Timeline | None = None) -> list[Moment]:
    """Merge moments that nearly touch, and drop one that looks the same as a stronger one close by.

    Whatever their labels: the same chase heard as "vehicle" and then seen as "unusual" is still one chase.
    Two moments either side of a wall (a long menu, timeline.py) are never merged, and a "clipar agora"
    moment is never merged or dropped."""
    vcfg, longest = cfg["visual"], cfg["clip"]["max"]
    window = float(vcfg.get("dedupe_window_s", 120))
    ordered = sorted(moments, key=lambda m: m.start)
    merged: list[Moment] = []
    for moment in ordered:
        last = merged[-1] if merged else None
        if (last is not None and last.marked is None and moment.marked is None
                and moment.start - last.end < vcfg["merge_gap_s"] and moment.end - last.start <= longest
                and not (tl is not None and tl.crosses_wall(last.start, moment.end))):
            keep = last if last.score >= moment.score else moment
            merged[-1] = Moment(last.start, moment.end, keep.peak, max(last.score, moment.score),
                                list(dict.fromkeys(last.reasons + moment.reasons)), label=keep.label)
            continue
        merged.append(moment)

    def look(m: Moment) -> np.ndarray:
        block = per_second[int(m.start):max(int(m.start) + 1, int(m.end))].mean(axis=0)
        norm = np.linalg.norm(block)
        return block / norm if norm else block

    kept: list[Moment] = []
    for moment in sorted(merged, key=lambda m: (m.marked is None, -m.score)):
        vec = look(moment)
        if moment.marked is None and any(abs(k.peak - moment.peak) <= window and float(look(k) @ vec) > vcfg["dedupe_cos"]
                                         for k in kept):
            continue
        kept.append(moment)
    return kept


def _motion(path: Path, moments: list[Moment], ctx, log, span: Span, cancel, tl: Timeline) -> None:
    """Optical flow on the strongest moments; motion becomes evidence and the labels are redone with it.

    The moments are on the gameplay timeline; the flow is measured on the recording, over the longest
    stretch of the moment that is gameplay (a map has no motion worth knowing)."""
    mcfg = ctx.cfg["visual"]["motion"]
    top = sorted(moments, key=lambda m: -m.score)[: int(mcfg.get("top") or 0) or len(moments)]
    if not top:
        return
    try:
        info = video_io.probe(path)
        aspect = info.width / info.height if info.height else 16 / 9
    except Exception:  # noqa: BLE001
        aspect = 16 / 9
    log(f"   🌊 Measuring motion in {len(top)} moments…")
    for index, moment in enumerate(top, start=1):
        cancel.check()
        pieces = tl.pieces(tl.to_real(moment.start), tl.to_real(moment.end, end=True))
        if not pieces:
            continue
        start, end = max(pieces, key=lambda p: p[1] - p[0])
        try:
            motion_raw = motion.window(path, start, end, float(mcfg["fps"]), aspect, cancel, cache=ctx.cache)
            measured = motion_raw.summary()
        except video_io.Cancelled:
            raise
        except Exception as error:  # noqa: BLE001 -- motion is extra evidence, never a reason to fail
            log(f"   ⚠️  Motion skipped for {clock(moment.start)}: {error}")
            continue
        moment.motion = measured
        moment.motion_track = _per_second(motion_raw, start)
        _label(moment, ctx, measured)
        span.at(index / len(top))


def _per_second(measured, start: float) -> list[list[float]]:
    """The flow averaged per second of the recording, in px per frame at 320 px: [second, scene (what moves
    that the camera does not explain), camera]. Raw on purpose: driving alone saturates any fixed scale, so
    the AI review compares each second with the clip's own usual level instead."""
    if len(measured.local) == 0 or measured.fps <= 0:
        return []
    seconds: dict[int, list[int]] = {}
    for i in range(len(measured.local)):
        seconds.setdefault(int(start + i / measured.fps), []).append(i)
    return [[second, round(float(np.mean(measured.local[idx])), 1), round(float(np.mean(measured.camera[idx])), 1)]
            for second, idx in sorted(seconds.items())]


def _busy(curves: dict, vis, m: int) -> np.ndarray:
    """Seconds where something is going on: where on-screen notifications are worth reading."""
    names = [k for k in ("action", "vehicle", "siren", "crash") if k in curves]
    busy = np.max([curves[k] for k in names], axis=0) >= 0.3 if names else np.zeros(m, dtype=bool)
    if vis is not None:
        busy = busy | (vis.vision >= 0.3)
    return busy


def _screen(path: Path, duration: float, cache: Path, cfg: dict, words, busy: np.ndarray, skip: np.ndarray, n: int,
            log, span: Span, cancel, game: games.Game | None = None):
    """OCR where it pays: seconds with speech (subtitles) and around the action (police notifications).

    Real time throughout: `busy` and `skip` (menu seconds, never read) are per second of the recording."""
    ocfg = ocr.settings(cfg.get("ocr", {}))
    if not ocfg.get("enabled", False):
        return None
    try:
        cached = ocr.load_cached(cache, ocfg)
        if cached is not None:
            return cached
        want = np.zeros(n, dtype=bool)
        for word in words:
            t = int(word.start)
            want[max(0, t - 1):min(n, t + 2)] = True
        reach = int(ocfg["around_action_s"])
        for t in np.flatnonzero(busy):
            want[max(0, t - reach):min(n, t + reach + 1)] = True
        found = ocr.scan(path, duration, ocfg, skip, want, log=log, progress=span.counting(), cancel=cancel,
                          mask=game.webcam if game else None)
        ocr.save(cache, found)
        return found
    except video_io.Cancelled:
        raise
    except Exception as error:  # noqa: BLE001 -- text on screen is extra evidence
        log(f"   ⚠️  Reading text on screen skipped: {error}")
        return None


def _text_curve(events: list[dict], n: int, kinds: tuple[str, ...]) -> np.ndarray:
    curve = np.zeros(n)
    for event in events:
        if event["kind"] in kinds:
            t = int(event["t"])
            curve[max(0, t - 2):min(n, t + 3)] = 1.0
    return curve


def _start_on(start: float, end: float, peak: int, times: list[float], clip: dict) -> float:
    """A game pack's `start_on` rule: the game says when something begins (GTA 6: the police start looking
    for you) -- open the clip at the first time it appears before the peak, if it still fits."""
    earlier = [t for t in times if peak - clip["max"] + clip["tail"] <= t <= peak]
    if not earlier:
        return start
    begin = max(0.0, min(earlier) - clip["onset"]["pre_roll_s"])
    return min(start, begin) if end - begin <= clip["max"] else start


_chase_start = _start_on   # its old name


def _relabel(moment: Moment, events: list[dict], rules: list[dict]) -> None:
    """A game pack's `relabel_on` rules: a moment with one of the rule's `from` labels whose span (plus
    `within_s` after it) holds the rule's text event gets the rule's label (GTA 6: a chase the police lost
    -> vehicle / escape)."""
    for rule in rules:
        if moment.label not in rule.get("from", ["vehicle", UNLABELLED]):
            continue
        after = float(rule.get("within_s", 20))
        if any(e["kind"] == rule["text"] and moment.start <= e["t"] <= moment.end + after for e in events):
            moment.label, moment.label2 = rule.get("label", moment.label), rule.get("label2", "")
            moment.explanation = labels.explain(moment.label, moment.label2, moment.evidence)
            return


def _marked(mark: dict, curve, activity, menu_runs, cfg: dict, vis, tl: Timeline | None = None,
            scorer=None) -> Moment | None:
    """The clip before a "clipar agora": it ends just before the phrase, and starts where the action does.

    Everything here is on the gameplay timeline, `mark["t"]` included. `scorer` turns a curve value into a
    score (_scorer); without one, the value against the curve's own maximum."""
    clip, mcfg = cfg["clip"], cfg["markers"]
    end = max(0.0, mark["t"] - 0.3)
    peak = max(0, min(len(curve) - 1, int(end) - 1))
    start, end = _onset(max(0.0, end - mcfg["default_s"]), end, peak, activity,
                        dict(clip, onset=dict(clip["onset"], lookback_s=mcfg["lookback_s"])))
    if vis is not None:
        start, end = _avoid_menus(start, end, peak, menu_runs, clip)
    if tl is not None:
        start, end = tl.clamp(start, end, peak)
    end = min(end, mark["t"] - 0.3)
    if end - start < 3:
        return None
    window = curve[int(start):max(int(start) + 1, int(end))]
    scorer = scorer or _scorer([float(curve.max())], cfg["peaks"])
    score = max(mcfg["min_score"], scorer(float(window.max())))
    moment = Moment(round(start, 2), round(end, 2), float(peak), int(score), [])
    moment.marked = mark["t"]
    return moment


def _snap_cuts(start: float, end: float, cuts: list[float], clip: dict) -> tuple[float, float]:
    """Begin on a shot change and end before one, when one is within reach: no clip opens a second
    before a cut to a new scene or closes a second into one."""
    reach = clip["scene_cut"]["snap_s"]
    near_start = [c for c in cuts if abs(c - start) <= reach]
    if near_start:
        start = min(near_start, key=lambda c: abs(c - start)) + 0.05
    near_end = [c for c in cuts if abs(c - end) <= reach and c - start >= clip["min"]]
    if near_end:
        end = min(near_end, key=lambda c: abs(c - end)) - 0.05
    return round(start, 2), round(end, 2)


def _vision(path: Path, duration: float, cache: Path, cfg: dict, log, span: Span, cancel):
    """The SigLIP 2 pass (M2): embeddings of every sampled frame, cached. None if off or unavailable.

    A failure here never costs the user the audio analysis: it is logged and the
    moments are found from the sound alone, as before.
    """
    if not cfg.get("enabled", False):
        return None
    try:
        cached = vision.load_cached(cache, cfg)
        if cached is not None:
            return cached
        result = vision.embed(path, duration, cfg, log=log, progress=span.counting(), cancel=cancel)
        vision.save(cache, result)
        return result
    except video_io.Cancelled:
        raise
    except Exception as error:  # noqa: BLE001 -- vision is an extra; the sound analysis stands on its own
        log(f"   ⚠️  Visual analysis skipped: {error}")
        return None


def _peaks(curve: np.ndarray, gap: int, floor: float) -> list[int]:
    half = gap // 2
    neighbourhood = np.lib.stride_tricks.sliding_window_view(np.pad(curve, half, constant_values=-1), 2 * half + 1)
    return [int(i) for i in np.flatnonzero((curve >= neighbourhood.max(axis=1)) & (curve >= floor))]


def _window(curve: np.ndarray, peak: int, cfg: dict) -> tuple[float, float]:
    level = curve[peak] * cfg["extent"]
    a = b = peak
    while a > 0 and curve[a - 1] >= level and peak - a < cfg["max"]:
        a -= 1
    while b < len(curve) - 1 and curve[b + 1] >= level and b - peak < cfg["max"]:
        b += 1
    start, end = a - cfg["setup"], b + 1 + cfg["tail"]
    short = cfg["ideal"] - (end - start)
    if short > 0:
        start, end = start - short * 0.7, end + short * 0.3
    excess = (end - start) - cfg["max"]
    if excess > 0:
        trim_start = min(excess, max(0.0, peak - cfg["setup"] - start))
        start, end = start + trim_start, end - (excess - trim_start)
    start, end = max(0.0, start), min(float(len(curve)), end)
    if end - start < cfg["min"]:
        end = min(float(len(curve)), start + cfg["min"])
        start = max(0.0, end - cfg["min"])
    return start, end


def _scorer(peak_values: list[float], cfg: dict):
    """Scores against this recording's own best: its strongest peak is 100 and the others spread below it,
    part by how close they come to it and part (`rank_share`) by their rank among the peaks. A quiet
    recording's best moment is not a 40 because a louder recording would have beaten it."""
    ordered = np.sort(np.asarray(peak_values, dtype=float))
    best = float(ordered[-1]) if len(ordered) else 0.0
    share = float(cfg.get("rank_share", 0.5))

    def score(value: float) -> int:
        if best <= 0:
            return 0
        rank = np.searchsorted(ordered, value, side="right") / len(ordered)
        return int(round(100 * ((1 - share) * min(1.0, value / best) + share * rank)))

    return score


def _utterances(words: list[Word], pause: float) -> list[list[float]]:
    """Speech as [start, end] runs of words with no pause of `pause` seconds or more inside them."""
    spans: list[list[float]] = []
    for word in sorted(words, key=lambda w: w.start):
        if spans and word.start - spans[-1][1] < pause:
            spans[-1][1] = max(spans[-1][1], word.end)
        else:
            spans.append([word.start, word.end])
    return spans


def _clear(a: float, b: float, menus) -> bool:
    """No menu second in [a, b)."""
    return all(mb <= a or ma >= b for ma, mb in menus)


def _tail(moment: Moment, activity: np.ndarray, spans, clip: dict, menus, latest: float) -> float:
    """The end, carried on past the peak while the action stays up, up to `tail_max` seconds after the
    peak, then to the end of the sentence still being said (at most `finish_s` more): a short should not
    stop mid-fight or mid-sentence. Talk alone does not carry it further -- with a chatty microphone that
    would run every clip to its longest."""
    ecfg = clip["edges"]
    end = moment.end
    limit = min(moment.peak + ecfg["tail_max"], moment.start + clip["max"], latest, float(len(activity)))
    while end < limit:
        t = int(end)
        if inside(t, menus) or activity[t] < ecfg["level"]:
            break
        end = min(limit, t + 1.0)
    for a, b in spans:
        if a < end < b and b - end <= ecfg.get("finish_s", 4.0) and b <= limit and _clear(end, b, menus):
            end = b
            break
    return end


def _snap_pauses(start: float, end: float, spans, clip: dict, menus, latest: float,
                 peak: float | None = None) -> tuple[float, float]:
    """Open and close in a pause in the speech (the player's or the game's), never mid-sentence.

    A bound inside a run of speech moves to its nearer side that is within `reach_s`, keeps the clip
    between min and max and does not reach a menu -- and the start stays at least 1 s before the `peak`;
    otherwise it stays where it is."""
    ecfg = clip["edges"]
    reach, pad = ecfg["reach_s"], ecfg["pad_s"]
    for a, b in spans:
        if a < start < b:
            options = [(start - a, max(0.0, a - pad)), (b - start, b + pad)]
            for distance, at in sorted(options):
                if (distance <= reach and clip["min"] <= end - at <= clip["max"]
                        and (peak is None or at <= peak - 1) and _clear(min(at, start), max(at, start), menus)):
                    start = at
                    break
        if a < end < b:
            options = [(b - end, b + pad), (end - a, a - pad)]
            for distance, at in sorted(options):
                if (distance <= reach and at <= latest and clip["min"] <= at - start <= clip["max"]
                        and _clear(min(at, end), max(at, end), menus)):
                    end = at
                    break
    return start, end


def _walls(tl: Timeline, menu_runs: np.ndarray) -> list[tuple[float, float]]:
    """Every menu on the recording an edge may not reach: the detector's (tl.menus) and, for a game without
    one, the runs the zero-shot menu score found (menu_runs, gameplay timeline)."""
    flags = np.r_[0, (tl.expand(menu_runs) >= 0.5).astype(int), 0]
    edges = np.flatnonzero(np.diff(flags))
    return list(tl.menus) + [(float(a), float(b)) for a, b in zip(edges[::2], edges[1::2])]


def _edges(moment: Moment, words: list[Word], activity: np.ndarray, clip: dict, menus, latest: float) -> None:
    """The last edit of a moment's bounds, on the recording, after everything else has moved them: carry
    the end on while the action lasts, then open and close in a pause in the speech. `latest` is the
    latest end allowed (the recording's end, or just before a "clipar agora")."""
    spans = _utterances(words, clip["edges"]["pause_s"])
    if moment.marked is None:
        moment.end = _tail(moment, activity, spans, clip, menus, latest)
    start, end = _snap_pauses(moment.start, moment.end, spans, clip, menus, latest, moment.peak)
    moment.start, moment.end = round(start, 2), round(end, 2)


def _reasons(curves: dict, shares: dict, peak: int, sound_labels: dict, hits: list) -> list[str]:
    lo, hi = max(0, peak - 4), peak + 4
    found = []
    for name in sorted(shares, key=lambda k: -shares[k] * curves[k][lo:hi].max(initial=0)):
        part = curves[name][lo:hi]
        if part.max(initial=0) < 0.5:
            continue
        if name == "keywords":
            found += [f'"{p}"' for t, p in hits if lo <= t < hi and f'"{p}"' not in found]
        elif name in sound_labels:
            label = sound_labels[name][lo + int(part.argmax())].split(",")[0].lower()
            found.append(label)
        else:
            found.append(REASONS[name])
    return list(dict.fromkeys(found))


def _fit(probs: np.ndarray, names: list[str], n: int) -> tuple[np.ndarray, list[str]]:
    """Trim or pad a per-second series to exactly n seconds (the voice track can differ by one)."""
    probs, names = probs[:n], list(names[:n])
    if len(probs) < n:
        probs = np.pad(probs, (0, n - len(probs)))
        names += [""] * (n - len(names))
    return probs, names


def _judge_signals(sounds: dict, vis, tl: Timeline, cfg: dict, loudness_db=None) -> SimpleNamespace:
    """What the AI review's timeline reads, second by second on the real timeline: each sound group's
    probability and AudioSet class, what the picture looks like most (with how strongly), and the level in dB."""
    seen = None
    hidden = set(cfg.get("judge", {}).get("hide_concepts", []))
    if vis is not None and vis.relative:
        names = [k for k in vis.relative if k not in hidden] or list(vis.relative)
        stack = np.stack([vis.relative[k] for k in names])
        strongest = stack.argmax(axis=0)
        phrases = np.array([vis.describe.get(names[i], names[i]) for i in strongest], dtype=object)
        seen = (tl.expand(stack.max(axis=0)), list(tl.expand(phrases, fill="")))
    hidden_phrases = [vis.describe.get(k, k) for k in hidden] if vis is not None else []
    return SimpleNamespace(sounds=sounds, seen=seen, present=float(cfg["labels"]["present"]), loudness_db=loudness_db,
                           hidden=hidden_phrases)


def _listen(samples, voice_samples, mic: bool, cache: Path, log, span: Span, cancel, whisper=None):
    """(sound tags, the reaction's sound tags, (language, words, markers)): the sound tagger (CPU) runs on a
    thread while Whisper transcribes, so neither waits for the other. Each fills half of `span`."""
    done = [0.0, 0.0]

    def half(i: int) -> Span:
        def report(step: int, steps: int) -> None:
            done[i] = step / steps
            span.at(sum(done) / 2)
        return Span(report)

    tags_span, words_span = half(0), half(1)
    stopped = threading.Event()

    def check() -> None:   # the tagger's stop button: the run's, or Whisper failing
        if stopped.is_set():
            raise video_io.Cancelled("Stopped: the transcription failed.")
        if cancel is not None:
            cancel.check()

    tag_cancel = SimpleNamespace(check=check)

    def tag():
        tagged = _sounds(samples, cache, log, tags_span.slice(0, 0.8 if mic else 1), tag_cancel)
        reaction_tags = tagged
        if mic:   # the shouts and laughs that count are the player's
            (cache / "voice").mkdir(exist_ok=True)
            reaction_tags = _sounds(voice_samples, cache / "voice", log, tags_span.slice(0.8, 1), tag_cancel)
        tags_span.done()
        return tagged, reaction_tags

    pool = ThreadPoolExecutor(1)
    tagging = pool.submit(tag)
    try:
        heard = _speech(voice_samples, cache, log, words_span, cancel, whisper)
        words_span.done()
        return (*tagging.result(), heard)
    except BaseException:
        stopped.set()   # Whisper failed (or the run was cancelled): the tagger stops at its next second
        raise
    finally:
        pool.shutdown(wait=True)


def _weights(cfg: dict, voice_mode: str, learned: dict[str, float]) -> dict[str, float]:
    """The fusion weights for this recording: the shout/laugh detector counts for less when no player voice
    was heard (it is then the game's -- `voice.no_voice_reaction`), and what the channel learned
    (learning.weights, 1.0 for anything it has not) multiplies each one."""
    weights = dict(cfg["weights"])
    if voice_mode == "none":
        weights["reaction"] = weights.get("reaction", 0.0) * cfg["voice"]["no_voice_reaction"]
    return {k: w * float(learned.get(k, 1.0)) for k, w in weights.items()}


def _event(moment: Moment) -> str:
    """What kind of moment it is, for learning.bonus: the AI review's event, else the label."""
    return str((moment.ai or {}).get("event") or moment.label).strip().lower()


def fuse(curves: dict[str, np.ndarray], cfg: dict,
         suppress: np.ndarray | None = None) -> tuple[np.ndarray, dict[str, float]]:
    """The hype curve: weighted curves, a bonus where several agree, smoothed.

    A curve whose weight is 0 (or missing) takes no part at all, so adding a new
    signal at weight 0 leaves the result exactly as it was.
    """
    weights = {k: cfg["weights"].get(k, 0.0) for k in curves}
    used = {k: w for k, w in weights.items() if w > 0}
    total = sum(used.values())
    shares = {k: w / total for k, w in used.items()}
    combined = sum(shares[k] * curves[k] for k in used)
    agreeing = sum((curves[k] >= 0.5).astype(float) for k in used if shares[k] >= 0.08)
    combined = combined * (1 + cfg["agreement_bonus"] * np.maximum(0, agreeing - 1))
    if suppress is not None:
        combined = combined * (1 - np.clip(suppress, 0, 1))
    return signals.smooth(signals.clip01(combined), cfg["smooth_sigma"]), shares


def _menus(seen, n: int, game: games.Game, cfg: dict, log) -> tuple[np.ndarray | None, np.ndarray | None]:
    """(per-second probability, menu mask) from the game's menu detector; (None, None) when there is none.

    Without one the zero-shot menu score keeps doing what it did before menus were removed: pushing the score
    down and keeping clip edges off menus."""
    mcfg = cfg.get("menus", {})
    if seen is None or not game.menus or not mcfg.get("enabled", True):
        return None, None
    try:
        detector = menus.load(game.menus)
    except menus.DetectorMismatch as error:
        log(f"   ⚠️  Menus not removed: {error}")
        return None, None
    if detector is None:
        log(f"   ⚠️  Menus not removed: no menu detector for {game.name} in this build")
        return None, None
    return menus.detect(seen, n, detector, mcfg)


def _trust_menus(menu_mask: np.ndarray | None, cfg: dict, log) -> bool:
    """False when the menu detector calls more than `menus.max_share` of the recording a menu: it has
    not seen this view (a strategy or commander view, a top-down mode), and taking it all out would leave
    nothing. Then menus are only scored down, as for a game without a detector."""
    if menu_mask is None or len(menu_mask) == 0:
        return True
    share = float(np.mean(menu_mask))
    if share <= float(cfg.get("menus", {}).get("max_share", 0.6)):
        return True
    log(f"   🗺️  The menu detector sees menus in {share:.0%} of this recording — it doesn't know this view, "
        "so menus are only scored down")
    return False


def _trust_zero_shot(menu: np.ndarray, cfg: dict, log) -> bool:
    """False when the zero-shot menu score calls more than `menus.max_share` of the recording a menu
    (seconds at or above visual.menu_run.level): the same unknown view as in _trust_menus, and scoring it
    all down would leave no moments. Then nothing counts as a menu for this recording."""
    if len(menu) == 0:
        return True
    share = float(np.mean(menu >= float(cfg["visual"]["menu_run"]["level"])))
    if share <= float(cfg.get("menus", {}).get("max_share", 0.6)):
        return True
    log(f"   🗺️  The picture looks like a menu in {share:.0%} of this recording — this view is the game itself, "
        "so nothing is treated as a menu")
    return False


def _bridge_joins(curves: dict[str, np.ndarray], joins: list[int]) -> None:
    """The first second after a menu is the menu closing -- a blurred picture fading back, the game's
    sound returning with the unpause swoosh -- and every detector reads it as "louder than usual" or
    "something on screen". It takes the lower of its neighbours' values, so it never makes a peak alone."""
    for curve in curves.values():
        for j in joins:
            if 0 <= j < len(curve):
                around = [curve[k] for k in (j - 1, j + 1) if 0 <= k < len(curve)]
                if around:
                    curve[j] = min(curve[j], min(around))


def _title_language(choice: str, player_words: list, language_detected: str) -> str:
    """The language the AI writes in: the one picked, or ("auto") the one the player speaks most."""
    if choice in judge.LANGUAGES:
        return choice
    counts: dict[str, int] = {}
    for word in player_words:
        lang = (word.lang or language_detected or "")[:2]
        counts[lang] = counts.get(lang, 0) + 1
    spoken = [k for k in sorted(counts, key=lambda k: -counts[k]) if k in judge.LANGUAGES]
    return spoken[0] if spoken else "en"


def _to_real(moment: Moment, tl: Timeline) -> None:
    """A moment found on the gameplay timeline, moved onto the recording. A bound at a join stays on the
    gameplay side of the menu: the start after it, the end before it."""
    if not tl.cut:
        return
    moment.start = round(tl.to_real(moment.start), 2)
    moment.end = round(tl.to_real(moment.end, end=True), 2)
    moment.peak = float(tl.to_real(moment.peak))
    for evidence in moment.evidence:
        evidence.at = round(tl.to_real(evidence.at), 2)


def _settle(moment: Moment, tl: Timeline) -> None:
    """After the real-time edits (AI review, shot changes): never across a long menu, never opening or
    closing on a menu second."""
    if not tl.cut:
        return
    moment.start, moment.end = tl.clamp_real(moment.start, moment.end, moment.peak)
    for a, b in tl.menus:
        if a <= moment.start < b:
            moment.start = float(b)
        if a < moment.end <= b:
            moment.end = float(a)


def find_moments(path: Path, **options) -> Analysis:
    """Find the best moments of a recording.

    Order: sound -> speech -> picture -> menus -> text on screen (only where
    someone speaks or something happens) -> whose voice it is -> curves ->
    candidates -> labels -> motion -> AI review. `review_skip` (a
    threading.Event) ends the AI review early and keeps what it has.

    `language` is what the AI writes titles and descriptions in ("pt", "en", "it"), or "auto" for the
    language the player speaks. With `min_ai`, every candidate is reviewed and only those the AI scores at
    least that (0-10) are returned -- moments it did not get to are dropped, "clipar agora" ones always stay.

    `game` is an id from config/games.json (None: the default game). For a game
    with a menu detector, the menu seconds are taken out first and the moments
    are found on the gameplay timeline (timeline.py), then moved back onto the
    recording: a quick map check no longer splits the action around it.

    Options, by keyword (see _find_moments): track, voice_track, game, language, min_ai, log, progress,
    cancel, fresh, review_skip.
    """
    whisper = speech.Whisper(log=options.get("log", _ignore))   # loaded once (on first use) for every transcript
    try:
        return _find_moments(path, whisper, **options)
    finally:
        whisper.close()   # a failed analysis frees the GPU too


def _find_moments(
    path: Path,
    whisper: speech.Whisper,
    *,
    track: int = 0,
    voice_track: int | None = None,
    game: str | None = None,
    language: str = "auto",
    min_ai: float | None = None,
    log=_ignore,
    progress=_ignore,
    cancel: video_io.Canceller | None = None,
    fresh: bool = False,
    review_skip=None,
) -> Analysis:
    """The body of find_moments; `whisper` is closed by it."""
    profile = games.get(game)
    cfg = games.moments_config(profile.id)   # config/moments.json with the game pack's overrides
    cancel = cancel or video_io.Canceller()
    whole = Span(progress)

    log(f"🎮 {path.name} · {profile.name}")
    samples = audio.load(path, track, cancel)
    duration = len(samples) / audio.SAMPLE_RATE
    n = int(np.ceil(duration))
    log(f"   ⏱️  {n // 60}m{n % 60:02d}s of audio")
    if voice_track is None and "voice" in cfg:
        tracks = audio.track_count(path)
        if tracks > 1:
            voice_track = voice.pick_track(path, tracks, duration, cfg["voice"], log, cancel)
    voice_index = track if voice_track is None else voice_track
    mic = voice_index != track          # the player's microphone has its own track
    cache = _cache_dir(path, track, voice_index)
    if fresh and cache.is_dir():
        for file in cache.iterdir():
            if file.is_file():
                file.unlink()
    library.remember(path, profile.id)
    cache.mkdir(parents=True, exist_ok=True)
    voice_samples = audio.load(path, voice_index, cancel) if mic else samples
    waveform = {"rate": 20, "game": signals.envelope(samples, 20),
                "voice": signals.envelope(voice_samples, 20) if mic else None}
    whole.at(0.05)

    split = 0.45 if mic else 0.55     # a separate microphone: the game track is transcribed too
    tagged, reaction_tags, (language_code, words, marks) = _listen(samples, voice_samples, mic, cache, log,
                                                                   whole.slice(0.05, split), cancel, whisper)
    seen = _vision(path, duration, cache, cfg.get("vision", {}), log, whole.slice(0.55, 0.72), cancel)

    # -- the gameplay timeline: everything below works on it until the moments are moved back -----------
    menu_prob, menu_mask = _menus(seen, n, profile, cfg, log)
    if not _trust_menus(menu_mask, cfg, log):   # a view the detector never saw: fall back to the zero-shot score
        menu_prob = menu_mask = None
    tl = Timeline.build(n, menu_mask, float(cfg.get("menus", {}).get("join_max_s", 60)))
    m = tl.m
    if m == 0:   # nothing but menus: nothing to clip
        log("   🗺️  The whole recording is menus and maps: no moments")
        whole.done()
        return Analysis(path, duration, language_code, [], [0.0] * n, cache, {"menu": menu_mask.astype(float).tolist()},
                        None, markers=marks, menus=[[a, b] for a, b in tl.menus], game=profile.id,
                        waveform=waveform)
    if tl.cut:
        log(f"   🗺️  {clock(n - m)} of menus and maps taken out ({len(tl.menus)} times"
            + (f", {len(tl.long_menus)} longer than {cfg['menus']['join_max_s']:g} s" if tl.long_menus else "")
            + ")")
    g_seen = tl.embeddings(seen)
    vis = _visual(g_seen, m, cfg, log, zero_shot_menus=menu_mask is None, game=profile.id) if m else None
    if vis is not None and menu_mask is None and not _trust_zero_shot(vis.menu, cfg, log):
        vis.menu = np.zeros_like(vis.menu)   # a view it never saw: no menus at all, rather than no moments
    if vis is not None:
        for join in tl.joins:   # the picture jumps where a menu was taken out: that is not news
            vis.novelty[join:join + 3] = 0.0

    groups = {name: sounds.group(reaction_tags if name == "reaction" else tagged, names)
              for name, names in sounds.groups_for(cfg).items()}
    groups = {name: _fit(probs, names, n) for name, (probs, names) in groups.items()}
    heard_by_second = dict(groups)   # on the real timeline, for the AI review's timeline
    groups = {name: (tl.condense(probs), tl.condense(names)) for name, (probs, names) in groups.items()}
    action = np.maximum(groups["gunfire"][0], groups["explosion"][0])
    dens = sounds.density_settings(cfg)
    if dens["weight"] > 0:   # sustained fire counts for more than one loud bang
        action = (1 - dens["weight"]) * action + dens["weight"] * sounds.density(
            groups["gunfire"][0], dens["window_s"], dens["threshold"])
    action_labels = [g if a >= e else x for a, e, g, x in
                     zip(groups["gunfire"][0], groups["explosion"][0], groups["gunfire"][1], groups["explosion"][1])]
    game_db = signals.loudness_db(samples, n)                            # real timeline, dB
    loudness_db = signals.loudness_db(voice_samples, n) if mic else game_db   # the AI review's "loud +N dB"
    curves = {
        "loudness": signals.loudness(tl.condense(game_db), cfg["loudness"]),
        "reaction": signals.reaction(groups["reaction"][0], cfg["reaction"]),
        "action": signals.action(action, cfg["action"]),
    }
    if mic:   # the player getting loud, against the microphone's own usual level
        curves["voice"] = signals.loudness(tl.condense(loudness_db), cfg["loudness"])
    for name in RELATIVE_GROUPS:
        curves[name] = signals.action(groups[name][0], cfg["action"])
    menu_runs = np.zeros(m)
    if vis is not None and menu_mask is None:
        menu_runs = _runs(vis.menu >= cfg["visual"]["menu_run"]["level"], int(cfg["visual"]["menu_run"]["seconds"]))

    skip = menu_mask if menu_mask is not None else tl.expand(menu_runs)
    screen = _screen(path, duration, cache, cfg, words, tl.expand(_busy(curves, vis, m), False), skip, n, log,
                     whole.slice(0.72, 0.8), cancel, profile)
    if voice_track is not None:
        heard = voice.Voice("track", voice_track, player_words=list(words),
                            game_words=_game_speech(samples, cache, log, whole.slice(split, 0.55), cancel, whisper),
                            detail=f"your microphone, on track {voice_track + 1}")
    else:
        subtitles = screen.subtitle_seconds(n) if screen is not None else np.zeros(n)
        heard = voice.attribute(words, subtitles, cfg["voice"])
    whisper.close()   # the transcripts are done: the AI review needs the GPU memory
    log(f"   🎙️  Voice: {heard.detail}")

    g_player = tl.words(heard.player_words)
    g_game = tl.words(heard.game_words)
    title_language = _title_language(language, heard.player_words, language_detected=language_code)
    hits: list = []
    # Reaction words of the chosen language only ("caraca" means nothing in an English stream).
    phrases = {p: w for lang, table in cfg["keywords"].items()
               if lang == title_language or title_language not in cfg["keywords"] for p, w in table.items()}
    if g_player:
        curves["speech"] = signals.speech(g_player, m, cfg["speech"])
        curves["keywords"], hits = signals.keywords(g_player, m, phrases)
    if g_game:
        curves["dialogue"] = signals.dialogue(g_game, m, tl.condense(game_db), cfg["dialogue"])
    relabel_rules = games.rules(profile.id, "relabel_on")
    text_events = tl.events(screen.events) if screen is not None else []
    if text_events:
        curves["text"] = _text_curve(text_events, m, ("achievement", "failure", *(r["text"] for r in relabel_rules)))

    suppress = None
    if vis is not None:
        curves["vision"] = vis.vision
        curves["novelty"] = vis.novelty * (1 - vis.menu)
        if menu_mask is None:
            suppress = cfg["visual"]["suppress"] * vis.menu
    _bridge_joins(curves, tl.joins)
    onset_names = [k for k in cfg["clip"]["onset"]["signals"] if k in curves]
    activity = np.max([curves[k] for k in onset_names], axis=0) if onset_names and m else np.zeros(m)
    curves["contrast"] = signals.contrast(activity, cfg["contrast"]["window_s"], cfg["contrast"]["span"])
    weights = _weights(cfg, heard.mode, learning.weights(profile.id))
    curve, shares = fuse(curves, dict(cfg, weights=weights), suppress) if m else (np.zeros(0), {})
    sound_labels = {"reaction": groups["reaction"][1], "action": action_labels,
                    **{name: groups[name][1] for name in RELATIVE_GROUPS}}
    if vis is not None:
        names = list(vis.relative)
        strongest = np.argmax(np.stack([vis.relative[k] for k in names]), axis=0)
        sound_labels["vision"] = [vis.describe.get(names[i], names[i]) for i in strongest]
    ctx = SimpleNamespace(groups=groups, curves=curves, hits=hits, phrases=phrases, cfg=cfg, vis=vis,
                          text_events=text_events, cache=cache)

    start_texts = {r["text"] for r in games.rules(profile.id, "start_on")}
    start_times = [e["t"] for e in text_events if e["kind"] in start_texts]
    peaks = _peaks(curve, cfg["peaks"]["min_gap"], cfg["peaks"]["floor"]) if m else []
    on_menu = [p for p in peaks if vis is not None and vis.menu[p] >= cfg["visual"]["skip_menu_peaks"]]
    peaks = [p for p in peaks if p not in set(on_menu)]   # a menu, map or pause screen, however loud
    skipped = len(on_menu)
    scorer = _scorer([float(curve[p]) for p in peaks] or [float(curve.max()) if m else 0.0], cfg["peaks"])
    candidates = []
    for peak in peaks:
        start, end = _onset(*_window(curve, peak, cfg["clip"]), peak, activity, cfg["clip"])
        start = _start_on(start, end, peak, start_times, cfg["clip"])
        if vis is not None:
            start, end = _avoid_menus(start, end, peak, menu_runs, cfg["clip"])
        start, end = tl.clamp(start, end, peak)
        if vis is not None and end - start < cfg["clip"]["min"] * 0.8:
            skipped += 1
            continue  # squeezed between menus: too short to be worth a short
        moment = Moment(round(start, 2), round(end, 2), float(peak), scorer(float(curve[peak])),
                        _reasons(curves, shares, peak, sound_labels, hits))
        _label(moment, ctx)
        candidates.append(moment)

    said: dict[int, float] = {}   # id(moment) -> the real second "clipar agora" was said
    for mark in marks:
        moment = (_marked(dict(mark, t=tl.to_gameplay(mark["t"])), curve, activity, menu_runs, cfg, vis, tl, scorer)
                  if m else None)
        if moment is not None:
            said[id(moment)] = mark["t"]
            moment.reasons = ['said "clipar agora"'] + _reasons(curves, shares, int(moment.peak), sound_labels, hits)
            _label(moment, ctx)
            candidates.append(moment)

    moments: list[Moment] = []
    # A moment the player marked always survives an overlap; then the strongest wins.
    for moment in sorted(candidates, key=lambda c: (c.marked is None, -c.score)):
        if all(moment.end <= k.start or moment.start >= k.end for k in moments):
            moments.append(moment)
    if vis is not None:
        moments = _dedupe(moments, g_seen.per_second(m), cfg, tl)
        for moment in moments:
            _label(moment, ctx)
            if _lead_in(moment, vis, cfg, len(curve)):
                moment.start, moment.end = tl.clamp(moment.start, moment.end, moment.peak)
                _label(moment, ctx)
        _motion(path, moments, ctx, log, whole.slice(0.8, 0.84), cancel, tl)
    for moment in moments:
        moment.detector_score = moment.score
        _relabel(moment, text_events, relabel_rules)

    # -- back on the recording ------------------------------------------------------------------------
    for moment in moments:
        _to_real(moment, tl)
        if id(moment) in said:
            moment.marked = said[id(moment)]

    review = None
    if cfg.get("judge", {}).get("enabled", False) and moments:
        jcfg = dict(cfg["judge"], game=profile.judge_name, language=title_language,
                    cache_tag=("" if profile.id == games.default_id() else f"-{profile.id}")
                    + ("" if title_language == "pt" else f"-{title_language}"))
        review = judge.review(path, duration, moments, heard, screen, jcfg, cache, menus=tl.menus, log=log,
                              progress=whole.slice(0.84, 0.995).counting(), cancel=cancel, skip=review_skip,
                              signals=_judge_signals(heard_by_second, vis, tl, cfg, loudness_db),
                              note=learning.note(profile.id))
    if min_ai is not None and review is not None:
        reviewed = sum(1 for k in moments if k.ai and k.ai.get("score") is not None)
        moments = [k for k in moments if k.marked is not None
                   or (k.ai and k.ai.get("score") is not None and float(k.ai["score"]) >= min_ai)]
        review.update(min_ai=min_ai, kept=len(moments), candidates=reviewed)
        log(f"   🎯 {len(moments)} moments with AI score ≥ {min_ai:g}")
    for moment in moments:   # what worked on this channel before (learning.py): 0 until there is data
        moment.score = int(max(0, min(100, round(moment.score + learning.bonus(profile.id, _event(moment))))))
    if seen is not None:
        cuts = visual.scene_cuts(seen, cfg["clip"]["scene_cut"]["threshold"])
        for moment in moments:
            moment.start, moment.end = _snap_cuts(moment.start, moment.end, cuts, cfg["clip"])
    spoken = list(words) + (list(heard.game_words) if heard.mode == "track" else [])
    real_activity = tl.expand(activity)
    walls = _walls(tl, menu_runs)
    for moment in moments:
        if moment.marked is not None:
            moment.end = min(moment.end, moment.marked - 0.3)
        _settle(moment, tl)
        latest = duration if moment.marked is None else moment.marked - 0.3
        _edges(moment, spoken, real_activity, cfg["clip"], walls, latest)   # last: nothing moves them after
    moments.sort(key=lambda k: -k.score)   # marked moments are always kept, ranked like the rest
    whole.done()
    log(f"   ✨ {len(moments)} moments")

    shown = {k: tl.expand(v).round(4).tolist() for k, v in curves.items()}
    summary = None
    if seen is not None:
        summary = {"frames": seen.frames, "fps": seen.fps, "provider": seen.provider, "seconds": round(seen.seconds, 1)}
    if menu_mask is not None:
        shown["menu"] = menu_mask.astype(float).tolist()
        summary.update(menu_seconds=int(menu_mask.sum()), menu_skipped=skipped, menus_cut=len(tl.menus),
                       menu_detector=profile.menus)
    elif vis is not None:
        shown["menu"] = vis.menu.round(3).tolist()
        summary["menu_seconds"] = int((vis.menu >= 0.5).sum())
        summary["menu_skipped"] = skipped
    if screen is not None and summary is not None:
        summary["text_events"] = len(text_events)
    return Analysis(path, duration, language_code, moments, tl.expand(curve).round(4).tolist(), cache, shown, summary,
                    voice=heard.summary(), review=review, player_words=list(heard.player_words),
                    game_words=list(heard.game_words), markers=marks, menus=[[a, b] for a, b in tl.menus], game=profile.id,
                    waveform=waveform, title_language=title_language, min_ai=min_ai)

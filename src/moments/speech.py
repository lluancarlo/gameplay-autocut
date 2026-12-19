from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from .. import video_io
from . import models
from .audio import SAMPLE_RATE

LANGUAGES = ("en", "it", "pt")
GPU_MODEL, CPU_MODEL = "large-v3-turbo", "small"


@dataclass
class Word:
    start: float
    end: float
    text: str
    lang: str = ""   # the language of its passage, when it differs from the recording's main one or was checked


def _load_model(device: str, log):
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("HF_HUB_VERBOSITY", "error")
    from faster_whisper import WhisperModel

    name, compute, size = (GPU_MODEL, "float16", "1.6 GB") if device == "cuda" else (CPU_MODEL, "int8", "0.5 GB")
    root = models.models_dir() / "whisper"
    if not any(root.glob(f"*{name}*")):
        log(f"   ⬇️  Downloading Whisper {name} ({size}, once)…")
    log(f"   🗣️  Whisper {name} on {device.upper()}")
    return WhisperModel(name, device=device, compute_type=compute, download_root=str(root))


def _language(model, samples: np.ndarray) -> str:
    _lang, _prob, scores = model.detect_language(samples, vad_filter=True, language_detection_segments=4)
    allowed = {code: prob for code, prob in scores if code in LANGUAGES}
    return max(allowed, key=allowed.get)


class Whisper:
    """Whisper for one analysis: loaded the first time it is needed and reused by every transcribe() given it.
    Drop it (or close()) when the transcripts are done: the AI review needs the GPU memory."""

    def __init__(self, log) -> None:
        self.log = log
        self.model = None
        self.name = ""          # the model that runs: GPU_MODEL, or CPU_MODEL when the GPU did not work
        self.fallback = False   # True when the GPU was tried and failed

    def language(self, samples: np.ndarray) -> str:
        """The recording's language, loading the model on the GPU if it can (the CPU if not)."""
        if self.model is not None:
            return _language(self.model, samples)
        try:
            if not models.ensure_cuda(self.log):
                raise RuntimeError("no NVIDIA GPU")
            models.enable_cuda()
            self.model, self.name = _load_model("cuda", self.log), GPU_MODEL
            return _language(self.model, samples)
        except (RuntimeError, OSError, ValueError) as error:
            self.log(f"   ⚠️  GPU unavailable ({error}); using the CPU")
            self.fallback = self.fallback or best_model() == GPU_MODEL
            self.model, self.name = _load_model("cpu", self.log), CPU_MODEL
            return _language(self.model, samples)

    def close(self) -> None:
        self.model = None


def best_model() -> str:
    """The Whisper model this computer would use: GPU_MODEL with an NVIDIA GPU, else CPU_MODEL. Loads nothing."""
    try:
        import ctranslate2

        return GPU_MODEL if ctranslate2.get_cuda_device_count() > 0 else CPU_MODEL
    except Exception:  # noqa: BLE001 -- no runtime: no GPU
        return CPU_MODEL


def words_file(cache: Path, stem: str, model: str) -> Path:
    """Where a transcript is kept: the model is in the name, so a CPU transcript is redone once the GPU works."""
    return cache / f"{stem}-{model}.json"


def load_words(cache: Path, stem: str) -> dict | None:
    """A transcript saved by save_words (or by an older build as `<stem>.json`), when it is as good as what this
    computer would make now; None means transcribe again. Kept: one by the best model; a CPU one when the GPU
    failed last time (it would fail again); an old unnamed one as it is (older builds reused it on every computer,
    and it was made by the best model there)."""
    best = best_model()
    tries = [words_file(cache, stem, best)]
    if best != CPU_MODEL:
        tries.append(words_file(cache, stem, CPU_MODEL))
    tries.append(cache / f"{stem}.json")
    for file in tries:
        if not file.is_file():
            continue
        data = json.loads(file.read_text(encoding="utf-8"))
        if data.get("model", best) == best or data.get("fallback"):
            data["words"] = [Word(**w) for w in data["words"]]
            return data
    return None


def save_words(cache: Path, stem: str, data: dict, whisper: Whisper) -> Path:
    """Keep a transcript ({"words": [Word...], plus anything else}) under the name of the model that made it."""
    file = words_file(cache, stem, whisper.name or best_model())
    out = dict(data, words=[asdict(w) for w in data["words"]], model=whisper.name or best_model(),
               fallback=whisper.fallback)
    file.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return file


def transcribe(samples: np.ndarray, log, progress, cancel: video_io.Canceller,
               markers: bool = True, whisper: Whisper | None = None) -> tuple[str, list[Word], list[dict]]:
    """The language, the words, and the "clipar agora" markers (none looked for without `markers`).

    `whisper`: the analysis's Whisper, loaded once for all its transcripts; None loads one for this call."""
    whisper = whisper or Whisper(log)
    language = whisper.language(samples)
    model = whisper.model
    log(f"   🌐 Language: {language}")

    total = len(samples) / SAMPLE_RATE
    segments, _info = model.transcribe(samples, language=language, word_timestamps=True, vad_filter=True,
                                       beam_size=5, condition_on_previous_text=False)
    words, passages = [], []
    for segment in segments:
        cancel.check()
        words += [Word(w.start, w.end, w.word.strip(), language) for w in segment.words or [] if w.word.strip()]
        passages.append((segment.start, segment.end))
        progress(int(segment.end), int(total) + int(total) // 5)
    words = _second_language(model, samples, language, words, passages, log, cancel)
    marks = find_markers(model, samples, words, cancel) if markers else []
    if marks:
        log(f"   📌 {len(marks)} \"clipar agora\" marker{'s' if len(marks) != 1 else ''}")
    progress(int(total), int(total))
    return language, words, marks


def _passages(spans: list[tuple[float, float]], gap: float = 2.0, longest: float = 20.0) -> list[tuple[float, float]]:
    """Whisper's segments joined into passages of at most `longest` seconds."""
    out: list[list[float]] = []
    for start, end in spans:
        if out and start - out[-1][1] <= gap and end - out[-1][0] <= longest:
            out[-1][1] = end
        else:
            out.append([start, end])
    return [(a, b) for a, b in out]


def _second_language(model, samples, language: str, words: list[Word], spans, log, cancel) -> list[Word]:
    """Find passages spoken in another language and transcribe them in it.

    A recording is transcribed in one language, but a Brazilian streamer over an
    English-speaking game is two: the player's Portuguese would come out as
    nonsense English. Each passage gets its own language check; passages that
    are clearly another allowed language are transcribed again in it, and every
    word keeps its passage's language -- which is also how the player's voice is
    told apart from the game's (voice.py).
    """
    redone = 0
    for start, end in _passages(spans):
        cancel.check()
        a, b = int(start * SAMPLE_RATE), int(max(end, start + 2.0) * SAMPLE_RATE)
        chunk = samples[a:b]
        if len(chunk) < SAMPLE_RATE:
            continue
        _lang, _prob, scores = model.detect_language(chunk, language_detection_segments=1)
        allowed = {code: prob for code, prob in scores if code in LANGUAGES}
        other = max(allowed, key=allowed.get)
        if other == language or allowed[other] < 0.7:
            continue
        segments, _info = model.transcribe(chunk, language=other, word_timestamps=True, vad_filter=False,
                                           beam_size=5, condition_on_previous_text=False)
        fresh = [Word(start + w.start, start + w.end, w.word.strip(), other)
                 for s in segments for w in s.words or [] if w.word.strip()]
        words = [w for w in words if not start <= w.start < end] + fresh
        redone += 1
    if redone:
        log(f"   🌐 {redone} passages in another language transcribed again")
    return sorted(words, key=lambda w: w.start)


# "clipar agora", and how Whisper tends to hear it: "clipa agora", "clip agora", "clipe a gora"...
MARKER = re.compile(r"\b(?:cli+p\w*|clicar)\s+(?:\w+\s+)?a?\s?gora\b")
# In an English transcript the phrase comes out as English-ish words; these are worth a second listen.
SUSPECT = re.compile(r"^(cli+p\w*|clipper|click\w*|agora|gora|a?gor+a)$")


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return re.sub(r"[^a-z0-9 ]", "", "".join(c for c in text if not unicodedata.combining(c)))


def _matches(words: list[Word]) -> list[tuple[float, float]]:
    """(start, end) of every 'clipar agora' in a run of words."""
    plain = [_plain(w.text) for w in words]
    found, i = [], 0
    while i < len(words):
        for size in (2, 3, 4):
            if i + size > len(words):
                break
            if MARKER.fullmatch(" ".join(p for p in plain[i:i + size] if p)):
                found.append((words[i].start, words[i + size - 1].end))
                i += size - 1
                break
        i += 1
    return found


def find_markers(model, samples: np.ndarray, words: list[Word], cancel: video_io.Canceller) -> list[dict]:
    """Every time the player said "clipar agora": [{"t": start, "end": end}].

    Found directly in Portuguese passages. In an English transcript (GTA's
    dialogue) the phrase is usually misheard as English, so any word that looks
    like "clip..." or "agora" gets its few seconds transcribed again in
    Portuguese to check.
    """
    marks = [{"t": round(a, 2), "end": round(b, 2)} for a, b in _matches(words)]
    checked: list[float] = []
    for word in words:
        if word.lang == "pt" or not SUSPECT.match(_plain(word.text)):
            continue
        if any(abs(word.start - m["t"]) < 4 for m in marks) or any(abs(word.start - c) < 3 for c in checked):
            continue
        cancel.check()
        checked.append(word.start)
        a = max(0.0, word.start - 2.5)
        chunk = samples[int(a * SAMPLE_RATE):int((word.start + 3.0) * SAMPLE_RATE)]
        segments, _info = model.transcribe(chunk, language="pt", word_timestamps=True, vad_filter=False,
                                           beam_size=5, condition_on_previous_text=False)
        again = [Word(a + w.start, a + w.end, w.word.strip(), "pt") for seg in segments for w in seg.words or []
                 if w.word.strip()]
        for start, end in _matches(again):
            marks.append({"t": round(start, 2), "end": round(end, 2)})
    marks.sort(key=lambda m: m["t"])
    return [m for i, m in enumerate(marks) if i == 0 or m["t"] - marks[i - 1]["t"] > 4]

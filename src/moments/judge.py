"""AI review of the best candidates: a local vision-language model watches each one and judges it.

Fully offline. llama.cpp's `llama-server` (Vulkan build, MIT) runs as its own
process -- none of its DLLs share our process -- serving Qwen3-VL-4B-Instruct
(Apache-2.0, Q4_K_M, 2.5 GB + 0.45 GB vision projector) on 127.0.0.1.

For every candidate, strongest first, it gets a DOSSIER: frames spread over the
moment (starting a little before it), the player's words, the game's dialogue
(subtitles and transcript), the notifications read on screen, the sounds and
what the picture looked like. It answers in JSON: a 0-10 score, the event, a
title and a one-line description for the short, and where the action really
starts. The number reviewed scales with the recording's length; `skip` (a
threading.Event) ends the review early and keeps what is done.

Menus are never shown to it: when a clip spans a menu the analysis took out
(timeline.py), its frames come from the gameplay pieces only, the seconds it is
told count gameplay only, and its answers are mapped back through the pieces.
"""

from __future__ import annotations

import base64
import json
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import numpy as np

from .. import video_io
from . import models
from .timeline import inside, subtract

RUNTIME = {
    "name": "llama.cpp b12645 (Vulkan)",
    "url": "https://github.com/ggml-org/llama.cpp/releases/download/b12645/llama-b12645-bin-win-vulkan-x64.zip",
    "sha256": "5284ca8ed5064c3b401f936d1348116e215c334cf89e473e23b52e906a5cf6bd",
    "size_mb": 39,
    "licence": "MIT",
}
MODELS = {
    "4b": {
        "name": "Qwen3-VL-4B-Instruct",
        "repo": "Qwen/Qwen3-VL-4B-Instruct-GGUF",
        "revision": "1cd86afb9a95c410a6038ab3b40d8b578c892266",
        "files": {
            "Qwen3VL-4B-Instruct-Q4_K_M.gguf": "66358cb18bb6b3b1b6675aa412c7a88ef01d228f481184d13668e5201c730a0a",
            "mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf": "30ba2c7dd3127a4561b6cba9d13d0f711c91bdb38742e2f56d73c8cb596bd06d",
        },
        "size_mb": 2950,
        "licence": "Apache-2.0",
    },
    "8b": {
        "name": "Qwen3-VL-8B-Instruct",
        "repo": "Qwen/Qwen3-VL-8B-Instruct-GGUF",
        "revision": "f982a07559d4a2f6c8744d840bf6fccab30eea96",
        "files": {
            "Qwen3VL-8B-Instruct-Q4_K_M.gguf": "67d1659bfe71b89d50b45a4ad1a9e5b997e5bb16ce5da66a6a6167abd569e9e2",
            "mmproj-Qwen3VL-8B-Instruct-Q8_0.gguf": "c6ba85508d82f42590e6eb77d5340369ab6fecf107a7561d809523d8aa5f3bfd",
        },
        "size_mb": 5780,
        "licence": "Apache-2.0",
    },
}
MODEL = MODELS["4b"]
PROMPT_VERSION = "v9"   # part of the cache key: a new prompt is a new review (v4: the uncritical first try;
                        # v5: no loudness or motion in the timeline; v6: showed "a building collapsing";
                        # v7: answers drifted with the previous request, llama.cpp prompt cache;
                        # v8: frame numbers; v9: a hook score, the channel note, pairs read the dossier)


def model_for(cfg: dict) -> dict:
    return MODELS.get(cfg.get("model", "4b"), MODEL)


def model_id(model: dict) -> str:
    return model["name"].lower().replace("-", "") + "-q4km-" + PROMPT_VERSION
EVENTS = ("chase", "escape", "crash", "shootout", "explosion", "stunt", "funny", "fail", "death", "arrest",
          "mission", "exploration", "dialogue", "other")
SCHEMA = {
    "type": "object",
    # The order is the order the model writes in: what it sees and why, THEN the score. A small model that
    # writes the number first commits to it and argues for it afterwards.
    "properties": {
        "what_happens": {"type": "string"},
        "why": {"type": "string"},
        "score": {"type": "integer", "minimum": 0, "maximum": 10},
        "event": {"type": "string", "enum": list(EVENTS)},
        "action_starts_frame": {"type": "integer", "minimum": 1},
        "hook": {"type": "integer", "minimum": 0, "maximum": 10},
        "best_moment_frame": {"type": "integer", "minimum": 1},
        "title": {"type": "string"},
        "description": {"type": "string"},
    },
    "required": ["what_happens", "why", "score", "event", "action_starts_frame", "hook", "best_moment_frame",
                 "title", "description"],
}
PAIR_SCHEMA = {
    "type": "object",
    # `why` held short: with the dossiers to read it argued at length and ran out of tokens mid-JSON.
    "properties": {"better": {"type": "string", "enum": ["A", "B"]}, "why": {"type": "string", "maxLength": 300}},
    "required": ["better", "why"],
}


def _folder() -> Path:
    return models.models_dir() / "judge"


def ensure(log, model: dict = MODEL) -> tuple[Path, Path, Path]:
    """(llama-server.exe, model, projector), downloading once with SHA-256 checks."""
    folder = _folder()
    server = folder / "llama" / "llama-server.exe"
    if not server.is_file():
        log(f"   ⬇️  Downloading the AI review runtime ({RUNTIME['size_mb']} MB, once)…")
        part = models._download(RUNTIME["url"], RUNTIME["sha256"], folder / "llama.part")
        with zipfile.ZipFile(part) as archive:
            archive.extractall(folder / "llama")
        part.unlink()
    paths = []
    for name, sha in model["files"].items():
        path = folder / name
        if not path.is_file():
            log(f"   ⬇️  Downloading the AI review model {name} (once)…")
            url = f"https://huggingface.co/{model['repo']}/resolve/{model['revision']}/{name}"
            models._download(url, sha, folder / f"{name}.part").replace(path)
        paths.append(path)
    return server, paths[0], paths[1]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Server:
    """llama-server on a free local port, for the duration of one review."""

    def __init__(self, exe: Path, model: Path, mmproj: Path, cfg: dict) -> None:
        self.port = _free_port()
        self.args = [str(exe), "-m", str(model), "--mmproj", str(mmproj), "-ngl", "99", "-c", str(cfg["context"]),
                     "--host", "127.0.0.1", "--port", str(self.port), "-np", "1"]
        self.process: subprocess.Popen | None = None
        self.log_file = model.parent / "llama-server.log"

    def start(self, cancel: video_io.Canceller, timeout: float = 180) -> None:
        log = self.log_file.open("w", encoding="utf-8", errors="replace")
        self.process = subprocess.Popen(self.args, stdout=log, stderr=subprocess.STDOUT,
                                        creationflags=video_io._NO_WINDOW, cwd=str(Path(self.args[0]).parent))
        deadline = time.time() + timeout
        while time.time() < deadline:
            cancel.check()
            if self.process.poll() is not None:
                raise RuntimeError(f"the AI review runtime stopped while loading (see {self.log_file})")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=2) as reply:
                    if reply.status == 200:
                        return
            except (urllib.error.URLError, OSError):
                pass
            time.sleep(0.5)
        raise RuntimeError("the AI review model did not load in time")

    def ask(self, content: list[dict], max_tokens: int, timeout: float = 180, schema: dict | None = None,
            raw: bool = False) -> dict:
        # cache_prompt off: with it, llama.cpp reuses the previous request's state and the numbers drift with
        # it, so one clip's new prompt changed the scores of clips reviewed after it. Off, each answer depends
        # on its own clip only (the prompts share almost no prefix, so it costs next to nothing).
        body = {"messages": [{"role": "user", "content": content}], "temperature": 0, "max_tokens": max_tokens,
                "cache_prompt": False,
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": "review", "schema": schema or SCHEMA}}}
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/v1/chat/completions",
                                         data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as reply:
                data = json.loads(reply.read())
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"the AI review answered HTTP {error.code}: {' '.join(body.split())[:200]}") from None
        choice = data["choices"][0]
        text = choice["message"]["content"] or ""
        try:
            return json.loads(text[text.find("{"):text.rfind("}") + 1]) if raw else parse(text)
        except ValueError:
            used = (data.get("usage") or {}).get("completion_tokens", "?")
            raise RuntimeError(f"unreadable answer (stop: {choice.get('finish_reason')}, {used} tokens): "
                               f"{' '.join(text.split())[:160]!r}") from None

    def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait(10)


def parse(text: str) -> dict:
    """The model's JSON, forgiving stray text around it."""
    start, end = text.find("{"), text.rfind("}")
    data = json.loads(text[start:end + 1])
    data["score"] = max(0, min(10, int(data.get("score", 0))))
    data["hook"] = _hook(data.get("hook"))
    if data.get("event") not in EVENTS:
        data["event"] = "other"
    for key in ("title", "description", "why", "what_happens"):
        data[key] = str(data.get(key, "")).strip()
    return data


def _hook(value) -> int | None:
    """The hook 0-10, clamped; None when the model gave none (the AI score stands in for it)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return max(0, min(10, int(round(float(value)))))
    except (ValueError, OverflowError):   # "x", NaN, Infinity
        return None


def frames(path: Path, start: float, end: float, count: int, width: int, cancel: video_io.Canceller) -> list[bytes]:
    """`count` JPEG frames spread evenly over [start, end), in one ffmpeg call."""
    length = max(0.5, end - start)
    args = [video_io.ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-ss", f"{max(0.0, start):.2f}", "-i", str(path),
            "-t", f"{length:.2f}", "-map", "0:v:0", "-vf", f"fps={count / length:.4f},scale={width}:-2",
            "-frames:v", str(count), "-q:v", "5", "-f", "image2pipe", "-c:v", "mjpeg", "-"]
    code, out, _err = video_io._capture(args, cancel, text=False)
    if code != 0:
        return []
    pictures, cursor = [], 0
    while True:
        begin = out.find(b"\xff\xd8", cursor)
        finish = out.find(b"\xff\xd9", begin + 2)
        if begin < 0 or finish < 0:
            break
        pictures.append(out[begin:finish + 2])
        cursor = finish + 2
    return pictures


FRAME_RATE = 10   # frames are picked on a 0.1 s grid


def frames_at(path: Path, start: float, end: float, offsets: list[float], width: int,
              cancel: video_io.Canceller) -> tuple[list[bytes], list[float]]:
    """JPEG frames at `offsets` seconds into [start, end), in one ffmpeg call, and the offset each one is at.

    The piece is resampled to a 0.1 s grid and only the wanted grid frames are encoded."""
    length = max(0.1, end - start)
    last = max(0, int(length * FRAME_RATE) - 1)
    wanted = sorted({min(max(0, int(round(o * FRAME_RATE))), last) for o in offsets})
    if not wanted:
        return [], []
    pick = "+".join(f"eq(n,{k})" for k in wanted)
    # -t goes BEFORE -i (it limits what is read) and -frames:v stops at the last wanted frame: with most
    # frames dropped by select, an output -t is never reached and ffmpeg would decode to the end of the file.
    args = [video_io.ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-ss", f"{max(0.0, start):.2f}",
            "-t", f"{length:.2f}", "-i", str(path), "-map", "0:v:0",
            "-vf", f"fps={FRAME_RATE},select='{pick}',scale={width}:-2",
            "-fps_mode", "passthrough", "-frames:v", str(len(wanted)), "-q:v", "5", "-f", "image2pipe",
            "-c:v", "mjpeg", "-"]
    code, out, _err = video_io._capture(args, cancel, text=False)
    if code != 0:
        return [], []
    pictures = _split_jpegs(out)
    return pictures, [k / FRAME_RATE for k in wanted[:len(pictures)]]


def _split_jpegs(out: bytes) -> list[bytes]:
    pictures, cursor = [], 0
    while True:
        begin = out.find(b"\xff\xd8", cursor)
        finish = out.find(b"\xff\xd9", begin + 2)
        if begin < 0 or finish < 0:
            return pictures
        pictures.append(out[begin:finish + 2])
        cursor = finish + 2


def to_gameplay(t: float, pieces: list) -> float:
    """Seconds in the recording -> seconds into the gameplay of a clip (the nearest piece edge when in a gap)."""
    offset, best = 0.0, None
    for a, b in pieces:
        if a <= t < b:
            return offset + t - a
        distance, edge = (a - t, offset) if t < a else (t - b, offset + (b - a) - 0.05)
        if best is None or distance < best[0]:
            best = (distance, edge)
        offset += b - a
    return max(0.0, best[1]) if best else 0.0


def frame_plan(length: float, peak: float | None, count: int, burst: int, step: float) -> list[float]:
    """Gameplay seconds to show: `count - burst` spread from second 0 over the clip, and `burst` packed
    `step` apart around `peak` -- a one-second flip falls between frames 2-3 s apart, not between these."""
    burst = burst if peak is not None else 0
    spread = max(1, count - burst)
    near = [peak + (j - (burst - 1) / 2) * step for j in range(burst)] if burst else []
    near = [min(max(x, 0.0), max(0.0, length - 0.05)) for x in near]
    even = [i * length / spread for i in range(spread)]
    even = [x for x in even if all(abs(x - y) > step * 0.75 for y in near)]
    return sorted(set(round(x, 1) for x in even + near))


def gameplay_frames_at(path: Path, pieces: list, offsets: list[float], width: int, cancel
                       ) -> tuple[list[bytes], list[float]]:
    """Frames at gameplay `offsets` of a clip made of `pieces`, and the gameplay second of each."""
    pictures, times, base = [], [], 0.0
    for a, b in pieces:
        mine = [o - base for o in offsets if base <= o < base + (b - a)]
        if mine:
            got, at = frames_at(path, a, b, mine, width, cancel)
            pictures += got
            times += [base + x for x in at]
        base += b - a
    return pictures, times


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def _quote(text: str, limit: int = 140) -> str:
    text = " ".join(str(text).split())
    return '"' + (text[:limit - 1] + "…" if len(text) > limit else text) + '"'


def _sound_name(name: str) -> str:
    """'Gunshot, gunfire' -> 'gunshot'; 'Police car (siren)' -> 'police car siren'."""
    return name.split(",")[0].replace("(", "").replace(")", "").strip().lower()


LOUD_DB = 4.0      # this many dB over the clip's median level: "loud +N dB"
MOVING_X = 2.0     # this many times the clip's median scene motion: "motion xN"
CAMERA_X = 3.0     # the camera is jerky anyway: a higher bar for "camera xN"


def _usual(values: list[float]) -> float:
    return float(np.median(values)) if values else 0.0


def timeline(moment, pieces: list, heard, screen, signals=None, at: list[float] | None = None,
             limit: int = 4000) -> list[str]:
    """Second by second (gameplay seconds of the clip), only where something is known: the sounds, what the
    picture looks like, what the player and the characters say, the text on screen, and which frames were
    taken there."""
    sounds = getattr(signals, "sounds", None) or {}
    seen = getattr(signals, "seen", None)
    present = getattr(signals, "present", 0.3)
    db = getattr(signals, "loudness_db", None)
    moving = {int(s): (scene, camera) for s, scene, camera in getattr(moment, "motion_track", None) or []}
    # Spikes count against the clip's own usual level: driving alone is "a lot of motion" on any fixed scale.
    window = [r for a, b in pieces for r in range(int(a), int(-(-b // 1)))]
    usual_db = _usual([float(db[r]) for r in window if db is not None and 0 <= r < len(db)])
    usual_scene = _usual([v[0] for v in moving.values()])
    usual_camera = _usual([v[1] for v in moving.values()])
    peak = getattr(moment, "peak", None)
    shown: set[str] = set()
    last_look = ""
    rows, offset = [], 0.0
    for a, b in pieces:
        r = int(a)
        while r < b:
            g = offset + max(0.0, r - a)
            items = []
            heard_here = []
            for _group, (probs, names) in sounds.items():
                if 0 <= r < len(probs) and probs[r] >= present and names[r]:
                    heard_here.append((float(probs[r]), _sound_name(names[r])))
            if heard_here:
                best = sorted(heard_here, reverse=True)[:3]
                items.append("sound: " + ", ".join(f"{name} {p:.1f}" for p, name in best))
            if db is not None and 0 <= r < len(db) and db[r] - usual_db >= LOUD_DB:
                items.append(f"loud +{db[r] - usual_db:.0f} dB")
            if r in moving:
                scene, camera = moving[r]
                spikes = []
                if usual_scene > 0 and scene / usual_scene >= MOVING_X:
                    spikes.append(f"motion x{scene / usual_scene:.1f}")
                if usual_camera > 0 and camera / usual_camera >= CAMERA_X:
                    spikes.append(f"camera x{camera / usual_camera:.0f}")
                items += spikes
            if seen is not None and 0 <= r < len(seen[0]) and seen[0][r] >= 0.6 and seen[1][r] \
                    and seen[1][r] != last_look:
                last_look = seen[1][r]
                items.append(f"looks like {last_look}")
            said = [w.text for w in heard.player_words if r <= w.start < r + 1 and a <= w.start < b]
            if said:
                items.append("player: " + _quote(" ".join(said)))
            story = [w.text for w in heard.game_words if r <= w.start < r + 1 and a <= w.start < b]
            if story:
                items.append("character: " + _quote(" ".join(story)))
            if screen is not None:
                for line in screen.near(max(r, a), min(r + 0.999, b)):
                    text = line["text"]
                    if text in shown or (line["zone"] != "subtitle" and len(text) <= 12):
                        continue
                    shown.add(text)
                    items.append(("subtitle: " if line["zone"] == "subtitle" else "on screen: ") + _quote(text))
            if peak is not None and int(peak) == r:
                items.append("(the detectors' strongest second)")
            if items:
                frames = [str(i + 1) for i, x in enumerate(at or []) if int(x) == int(g)]
                head = f"{int(g):>3}s" + (f" [frame {', '.join(frames)}]" if frames else "")
                rows.append(f"{head}: " + " · ".join(items))
            r += 1
        offset += b - a
    out, size = [], 0
    for row in rows:
        size += len(row) + 1
        if size > limit:
            out.append("… (more seconds left out)")
            break
        out.append(row)
    return out


def _without(explanation: str, hidden: list[str]) -> str:
    """The detectors' one-liner minus the picture labels that are never right (judge.hide_concepts)."""
    if not hidden or " — " not in explanation:
        return explanation
    head, parts = explanation.split(" — ", 1)
    kept = [p for p in parts.split(", ") if p not in {f"looks like {h}" for h in hidden}]
    return head + (" — " + ", ".join(kept) if kept else "")


def dossier(moment, start: float, end: float, heard, screen, game: str, pieces: list | None = None,
            signals=None, at: list[float] | None = None, limit: int = 4000) -> str:
    """Everything known about [start, end), as text the model can read (only its gameplay `pieces`)."""
    pieces = pieces or [(start, end)]
    length = sum(b - a for a, b in pieces)
    lines = [f"Game: {game}. This is a candidate clip from a gameplay recording, from {_clock(pieces[0][0])} to "
             f"{_clock(end)} ({length:.0f} s). Second 0 below is {_clock(pieces[0][0])}."]
    if pieces != [(start, end)]:
        lines.append("A pause menu or map screen was cut out of it; the seconds below count gameplay only.")
    if heard.mode == "none":
        lines.append("The player is not talking in this recording.")
    explanation = _without(moment.explanation, getattr(signals, "hidden", None) or [])
    if explanation:
        lines.append("Automatic detectors, in short: " + explanation)
    if getattr(moment, "marked", None) is not None:
        lines.append('The player said "clipar agora" (clip now) right after this clip: they found what just '
                     "happened worth clipping. Judge those seconds and say where that action began.")
    rows = timeline(moment, pieces, heard, screen, signals, at, limit)
    if rows:
        lines.append("Timeline (second of the clip: what was detected). sound: the detector's confidence, 0-1; "
                     "loud +N dB: louder than the rest of this clip; motion xN: N times more movement in the "
                     "picture (cars, debris, people) than usual in this clip; camera xN: the camera itself jerking.")
        lines += rows
    return "\n".join(lines)


PROMPT = """{dossier}

The {count} images are frames 1-{count} of this clip, in order. Frame number: second -- {frame_list}.
Frames are packed closer together around second {peak}, where the detectors found the most.

You are choosing clips for YouTube Shorts / TikTok from a {game} gameplay recording. Use only what the frames
and the timeline show; do not invent events. Answer in this order:
- what_happens: in English, 2-4 short sentences, what happens in the frames, in order, citing frame numbers.
- why: be critical. What works, AND what would make a viewer scroll away (slow start, nothing
  visible happening, too long, confusing). Most candidates in a recording are ordinary.
- score 0-10, strictly; most candidates in a recording are 3-6, and 8 or more is only for one of the few
  moments of the whole session a viewer would share:
 0-2 nothing happens (driving around, walking, menus, talking with nothing happening)
 3-4 mildly interesting
 5-6 something happens (a chase, a fight, a stunt, a funny line) but it is ordinary
 7-8 exciting or funny: a viewer would watch to the end
 9-10 spectacular: a crash, a big escape, an explosion, a wild stunt, a great reaction
- event: the event type.
- action_starts_frame: the number of the first frame (1-{count}) where the action is already happening;
  1 if it is happening from the start.
- hook 0-10: the short starts there. Would its first 2 seconds stop a viewer who is scrolling past?
  0-2 nothing is happening yet, 5 something is starting, 8-10 it grabs you at once.
- best_moment_frame: the number of the single most striking frame (1-{count}); it opens the short as a teaser.
- title: short and catchy, in natural {lang_name}, the way {creator} would post it (max 60 characters, at
  most one emoji, no hashtags, no literal translations, nothing the frames do not show). Good titles look
  like: {examples} -- write your own for what these frames show; never reuse an example.
- description: one sentence in {lang_name}."""

# The language the titles and descriptions are written in (picked in Settings). Portuguese is the original one:
# its answers are cached without a language tag, so reviews made before this choice existed are kept.
LANGUAGES = {
    "pt": {"name": "Brazilian Portuguese", "creator": "a Brazilian creator",
           "examples": ['Fugi da polícia e capotei no final 😱', 'Pulei da ponte e me arrependi',
                        'Essa perseguição acabou do pior jeito', 'O caminhão voou longe!', 'Ninguém esperava esse final']},
    "en": {"name": "English", "creator": "an American creator",
           "examples": ['Outran the cops and flipped at the end 😱', 'Jumped off the bridge and instantly regretted it',
                        'This chase ended the worst way possible', 'That truck went FLYING', 'Nobody saw that ending coming']},
    "it": {"name": "Italian", "creator": "an Italian creator",
           "examples": ['Seminato la polizia e mi sono ribaltato 😱', 'Mi sono buttato dal ponte e me ne sono pentito',
                        'Questo inseguimento è finito nel modo peggiore', 'Il camion è volato via!',
                        'Nessuno si aspettava questo finale']},
}


def language(cfg: dict) -> dict:
    return LANGUAGES.get(cfg.get("language", "pt"), LANGUAGES["pt"])


def channel_line(note: str) -> str:
    """What the channel's results taught (learning.note), as one prompt line; "" when there is none."""
    note = " ".join(str(note or "").split())
    if not note:
        return ""
    return "\n" + (note if note.lower().startswith("on this channel") else "On this channel, " + note)


def review(path: Path, duration: float, moments: list, heard, screen, cfg: dict, cache: Path, *, log, progress,
           cancel: video_io.Canceller, skip: threading.Event | None = None, menus: list | None = None,
           signals=None, note: str = "") -> dict:
    """Review the strongest candidates in order; returns a summary. Moments get .ai and a new .score.

    `menus`: the [start, end) seconds the analysis took out as menus; never shown, never counted.
    cfg["game"] names the game; cfg["cache_tag"] keeps each game's answers apart. `note`: one line on what
    works on this channel (learning.note), told to new reviews; cached answers are kept as they are."""
    menus = [tuple(span) for span in menus or []]
    if cfg.get("review_all", True):
        budget = len(moments)   # every candidate: the minimum AI score decides what is kept, not a quota
    else:
        budget = int(min(cfg["max_reviews"], max(cfg["min_reviews"], round(duration / 60 / cfg["minutes_per_review"]))))
    marked = [m for m in moments if getattr(m, "marked", None) is not None]
    others = sorted((m for m in moments if getattr(m, "marked", None) is None), key=lambda m: -m.score)
    queue_ = marked + others[:max(0, budget - len(marked))]   # what the player marked is always reviewed
    model = model_for(cfg)
    store_file = cache / f"judge-{model_id(model)}{cfg.get('cache_tag', '')}.json"
    store = json.loads(store_file.read_text(encoding="utf-8")) if store_file.is_file() else {}
    lead = float(cfg["look_before_s"])
    todo = [m for m in queue_ if _key(m, menus, lead) not in store]
    summary = {"model": model["name"], "planned": len(queue_), "reviewed": 0, "skipped": False, "seconds": 0.0}
    servers: list[Server] = []
    started = time.perf_counter()

    def server() -> Server:
        """The model, started the first time something is not in the cache."""
        if not servers:
            exe, weights, mmproj = ensure(log, model)
            servers.append(Server(exe, weights, mmproj, cfg))
            servers[0].start(cancel)
        return servers[0]

    try:
        if todo:
            log(f"   🤖 AI review of {len(queue_)} moments ({model['name']}, offline)…")
            server()
        for index, moment in enumerate(queue_, start=1):
            cancel.check()
            if skip is not None and skip.is_set():
                summary["skipped"] = True
                log("   ⏭️  AI review stopped early: using what is reviewed so far")
                break
            key = _key(moment, menus, lead)
            if key not in store:
                tick = time.perf_counter()
                try:
                    store[key] = _judge(server(), path, moment, heard, screen, cfg, cancel, menus, signals, note)
                except video_io.Cancelled:
                    raise
                except Exception as error:  # noqa: BLE001 -- one bad answer does not stop the review
                    log(f"   ⚠️  AI review of {_clock(moment.start)} failed: {error}")
                    continue
                store_file.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
                each = time.perf_counter() - tick
                left = sum(1 for m in queue_[index:] if _key(m, menus, lead) not in store) * each
                log(f"   🤖 {index}/{len(queue_)} · {store[key]['score']}/10 {store[key]['title']} · "
                    f"~{max(0, left) / 60:.0f} min left")
            _heal(store[key], moment, menus)
            _apply(moment, store[key], cfg)
            summary["reviewed"] += 1
            progress(index, len(queue_))
        # Always, not only when the model was started for new reviews: the comparisons are cached too, and
        # skipping them made a reopened recording rank its clips differently from the first run.
        if not summary["skipped"] and cfg.get("rerank_top", 0) > 1:
            summary["reranked"] = _rerank(server, path, moments, store, store_file, cfg, log, cancel, menus,
                                          heard, screen, signals)
    finally:
        for running in servers:
            running.stop()
    summary["seconds"] = round(time.perf_counter() - started, 1)
    return summary


def _key(moment, menus: list | None = None, lead: float = 10.0) -> str:
    """Which answer belongs to which clip. A clip with a menu cut out of it says which: the same bounds
    with different menus are a different clip."""
    key = f"{moment.start:.1f}-{moment.end:.1f}"
    cut = [(a, b) for a, b in menus or [] if a < moment.end and b > moment.start - lead]
    return key + ("|menus " + ",".join(f"{a:g}-{b:g}" for a, b in cut) if cut else "")


def allot(pieces: list, count: int) -> list[int]:
    """`count` frames shared out over the pieces by length (largest remainder)."""
    lengths = [b - a for a, b in pieces]
    total = sum(lengths) or 1.0
    raw = [count * length / total for length in lengths]
    shares = [int(r) for r in raw]
    for i in sorted(range(len(raw)), key=lambda i: shares[i] - raw[i])[: count - sum(shares)]:
        shares[i] += 1
    return shares


def to_real(x: float, pieces: list) -> float:
    """Seconds into the gameplay of a clip -> seconds in the recording."""
    offset = 0.0
    for a, b in pieces:
        if x < offset + (b - a):
            return a + max(0.0, x - offset)
        offset += b - a
    return float(pieces[-1][1]) if pieces else x


def gameplay_frames(path: Path, pieces: list, count: int, width: int, cancel) -> tuple[list[bytes], list[float]]:
    """Frames spread over the gameplay pieces, and the gameplay second of each."""
    pictures, times, offset = [], [], 0.0
    for (a, b), share in zip(pieces, allot(pieces, count)):
        if share:
            got = frames(path, a, b, share, width, cancel)
            pictures += got
            times += [offset + i * (b - a) / share for i in range(len(got))]
        offset += b - a
    return pictures, times


def _judge(server: Server, path: Path, moment, heard, screen, cfg: dict, cancel, menus: list | None = None,
           signals=None, note: str = "") -> dict:
    lead = float(cfg["look_before_s"])
    start, end = max(0.0, moment.start - lead), moment.end
    pieces = subtract(start, end, menus or []) or [(start, end)]
    length = sum(b - a for a, b in pieces)
    peak = to_gameplay(moment.peak, pieces) if getattr(moment, "peak", None) is not None else None
    plan = frame_plan(length, peak, int(cfg["frames"]), int(cfg.get("burst_frames", 0)),
                      float(cfg.get("burst_step_s", 0.4)))
    pictures, at = gameplay_frames_at(path, pieces, plan, int(cfg["frame_width"]), cancel)
    if not pictures:
        raise RuntimeError("no frames")
    lang = language(cfg)
    known = dossier(moment, start, end, heard, screen, cfg["game"], pieces, signals, at) + channel_line(note)
    text = PROMPT.format(dossier=known, count=len(pictures),
                         frame_list=", ".join(f"{i}: {x:.1f}" for i, x in enumerate(at, 1)),
                         peak=f"{peak:.0f}" if peak is not None else "?", game=cfg["game"],
                         lang_name=lang["name"], creator=lang["creator"],
                         examples=", ".join(f'"{e}"' for e in lang["examples"]))
    content = [{"type": "text", "text": text}]
    for number, (picture, second_at) in enumerate(zip(pictures, at), start=1):
        if cfg.get("label_frames"):   # "Frame N (s):" before each image (see the config note)
            content.append({"type": "text", "text": f"Frame {number} ({second_at:.1f} s):"})
        content.append({"type": "image_url",
                        "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(picture).decode()}})
    answer = server.ask(content, int(cfg["max_tokens"]), schema=schema_for(len(pictures)))
    return finish(answer, at, start, pieces)


def schema_for(count: int) -> dict:
    """SCHEMA with the frame answers held to 1..count: unbounded, the model answered 37 of 16 (a second)."""
    schema = json.loads(json.dumps(SCHEMA))
    for key in ("action_starts_frame", "best_moment_frame"):
        if key in schema["properties"]:
            schema["properties"][key]["maximum"] = count
    return schema


def finish(answer: dict, at: list[float], start: float, pieces: list) -> dict:
    """Frame numbers -> gameplay seconds, under the names _apply and the cache have always used."""
    def second(key: str, fallback: int) -> float:
        number = answer.get(key, fallback)
        number = int(number) if isinstance(number, (int, float)) else fallback
        return at[min(max(number, 1), len(at)) - 1]

    answer["action_starts_at"] = second("action_starts_frame", 1)
    answer["best_moment_at"] = second("best_moment_frame", (len(at) + 1) // 2)
    answer["frames_at"] = [round(x, 1) for x in at]
    answer["window_start"] = start
    if [tuple(p) for p in pieces] != [(start, end_of(pieces))]:
        # Also ONE piece that starts after the window (its lead-in was a menu): without the pieces, the
        # answer's seconds would count from the window start and land up to look_before_s too early.
        answer["pieces"] = [list(p) for p in pieces]
    return answer


def end_of(pieces: list) -> float:
    return float(pieces[-1][1]) if pieces else 0.0


def _heal(answer: dict, moment, menus: list) -> None:
    """Answers cached before the fix in `finish`: a window whose lead-in was all menu lost its one piece."""
    if "pieces" in answer or "window_start" not in answer or not menus:
        return
    pieces = subtract(answer["window_start"], moment.end, menus)
    if pieces and [tuple(p) for p in pieces] != [(answer["window_start"], moment.end)]:
        answer["pieces"] = [list(p) for p in pieces]


def _apply(moment, answer: dict, cfg: dict) -> None:
    """Blend the AI score into the ranking and, when it makes sense, move the start to where the action begins.

    The AI's seconds count from the start of what it was shown: through the gameplay pieces when a menu
    was cut out of the clip."""
    moment.ai = {k: answer.get(k) for k in ("score", "event", "title", "description", "why")}
    pieces = answer.get("pieces")

    def real(x) -> float:
        return to_real(float(x), pieces) if pieces else answer.get("window_start", moment.start) + float(x)

    if "best_moment_at" in answer:
        best = real(answer["best_moment_at"])
        # The teaser shows something from the clip itself, never from the seconds before it.
        moment.ai["best_at"] = round(min(max(best, moment.start + 0.75), moment.end - 0.75), 2)
    moment.ai["hook"] = _hook(answer.get("hook"))
    moment.score = blend(answer["score"], moment.ai["hook"], moment.detector_score or moment.score, cfg)
    begins = real(answer.get("action_starts_at", 0))
    proposed = max(0.0, begins - float(cfg["pre_roll_s"]))
    if moment.start - float(cfg["look_before_s"]) <= proposed < moment.end - 8 and abs(proposed - moment.start) >= 2:
        moment.ai["start_moved_from"] = moment.start
        moment.start = round(proposed, 2)


def score_weights(cfg: dict) -> tuple[float, float, float]:
    """(ai, detector, hook) shares of the final score, adding up to 1. cfg["score_weights"]; a config without
    it keeps the old single `weight` (the AI's share, no hook)."""
    given = cfg.get("score_weights")
    if given:
        ai, det, hook = (max(0.0, float(given.get(k, 0))) for k in ("ai", "detector", "hook"))
    else:
        ai = float(cfg.get("weight", 0.6))
        det, hook = 1 - ai, 0.0
    total = ai + det + hook
    return (ai / total, det / total, hook / total) if total > 0 else (0.0, 1.0, 0.0)


def blend(ai: int, hook: int | None, detector: float, cfg: dict) -> int:
    """The final 0-100 score: the AI's 0-10 and hook 0-10 (x10) and the detectors' score, by score_weights.
    No hook (an old answer, or the model left it out): the AI score stands in for it."""
    w_ai, w_det, w_hook = score_weights(cfg)
    hook = ai if hook is None else hook
    return int(round(w_ai * ai * 10 + w_det * detector + w_hook * hook * 10))


PAIR_PROMPT = """Two candidate clips from the same {game} recording. The first {a} images are clip A in order, the next
{b} are clip B. Which one makes the better YouTube Short / TikTok on its own -- more exciting, funnier or more
spectacular from the first seconds? Answer A or B, and why in one short sentence. Clip A: {ta}. Clip B: {tb}.

What is known about clip A:
{da}

What is known about clip B:
{db}"""
PAIR_DOSSIER = 1800   # characters of timeline per clip in a comparison (two clips share one prompt)
PAIR_TOKENS = 250     # the answer: room for the 300-character why and the JSON around it


def _rerank(server, path: Path, moments: list, store: dict, store_file: Path, cfg: dict, log, cancel,
            menus: list | None = None, heard=None, screen=None, signals=None) -> int:
    """One bubble pass over the top reviewed moments, comparing neighbours two at a time.

    Absolute 0-10 scores drift from one answer to the next; "which of these two
    is better" is steadier. Each swap trades the two moments' scores, so the
    order everywhere (cards, curve) follows the comparison. `server` is called only
    for a comparison that is not cached, and starts the model the first time.
    """
    top = sorted((m for m in moments if m.ai), key=lambda m: -m.score)[: int(cfg["rerank_top"])]
    if len(top) < 2:
        return 0
    log(f"   🤖 Comparing the top {len(top)} two by two…")
    swaps = 0
    for i in range(len(top) - 1):
        cancel.check()
        a, b = top[i], top[i + 1]
        key = f"pair:{_key(a, menus, 0)}|{_key(b, menus, 0)}"
        if key not in store:
            pieces = [subtract(m.start, m.end, menus or []) or [(m.start, m.end)] for m in (a, b)]
            pics = [gameplay_frames(path, p, 4, 384, cancel)[0] for p in pieces]
            if not pics[0] or not pics[1]:
                continue
            notes = [pair_dossier(m, p, heard, screen, cfg, signals) for m, p in zip((a, b), pieces)]
            text = PAIR_PROMPT.format(game=cfg["game"], a=len(pics[0]), b=len(pics[1]),
                                      ta=a.ai.get("title", ""), tb=b.ai.get("title", ""), da=notes[0], db=notes[1])
            content = [{"type": "text", "text": text}] + [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(p).decode()}}
                for p in pics[0] + pics[1]]
            try:
                store[key] = server().ask(content, PAIR_TOKENS, schema=PAIR_SCHEMA, raw=True)
            except Exception as error:  # noqa: BLE001
                log(f"   ⚠️  Comparison skipped: {error}")
                continue
            store_file.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
        if store[key].get("better") == "B":
            a.score, b.score = b.score, a.score
            top[i], top[i + 1] = b, a
            swaps += 1
    return swaps


def pair_dossier(moment, pieces: list, heard, screen, cfg: dict, signals=None) -> str:
    """The clip's dossier for a comparison, shorter and without frame numbers (two clips share the images);
    "(nothing known)" without the analysis behind it."""
    if heard is None:
        return "(nothing known)"
    return dossier(moment, pieces[0][0], pieces[-1][1], heard, screen, cfg["game"], pieces, signals,
                   limit=PAIR_DOSSIER)

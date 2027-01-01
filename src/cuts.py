"""Each reel in a folder of its own, with every version of its video: no Qt here.

    cache/videos/<recording>/reels/<id>/
        reel.json        the recipe: where in the recording, what the analysis knew of the clip, the
                         Create edits (teaser, title, captions, styles) and the framing
        2_cut.<ext>      the clip as Select cut it: copied out of the recording, not re-encoded
        3_preview.mkv    2_cut at 1080p, SDR, at most 60 fps: what the Edit page plays and, when it has
                         the pixels the framing needs, what Generate renders from
        4_final.mp4      the finished reel; what Upload posts

The id comes from the clip's peak second (it never changes when its cut does) and four random characters,
e.g. 45m10s-7f3a. The recording itself is needed only to make 2_cut: everything after reads the folder.

Times in reel.json are seconds of the recording. `offset` is the recording second that second 0 of 2_cut
stands for (the copy starts at the keyframe before the cut), `preview_offset` the same for 3_preview.
"""

from __future__ import annotations

import json
import re
import secrets
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from . import library, reel_elements, shorts, video_io
from .reel_elements import ReelEdits

RECIPE = "reel.json"
CUT = "2_cut"
PREVIEW = "3_preview.mkv"
FINAL = "4_final.mp4"
PREVIEW_H = 1080
PREVIEW_FPS = 60
SAME_S = 0.011            # two cuts closer than this are the same cut
FRAMING_KEYS = ("mode", "zoom", "offset_y", "opacity", "blur", "cam_rect", "game_rect")


def moment_key(peak: float) -> str:
    """How clips.json and reel.json name a moment: its peak second."""
    return f"{peak:.1f}"


def new_id(peak: float) -> str:
    seconds = int(peak)
    return f"{seconds // 60:02d}m{seconds % 60:02d}s-{secrets.token_hex(2)}"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class Word:
    """A spoken word, as captions.py reads it (the analysis' own Word, without the import)."""
    start: float
    end: float
    text: str
    lang: str = ""


@dataclass
class ReelCut:
    folder: Path
    id: str
    source: str                         # the recording, where it was when the cut was made
    recording: str = ""                 # the recording's folder name in cache/videos
    game: str = ""
    moment: str = ""                    # moment_key of the clip it was cut from
    peak: float = 0.0
    label: str = ""
    ai: dict = field(default_factory=dict)
    start: float = 0.0                  # the cut, in recording seconds
    end: float = 0.0
    offset: float = 0.0                 # recording second at 2_cut's second 0
    preview_offset: float = 0.0         # recording second at 3_preview's second 0
    cut_ext: str = ".mkv"
    menus: list = field(default_factory=list)          # [a, b) inside the cut, cut out of the reel
    words: list = field(default_factory=list)          # the player's words inside the cut (Word)
    game_words: list = field(default_factory=list)     # the game's dialogue inside the cut (Word)
    voice_track: int | None = None
    fps: float = 30.0
    duration: float = 0.0               # of the whole recording (the evaluation labels)
    fingerprint: dict = field(default_factory=dict)    # learning.fingerprint of the clip
    edits: ReelEdits = field(default_factory=ReelEdits)
    framing: dict | None = None         # FRAMING_KEYS; None: not set yet (the current framing applies)
    cut_at: str = ""                    # when 2_cut was made
    edited_at: str = ""                 # when the edits or the framing last changed
    rendered_at: str = ""               # when 4_final was made
    pending: bool = False               # an older build's reel, moved here: its cut is still to be made

    # -- files

    @property
    def cut_file(self) -> Path:
        return self.folder / f"{CUT}{self.cut_ext}"

    @property
    def preview_file(self) -> Path:
        return self.folder / PREVIEW

    @property
    def final_file(self) -> Path:
        return self.folder / FINAL

    def has_cut(self) -> bool:
        return self.cut_file.is_file() and self.preview_file.is_file()

    def rendered(self) -> bool:
        return self.final_file.is_file()

    def outdated(self) -> bool:
        """Rendered, but the cut, the edits or the framing changed since."""
        return self.rendered() and (self.rendered_at < max(self.cut_at, self.edited_at))

    def same_cut(self, start: float, end: float) -> bool:
        return abs(self.start - start) < SAME_S and abs(self.end - end) < SAME_S

    @property
    def title(self) -> str:
        """The reel's own title: the AI's, else its label."""
        return (self.ai or {}).get("title") or self.label

    def item(self) -> dict:
        """The reel as the Create code knows a clip: start, end, peak, best_at, menus, title."""
        return {"id": self.id, "start": self.start, "end": self.end, "peak": self.peak,
                "best_at": (self.ai or {}).get("best_at"), "menus": [tuple(m) for m in self.menus],
                "title": self.title}

    # -- reading and writing

    def data(self) -> dict:
        skip = {"folder", "edits", "words", "game_words"}
        out = {k: v for k, v in asdict(self).items() if k not in skip}
        out["edits"] = reel_elements.edits_data(self.edits)
        out["words"] = [[w.start, w.end, w.text, w.lang] for w in self.words]
        out["game_words"] = [[w.start, w.end, w.text, w.lang] for w in self.game_words]
        return out

    def save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        part = self.folder / (RECIPE + ".part")
        part.write_text(json.dumps(self.data(), indent=1, ensure_ascii=False), encoding="utf-8")
        part.replace(self.folder / RECIPE)


def _words(raw) -> list[Word]:
    out = []
    for w in raw or []:
        try:
            out.append(Word(float(w[0]), float(w[1]), str(w[2]), str(w[3]) if len(w) > 3 else ""))
        except (TypeError, ValueError, IndexError):
            continue
    return out


def load(folder: Path) -> ReelCut | None:
    """The reel in `folder`, None when there is none (or its reel.json is unreadable)."""
    try:
        raw = json.loads((Path(folder) / RECIPE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or not raw.get("id"):
        return None
    try:
        edits = reel_elements.edits_from(raw.get("edits") or {})
    except (AttributeError, TypeError, ValueError, IndexError):
        edits = ReelEdits()
    known = {f for f in ReelCut.__dataclass_fields__} - {"folder", "edits", "words", "game_words"}
    values = {k: v for k, v in raw.items() if k in known}
    try:
        cut = ReelCut(folder=Path(folder), edits=edits, words=_words(raw.get("words")),
                      game_words=_words(raw.get("game_words")), **values)
        cut.start, cut.end = float(cut.start), float(cut.end)
        cut.menus = [(float(a), float(b)) for a, b in cut.menus or []]
    except (TypeError, ValueError):
        return None
    return cut


def reels_root(recording_folder: Path) -> Path:
    return Path(recording_folder) / "reels"


def of_recording(recording_folder: Path) -> list[ReelCut]:
    """Every reel of one recording (its folder in cache/videos), in recording order."""
    root = reels_root(recording_folder)
    found = [load(f) for f in root.iterdir() if f.is_dir()] if root.is_dir() else []
    return sorted((c for c in found if c is not None), key=lambda c: c.start)


def everything() -> list[ReelCut]:
    """Every reel of every recording: the recording used last first, each in recording order."""
    out = []
    for folder, _info in library.recordings():
        out += of_recording(folder)
    return out


def for_file(path: Path) -> ReelCut | None:
    """The reel whose 4_final is `path`, or None (an older build's reel, or not a reel of the app)."""
    path = Path(path)
    return load(path.parent) if path.name == FINAL else None


def find(reel_id: str) -> ReelCut | None:
    for cut in everything():
        if cut.id == reel_id:
            return cut
    return None


# --------------------------------------------------------------------------- framing


def framing_of(prefs) -> dict:
    """The framing in the window's prefs, as a reel keeps it."""
    return {key: prefs.get(f"framing/{key}") for key in FRAMING_KEYS}


def put_framing(prefs, framing: dict | None) -> None:
    """A reel's framing becomes the window's (and so the next new reel's)."""
    for key, value in (framing or {}).items():
        if key in FRAMING_KEYS:
            prefs.set(f"framing/{key}", value)


# --------------------------------------------------------------------------- making a cut


def new(recording: Path, analysis, index: int, start: float, end: float, *, fingerprint: dict | None = None,
        old_edits: dict | None = None) -> ReelCut:
    """A reel for moment `index` of `analysis`, cut [start, end): not saved, no files yet."""
    moment = analysis.moments[index]
    folder = library.folder(recording)
    reel_id = new_id(moment.peak)
    cut = ReelCut(folder=reels_root(folder) / reel_id, id=reel_id, source=str(recording), recording=folder.name,
                  game=analysis.game or "", moment=moment_key(moment.peak), peak=moment.peak, label=moment.label,
                  ai=dict(moment.ai or {}), fingerprint=dict(fingerprint or {}))
    seeded = (old_edits or {}).get(reel_elements.key(start, end))
    if seeded is not None:
        cut.edits = seeded
    refresh(cut, analysis, start, end)
    return cut


def refresh(cut: ReelCut, analysis, start: float, end: float) -> None:
    """What the analysis knows of [start, end): the cut, its menus, its words."""
    cut.start, cut.end = float(start), float(end)
    cut.menus = [(max(a, start), min(b, end)) for a, b in (analysis.menus or []) if a < end and b > start]
    cut.words = [Word(w.start, w.end, w.text, getattr(w, "lang", "")) for w in analysis.player_words or []
                 if w.end > start and w.start < end]
    cut.game_words = [Word(w.start, w.end, w.text, getattr(w, "lang", "")) for w in analysis.game_words or []
                      if w.end > start and w.start < end]
    voice = analysis.voice or {}
    cut.voice_track = voice.get("track") if voice.get("mode") == "track" else None
    cut.duration = float(analysis.duration or 0.0)
    cut.game = analysis.game or cut.game
    if cut.edits.teaser is not None:                  # the cut moved: the teaser stays inside it
        best = (cut.ai or {}).get("best_at") or cut.peak
        cut.edits.teaser = reel_elements.teaser_span(start, end, best, cut.edits)


def _first_video_pts(path: Path, cancel: video_io.Canceller | None = None, seek: float | None = None) -> float:
    """The presentation time of the first video frame of `path` (after a `seek`, in the file's own time)."""
    args = [video_io.ffmpeg_exe(), "-hide_banner", "-loglevel", "error"]
    if seek is not None:
        args += ["-ss", f"{max(0.0, seek):.3f}", "-copyts"]
    args += ["-i", str(path), "-map", "0:v:0", "-c", "copy", "-frames:v", "16", "-f", "framecrc", "-"]
    code, out, err = video_io._capture(args, cancel)
    base = re.search(r"#tb 0: (\d+)/(\d+)", out)
    pts = [int(line.split(",")[2]) for line in out.splitlines() if line and not line.startswith("#")]
    if code != 0 or base is None or not pts:
        raise RuntimeError(f"Could not read the frames of {path}:\n{err.strip()[-300:]}")
    return min(pts) * int(base.group(1)) / int(base.group(2))


def _cut_ext(source: Path) -> str:
    ext = Path(source).suffix.lower()
    return ext if ext in (".webm", ".mkv", ".mp4", ".mov") else ".mkv"


def _copy(source: Path, dest: Path, start: float, end: float, cancel) -> float:
    """[start, end) of `source` copied to `dest`, from the keyframe at or before `start`.
    Returns the recording second at dest's second 0."""
    landed = _first_video_pts(source, cancel, seek=start)        # the keyframe the copy starts on
    args = [video_io.ffmpeg_exe(), "-y", "-loglevel", "error", "-ss", f"{start:.3f}", "-i", str(source),
            "-t", f"{end - start:.3f}", "-map", "0:v:0", "-map", "0:a?", "-c", "copy",
            "-avoid_negative_ts", "make_zero"]
    if dest.suffix == ".mp4":
        args += ["-movflags", "+faststart"]
    video_io._run(args + [str(dest)], cancel)
    return landed - _first_video_pts(dest, cancel)


def _preview(cut_file: Path, dest: Path, info: video_io.VideoInfo, cancel, progress=None) -> None:
    """cut_file at PREVIEW_H, SDR, at most PREVIEW_FPS; every audio track as it is."""
    codec, options = video_io._encoder()
    height = min(PREVIEW_H, info.height) if info.height else PREVIEW_H
    vf = video_io.sdr_filter(info.transfer, None, height) or f"scale=-2:{height}"
    if info.fps and info.fps > PREVIEW_FPS + 0.5:
        vf += f",fps={PREVIEW_FPS}"
    args = [video_io.ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(cut_file), "-map", "0:v:0", "-map", "0:a?",
            "-vf", vf, "-c:v", codec, *options, "-g", "30", "-pix_fmt", "yuv420p",
            *video_io.color_args(info.transfer or "bt709"), "-c:a", "copy", str(dest)]
    if progress is not None and info.duration:
        video_io._run_reporting(args, info.duration, progress, cancel)
    else:
        video_io._run(args, cancel)


def make(cut: ReelCut, source: Path, cancel: video_io.Canceller | None = None, progress=None) -> ReelCut:
    """Cut `cut` out of `source` (2_cut), then its preview (3_preview); written beside the old ones and
    swapped in only when both are done, so a cancel or a failure leaves the reel as it was."""
    cancel = cancel or video_io.Canceller()
    source = Path(source)
    if not source.is_file():
        raise FileNotFoundError(f"The recording is not there any more:\n{source}")
    cut.folder.mkdir(parents=True, exist_ok=True)
    ext = _cut_ext(source)
    new_cut = cut.folder / f"{CUT}.new{ext}"
    new_preview = cut.folder / "3_preview.new.mkv"
    try:
        offset = _copy(source, new_cut, cut.start, cut.end, cancel)
        info = video_io.probe(new_cut)
        cut.fps = info.fps or cut.fps
        _preview(new_cut, new_preview, info, cancel, progress)
        preview_offset = offset + _first_video_pts(new_cut, cancel) - _first_video_pts(new_preview, cancel)
        for old in cut.folder.glob(f"{CUT}.*"):
            if old not in (new_cut,) and ".new" not in old.name:
                old.unlink()
        new_cut.replace(cut.folder / f"{CUT}{ext}")
        new_preview.replace(cut.preview_file)
    finally:
        new_cut.unlink(missing_ok=True)
        new_preview.unlink(missing_ok=True)
    cut.cut_ext, cut.offset, cut.preview_offset = ext, offset, preview_offset
    cut.source = str(source)
    moved_in = cut.pending and cut.rendered()        # an older build's reel: its finished file is of this very cut
    cut.cut_at, cut.pending = _now(), False
    if moved_in:
        cut.rendered_at = cut.cut_at
    cut.save()
    return cut


def remove_cut(cut: ReelCut) -> None:
    """2_cut and 3_preview go; the recipe (and any finished reel) stays, to cut it again later."""
    for path in (cut.cut_file, cut.preview_file):
        path.unlink(missing_ok=True)
    cut.cut_at = ""
    cut.save()


# --------------------------------------------------------------------------- rendering


def render_source(cut: ReelCut, settings: shorts.Settings, mode: str) -> tuple[Path, float]:
    """(file, its offset) Generate renders from: the preview when it has the pixels the framing needs, else
    the full-quality cut."""
    try:
        info = video_io.probe(cut.preview_file)
    except Exception:  # noqa: BLE001 -- no readable preview: the cut
        return cut.cut_file, cut.offset
    if cut.cut_file.is_file() and needs_more(info, settings, mode):
        return cut.cut_file, cut.offset
    return cut.preview_file, cut.preview_offset


def needs_more(info, settings: shorts.Settings, mode: str) -> bool:
    """Would the framing blow up a picture of info's size? (Then the full-quality cut is rendered.)"""
    if not info.width or not info.height:
        return False
    if mode == "webcam":
        g = shorts.webcam_geometry(info.width, info.height, settings)
        crops = [g["cam_crop"], g["game_crop"]]
        return any(settings.canvas_w / max(1, crop[2]) > 1.05 for crop in crops)
    layout = shorts.plan(info, settings)
    return layout.scale_h > info.height * 1.05


def render(cut: ReelCut, settings: shorts.Settings, mode: str, *, log=print, progress=None,
           cancel: video_io.Canceller | None = None) -> Path:
    """4_final of `cut`: teaser, the clip minus its menus, captions, title, framing, clean audio."""
    from . import captions as caption_files, composer, pipeline, title_art
    from .moments import audio

    cancel = cancel or video_io.Canceller()
    if not cut.has_cut():
        raise FileNotFoundError(f"Reel {cut.id} has no cut: make it in Select (Generate cut)")
    src, offset = render_source(cut, settings, mode)
    info = video_io.probe(src)
    tracks = audio.track_count(src)
    item = cut.item()
    short = composer.Short(cut.start, cut.end, voice_track=cut.voice_track)
    best, segments = pipeline.plan_pieces(item)
    template = reel_elements.reel_template(cut.edits)
    if template.teaser:
        short.teaser_span = reel_elements.teaser_span(cut.start, cut.end, best, cut.edits)
        short.fade_s = reel_elements.teaser_fade(cut.edits)
    if segments != [(cut.start, cut.end)]:
        short.segments = segments
    title = (cut.edits.title if cut.edits.title is not None else cut.title) or ""
    short.captions = caption_files.write(cut.folder / "captions.ass", cut.start, cut.end, caption=template.caption,
                                         voice_words=cut.words, game_words=cut.game_words, offset=short.teaser,
                                         pieces=short.pieces)
    short.title = title_art.write(cut.folder / "title.png", template.title, title)
    log(f"   🎞️  {cut.id} · {pipeline.clock(cut.start)} → {pipeline.clock(cut.end)} from {src.name}")
    composer.render(src, cut.final_file, short, settings, info, mode=mode, audio_tracks=min(tracks, 4),
                    progress=progress, cancel=cancel, offset=offset)
    cut.rendered_at = _now()
    cut.save()
    return cut.final_file


def upload_title(cut: ReelCut) -> str:
    """What the reel is uploaded as: the Title text typed in Create, else its own title."""
    return cut.edits.title or cut.title


# --------------------------------------------------------------------------- an older build's reels


def adopt(recording: Path, analysis, ranges: list[tuple[float, float]], videos) -> list[ReelCut]:
    """Move the reels an older build rendered straight into reels/ (<stem>_12m34s.mp4) into folders of
    their own. Each is matched to its moment by its cut; its Create edits come along. The video list
    follows the file. Returns the reels moved (their cut is still to be made: `pending`)."""
    folder = library.folder(recording)
    root = reels_root(folder)
    if not root.is_dir():
        return []
    old_edits = reel_elements.load_edits(recording)
    moved = []
    for short in list(videos.shorts):
        file = videos.file(short)
        if (file is None or not file.is_file() or file.parent.resolve() != root.resolve()
                or short.start is None or short.end is None):
            continue
        index = next((i for i, (a, b) in enumerate(ranges)
                      if abs(a - short.start) < SAME_S and abs(b - short.end) < SAME_S), None)
        if index is None:
            index = next((i for i, m in enumerate(analysis.moments)
                          if m.start - 1 <= short.start <= m.end and short.end <= m.end + 60), None)
        if index is None:
            continue
        cut = new(recording, analysis, index, short.start, short.end, old_edits=old_edits)
        cut.pending = not short.uploaded
        try:
            cut.folder.mkdir(parents=True, exist_ok=True)
            shutil.move(str(file), str(cut.final_file))
        except OSError:
            shutil.rmtree(cut.folder, ignore_errors=True)
            continue                                    # in use: next time
        cut.rendered_at = _now()
        cut.save()
        videos.relink(short, cut.final_file)
        moved.append(cut)
    if moved:
        videos.save()
    return moved


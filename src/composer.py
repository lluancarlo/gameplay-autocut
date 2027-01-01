"""Render one short: optional teaser, the clip (minus any menus inside it), captions, framing, clean audio.

    [teaser: a few seconds of the best moment] + [piece] + [piece] ...  ->  1080x1920, captions burned in

Every piece is its own seek into the recording, reframed the same way, then
all are concatenated. One ffmpeg call per short.

Framing modes:
  bars     the clip centred at `zoom` with blurred copies above and below (shorts.py).
  webcam   webcam crop stacked over a centred square of gameplay, blurred backdrop.

Audio:
  - every track is mixed, so a microphone on its own track is in the short;
  - when the player's voice has its own track, the game ducks under it and the
    voice gets a light denoise;
  - the result is normalised to the loudness the platforms play at (-14 LUFS),
    so no short is too quiet or clips.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import captions, config, shorts, video_io

FADE_S = 0.02    # a few milliseconds of fade at every cut: no click where two pieces meet


@dataclass
class Short:
    start: float
    end: float
    teaser_span: tuple[float, float] | None = None        # (start, stop) of the teaser, seconds in the recording
    captions: Path | None = None                          # .ass file, timed on the short's own timeline
    title: Path | None = None                             # transparent PNG of the canvas (title_art), over the whole short
    segments: list[tuple[float, float]] = field(default_factory=list)  # what is kept of [start, end] (menus cut out); empty = all
    voice_track: int | None = None                        # the player's microphone track, when separate
    fade_s: float | None = None                           # teaser -> clip fade; 0 = dry cut; None = shorts.json teaser.fade_s

    @property
    def teaser(self) -> float:
        """Seconds the teaser plays (0 without one)."""
        return self.teaser_span[1] - self.teaser_span[0] if self.teaser_span else 0.0

    @property
    def pieces(self) -> list[tuple[float, float]]:
        return self.segments or [(self.start, self.end)]

    @property
    def length(self) -> float:
        return self.teaser + sum(b - a for a, b in self.pieces)


def audio_settings() -> dict:
    return config.load("shorts").get("audio", {})


def teaser_fade() -> float:
    """Seconds of fade at the teaser -> main video boundary (shorts.json teaser.fade_s; 0 = none)."""
    return max(0.0, float(config.load("shorts").get("teaser", {}).get("fade_s", 0.4)))


def boundary_fades(short: Short, index: int, length: float) -> tuple[float, float]:
    """(fade in, fade out) seconds of piece `index`: out at the end of the teaser, in at the first segment."""
    if short.teaser_span is None or index > 1:
        return 0.0, 0.0
    d = min(teaser_fade() if short.fade_s is None else short.fade_s, length / 2)
    return (0.0, d) if index == 0 else (d, 0.0)


def fade_video(src: str, out: str, length: float, fade_in: float, fade_out: float) -> str:
    parts = []
    if fade_in:
        parts.append(f"fade=t=in:st=0:d={fade_in:.3f}")
    if fade_out:
        parts.append(f"fade=t=out:st={max(0.0, length - fade_out):.3f}:d={fade_out:.3f}")
    return f"[{src}]{','.join(parts)}[{out}]"


def _audio_graph(i: int, tracks: int, voice: int | None, cfg: dict) -> str:
    """One piece's audio, as [a{i}]: tracks mixed, the game ducked under a separate voice track."""
    if tracks == 0:
        return ""
    if voice is not None and 0 <= voice < tracks and tracks > 1 and cfg.get("duck", True):
        game = [k for k in range(tracks) if k != voice]
        parts = []
        if len(game) > 1:
            parts.append("".join(f"[{i}:a:{k}]" for k in game) + f"amix=inputs={len(game)}:normalize=0[g{i}]")
        else:
            parts.append(f"[{i}:a:{game[0]}]anull[g{i}]")
        denoise = f"afftdn=nf={cfg['denoise_nf']}," if cfg.get("denoise_nf") else ""
        parts.append(f"[{i}:a:{voice}]{denoise}asplit=2[vk{i}][vs{i}]")
        parts.append(f"[g{i}][vs{i}]sidechaincompress=threshold={cfg['duck_threshold']}:ratio={cfg['duck_ratio']}"
                     f":attack=20:release={cfg['duck_release_ms']}[gd{i}]")
        parts.append(f"[gd{i}][vk{i}]amix=inputs=2:normalize=0[a{i}]")
        return ";".join(parts)
    if tracks > 1:
        return "".join(f"[{i}:a:{k}]" for k in range(tracks)) + f"amix=inputs={tracks}:normalize=0[a{i}]"
    return f"[{i}:a:0]anull[a{i}]"


def render(source: Path, dest: Path, short: Short, settings: shorts.Settings, info: video_io.VideoInfo, *,
           mode: str = "bars", audio_tracks: int = 1, progress=None, cancel: video_io.Canceller | None = None,
           offset: float = 0.0) -> str:
    """Encode `short` to `dest`. Returns the video encoder used.

    `offset`: the recording second that second 0 of `source` stands for (a reel's own cut of the
    recording, cuts.py); the short's times are recording seconds either way."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    codec, options = video_io._encoder()
    acfg = audio_settings()
    pieces = []                       # (seek, length)
    if short.teaser_span is not None:
        pieces.append((short.teaser_span[0], short.teaser))
    for a, b in short.pieces:
        pieces.append((a, b - a))

    args = [video_io.ffmpeg_exe(), "-y", "-loglevel", "error"]
    for start, length in pieces:
        args += ["-ss", f"{max(0.0, start - offset):.3f}", "-t", f"{length:.3f}", "-i", str(source)]

    graph, layout = [], shorts.plan(info, settings)
    for i, (_start, length) in enumerate(pieces):
        if mode == "webcam":
            graph.append(shorts.webcam_filtergraph(info.width, info.height, settings, f"{i}:v", f"v{i}", tag=str(i),
                                                   transfer=info.transfer)[0])
        else:
            graph.append(shorts.filtergraph(layout, settings, f"{i}:v", f"v{i}", tag=str(i))[0])
        fade_in, fade_out = boundary_fades(short, i, length)
        if fade_in or fade_out:      # teaser -> main video: fade on the existing frames, so the timeline keeps its length
            graph.append(fade_video(f"v{i}", f"vf{i}", length, fade_in, fade_out))
        else:
            graph.append(f"[v{i}]null[vf{i}]")
        if audio_tracks:
            graph.append(_audio_graph(i, audio_tracks, short.voice_track, acfg))
            if len(pieces) > 1:
                graph.append(f"[a{i}]afade=t=in:d={max(FADE_S, fade_in)},"
                             f"afade=t=out:st={max(0.0, length - max(FADE_S, fade_out)):.3f}"
                             f":d={max(FADE_S, fade_out)}[af{i}]")
            else:
                graph.append(f"[a{i}]anull[af{i}]")
    streams = "".join(f"[vf{i}]" + (f"[af{i}]" if audio_tracks else "") for i in range(len(pieces)))
    graph.append(f"{streams}concat=n={len(pieces)}:v=1:a={1 if audio_tracks else 0}[vc]" +
                 ("[ac]" if audio_tracks else ""))
    video_out, audio_out = "vc", "ac"
    if short.captions is not None:
        graph.append(f"[vc]{captions.filter_arg(short.captions)}[vs]")
        video_out = "vs"
    if short.title is not None:                           # one picture, which overlay holds to the last frame
        args += ["-i", str(short.title)]
        graph.append(f"[{len(pieces)}:v]scale={settings.canvas_w}:{settings.canvas_h}[title];"
                     f"[{video_out}][title]overlay=0:0[vt]")
        video_out = "vt"
    if audio_tracks and acfg.get("loudness_lufs") is not None:
        # asetpts: loudnorm (3 s look-ahead) hands its first ~2.5 s on with squeezed timestamps -- 117 AAC
        # packets stamped 1 sample apart. ffmpeg plays through them, VLC drops them as late: the reel starts
        # mute, plays half a second, goes mute again until ~2 s. Restamped from the sample count, it is continuous.
        graph.append(f"[ac]loudnorm=I={acfg['loudness_lufs']}:TP={acfg['true_peak_db']}:LRA=11,"
                     f"aresample=48000,asetpts=N/SR/TB[an]")
        audio_out = "an"

    args += ["-filter_complex", ";".join(graph), "-map", f"[{video_out}]"]
    if audio_tracks:
        args += ["-map", f"[{audio_out}]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    part = dest.with_name(dest.stem + ".part.mp4")     # written beside dest, renamed over it only when done:
    args += ["-c:v", codec, *options, "-pix_fmt", "yuv420p", *video_io.color_args(info.transfer), "-movflags", "+faststart", str(part)]   # a cancel never truncates an existing reel
    try:
        if progress is not None:
            video_io._run_reporting(args, short.length, progress, cancel)
        else:
            video_io._run(args, cancel)
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    return codec

"""Result improvements: captions, teaser composition, voice markers, scene-cut snapping."""

from types import SimpleNamespace

import numpy as np
import pytest

from src import captions, composer, shorts
from src.reel_elements import CAPTION_DEFAULT
from src.moments import engine, visual
from src.moments.speech import Word, _matches


def words(text: str, start: float = 0.0, step: float = 0.5) -> list[Word]:
    return [Word(start + i * step, start + i * step + step * 0.9, w, "pt") for i, w in enumerate(text.split())]


def test_marker_phrase_variants():
    assert _matches(words("bora clipar agora vai")) == [(0.5, 1.45)]
    assert _matches(words("Clipa, agora!"))
    assert _matches(words("clip a gora"))
    assert _matches(words("clicar agora"))
    assert not _matches(words("agora não"))
    assert not _matches(words("e para agora"))


def test_caption_chunks_break_on_pauses_and_size():
    ws = words("um dois tres quatro cinco") + [Word(10, 10.4, "seis")]
    groups = captions.chunks(ws, most=4)
    assert [len(g) for g in groups] == [4, 1, 1]


def test_voice_captions_highlight_each_word(tmp_path):
    ws = words("olha isso", start=101)
    path = captions.write(tmp_path / "a.ass", 100, 120, caption=CAPTION_DEFAULT, voice_words=ws, offset=1.5)
    text = path.read_text(encoding="utf-8")
    assert text.count("Style: Voice") == 1
    events = [l for l in text.splitlines() if l.startswith("Dialogue")]
    assert len(events) == 2
    assert "0:00:02.50" in events[0]                     # 101 - 100 + 1.5 teaser
    assert "{\\c&H00FFFF&}OLHA" in events[0] and "{\\c&HFFFFFF&}ISSO" not in events[0] and "ISSO" in events[1]


from src.reel_elements import CAPTION_DEFAULT, TextStyle


def test_game_lines_come_from_the_heard_words_a_few_at_a_time():
    heard = words("hey you get in the car", start=10) + [Word(30, 30.4, "go", "en")]
    lines = captions.game_lines(heard)
    assert [l.text for l in lines] == ["hey you get in", "the car", "go"]
    assert (lines[0].start, lines[0].end) == (10, 12)            # ends where the next line starts
    assert lines[2].end == pytest.approx(30.9)                    # the last word, held half a second
    assert len(captions.game_events(lines, [], [(25, 40)], 0, CAPTION_DEFAULT)) == 1


def test_game_lines_follow_the_style_and_give_way_to_the_voice():
    style = TextStyle(x=200, y=900, size=50)
    lines = captions.game_lines([Word(9.0, 10.5, "Oi", "en")])                 # 9 .. 11
    events = captions.game_events(lines, [Word(9.5, 10.0, "eu", "pt")], [(0, 20)], 0, style)
    assert [e.split(",")[1:4] for e in events] == [["0:00:09.00", "0:00:09.50", "Voice"],
                                                   ["0:00:10.00", "0:00:11.00", "Voice"]]
    assert all(e.endswith(r"{\pos(200,900)}OI") for e in events)              # one colour: no yellow word


def test_game_dialogue_is_captioned_with_nothing_on_screen(tmp_path):
    path = captions.write(tmp_path / "g.ass", 0, 10, caption=CAPTION_DEFAULT, game_words=words("get out", start=2))
    events = [l for l in path.read_text(encoding="utf-8").splitlines() if l.startswith("Dialogue")]
    assert len(events) == 1 and events[0].endswith("GET OUT") and "00FFFF" not in events[0]


def test_nothing_to_caption_writes_nothing(tmp_path):
    assert captions.write(tmp_path / "x.ass", 0, 10) is None


def test_filter_arg_escapes_windows_paths(tmp_path):
    arg = captions.filter_arg(tmp_path / "a.ass")
    assert "\\:" in arg and "\\\\" not in arg and arg.startswith("ass='")


def test_teaser_fades_into_the_main_video():
    short = composer.Short(10, 30, teaser_span=(19.25, 20.75))
    assert composer.boundary_fades(short, 0, short.teaser) == (0.0, pytest.approx(0.4))
    assert composer.boundary_fades(short, 1, 20) == (pytest.approx(0.4), 0.0)
    assert composer.boundary_fades(short, 2, 5) == (0.0, 0.0)
    assert composer.boundary_fades(composer.Short(10, 30), 0, 20) == (0.0, 0.0)      # no teaser, no fade
    assert composer.fade_video("v0", "vf0", 1.5, 0.0, 0.4) == "[v0]fade=t=out:st=1.100:d=0.400[vf0]"
    assert composer.fade_video("v1", "vf1", 9, 0.4, 0.0) == "[v1]fade=t=in:st=0:d=0.400[vf1]"


def test_teaser_adds_length():
    short = composer.Short(10, 30, teaser_span=(18.0, 21.0))
    assert short.length == 23
    assert composer.Short(10, 30).length == 20


def test_filtergraph_labels_are_unique_per_input():
    from pathlib import Path

    from src import video_io
    info = video_io.VideoInfo(Path("x.mp4"), 1920, 1080, 30, 60)
    settings = shorts.Settings.load()
    a, _ = shorts.filtergraph(shorts.plan(info, settings), settings, "0:v", "v0", tag="0")
    b, _ = shorts.filtergraph(shorts.plan(info, settings), settings, "1:v", "v1", tag="1")
    assert "[bg0]" in a and "[bg1]" in b and "[bg0]" not in b


def test_scene_cuts_find_jumps():
    rng = np.random.default_rng(0)
    first, second = rng.normal(size=8), rng.normal(size=8)
    vecs = np.array([first] * 20 + [second] * 20, dtype=np.float32)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
    emb = SimpleNamespace(frames=40, vectors=vecs, times=np.arange(40) / 10)
    assert visual.scene_cuts(emb, 0.8) == [2.0]


def test_snap_to_scene_cuts():
    clip = {"min": 10, "scene_cut": {"snap_s": 1.5}}
    assert engine._snap_cuts(20.0, 40.0, [19.0, 41.0], clip) == (19.05, 40.95)
    assert engine._snap_cuts(20.0, 40.0, [15.0, 45.0], clip) == (20.0, 40.0)
    # never snap the end so close that the clip gets shorter than min
    assert engine._snap_cuts(20.0, 31.0, [29.8], clip) == (20.0, 31.0)


def test_captions_follow_the_cuts(tmp_path):
    ws = [Word(14.0, 14.4, "depois", "pt")]
    path = captions.write(tmp_path / "c.ass", 0, 20, caption=CAPTION_DEFAULT, voice_words=ws, pieces=[(0, 5), (12, 20)])
    line = next(l for l in path.read_text(encoding="utf-8").splitlines() if l.startswith("Dialogue"))
    assert line.startswith("Dialogue: 0,0:00:07.00")            # 5 s kept, then 2 s into the second piece


def test_game_ducks_under_a_separate_voice_track():
    cfg = {"duck": True, "duck_threshold": 0.03, "duck_ratio": 6, "duck_release_ms": 400, "denoise_nf": -25}
    graph = composer._audio_graph(0, 2, 1, cfg)
    assert "sidechaincompress" in graph and "[0:a:1]afftdn" in graph and graph.endswith("[a0]")
    assert "sidechaincompress" not in composer._audio_graph(0, 2, None, cfg)
    assert composer._audio_graph(0, 1, None, cfg) == "[0:a:0]anull[a0]"


def test_reel_audio_is_stamped_continuously(tmp_path):
    """loudnorm hands on its first ~2.5 s with squeezed timestamps; VLC then drops them and the reel starts mute."""
    import subprocess

    from src import video_io

    clip = tmp_path / "c.mp4"
    subprocess.run([video_io.ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:r=30:d=8",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=8", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-shortest", str(clip)], check=True)
    info = video_io.probe(clip)
    dest = tmp_path / "reel.mp4"
    composer.render(clip, dest, composer.Short(1.0, 7.0, segments=[(1.0, 3.0), (4.0, 7.0)]), shorts.Settings.load(),
                    info, audio_tracks=1)
    rows = [r.split(",") for r in subprocess.run(
        [video_io.ffmpeg_exe(), "-v", "error", "-i", str(dest), "-map", "0:a", "-c", "copy", "-f", "framecrc", "-"],
        capture_output=True, text=True, check=True).stdout.splitlines() if r and not r.startswith("#")]
    pts = [int(r[2]) for r in rows]
    assert all(b - a == 1024 for a, b in zip(pts, pts[1:])), "audio packets must follow each other 1024 samples apart"


def _render_with(monkeypatch, tmp_path, run):
    from pathlib import Path

    from src import video_io
    monkeypatch.setattr(video_io, "_encoder", lambda: ("libx264", []))
    monkeypatch.setattr(video_io, "ffmpeg_exe", lambda: "ffmpeg")
    monkeypatch.setattr(video_io, "_run", run)
    info = video_io.VideoInfo(Path("x.mp4"), 1920, 1080, 30, 60)
    dest = tmp_path / "reel.mp4"
    dest.write_bytes(b"old reel")
    return dest, lambda: composer.render(Path("x.mp4"), dest, composer.Short(0, 10), shorts.Settings.load(), info,
                                         audio_tracks=0)


def test_render_goes_to_a_part_file_and_replaces_the_reel_only_on_success(monkeypatch, tmp_path):
    from pathlib import Path

    def run(args, cancel=None):
        Path(args[-1]).write_bytes(b"new reel")
        assert Path(args[-1]).name == "reel.part.mp4"

    dest, go = _render_with(monkeypatch, tmp_path, run)
    go()
    assert dest.read_bytes() == b"new reel" and not (tmp_path / "reel.part.mp4").exists()


def test_a_cancelled_render_leaves_the_existing_reel_alone(monkeypatch, tmp_path):
    from pathlib import Path

    def run(args, cancel=None):
        Path(args[-1]).write_bytes(b"")           # ffmpeg had begun the file
        raise RuntimeError("cancelled")

    dest, go = _render_with(monkeypatch, tmp_path, run)
    with pytest.raises(RuntimeError):
        go()
    assert dest.read_bytes() == b"old reel" and not (tmp_path / "reel.part.mp4").exists()


def test_a_dry_cut_or_own_fade_length_at_the_teaser_boundary():
    short = composer.Short(10, 30, teaser_span=(15.0, 16.5), fade_s=0.0)
    assert composer.boundary_fades(short, 0, short.teaser) == (0.0, 0.0)
    assert composer.boundary_fades(short, 1, 20) == (0.0, 0.0)
    short.fade_s = 0.6
    assert composer.boundary_fades(short, 0, short.teaser) == (0.0, pytest.approx(0.6))

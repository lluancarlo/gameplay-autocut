"""cuts.py: a reel's folder, its cut out of the recording, its preview, its render, and older reels moved in."""

import subprocess
from types import SimpleNamespace

import numpy as np
import pytest

from src import config, cuts, library, reel_elements, shorts, video_io, youtube


def _recording(path, seconds=10, gop=15):
    """A 30 fps test picture with a tone, a keyframe every `gop` frames."""
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([video_io.ffmpeg_exe(), "-y", "-loglevel", "error",
                    "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=30:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    "-c:v", "libx264", "-g", str(gop), "-keyint_min", str(gop), "-bf", "0", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", str(path)], check=True)
    return path


def _analysis(path):
    moment = SimpleNamespace(peak=5.0, start=4.2, end=7.0, label="chase", ai={"title": "Big jump", "best_at": 5.5})
    word = SimpleNamespace(start=5.0, end=5.4, text="wow")
    return SimpleNamespace(path=path, moments=[moment], menus=[(1.0, 2.0), (6.0, 6.5)], player_words=[word],
                           game_words=[], voice={"mode": "track", "track": 1}, duration=10.0, game="gta6")


def _gray(path, t):
    out = subprocess.run([video_io.ffmpeg_exe(), "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(path),
                          "-frames:v", "1", "-vf", "scale=160:90,format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(out, np.uint8).astype(float)


def test_a_new_reel_knows_its_clip_and_keeps_only_what_is_inside_the_cut(tmp_path):
    analysis = _analysis(tmp_path / "rec.mp4")
    reel = cuts.new(analysis.path, analysis, 0, 4.2, 7.0)
    assert reel.folder.parent == library.folder(analysis.path) / "reels" and reel.id.startswith("00m05s-")
    assert reel.menus == [(6.0, 6.5)] and [w.text for w in reel.words] == ["wow"] and reel.voice_track == 1
    assert reel.title == "Big jump" and reel.moment == "5.0" and not reel.has_cut()
    reel.edits = reel_elements.ReelEdits(teaser=(5.0, 6.0), title="Mine")
    reel.framing = {"mode": "webcam", "zoom": 0.7}
    reel.save()
    again = cuts.load(reel.folder)
    assert again.data() == reel.data() and again.words[0].start == 5.0
    cuts.refresh(again, analysis, 4.6, 5.4)                    # moved in Moments: the teaser stays inside
    assert 4.6 <= again.edits.teaser[0] < again.edits.teaser[1] <= 5.4 and again.edits.title == "Mine"


def test_the_cut_and_its_preview_line_up_with_the_recording(tmp_path):
    source = _recording(tmp_path / "rec.mp4")
    analysis = _analysis(source)
    reel = cuts.make(cuts.new(source, analysis, 0, 4.2, 7.0), source)
    assert reel.has_cut() and reel.cut_file.suffix == ".mp4" and reel.preview_file.name == "3_preview.mkv"
    assert reel.offset == pytest.approx(4.0, abs=0.04)          # the keyframe before 4.2 s
    assert reel.preview_offset == pytest.approx(reel.offset, abs=0.04)
    for t in (4.5, 6.2):                                       # the same picture at the same recording second
        want = _gray(source, t)
        assert np.abs(_gray(reel.cut_file, t - reel.offset) - want).mean() < 2
        assert np.abs(_gray(reel.preview_file, t - reel.preview_offset) - want).mean() < 6
    info = video_io.probe(reel.preview_file)
    assert (info.width, info.height) == (320, 180)              # never blown up to 1080p
    assert cuts.load(reel.folder).cut_at and not cuts.load(reel.folder).pending


def test_cutting_again_replaces_the_files_and_keeps_the_edits(tmp_path):
    source = _recording(tmp_path / "rec.mp4")
    analysis = _analysis(source)
    reel = cuts.make(cuts.new(source, analysis, 0, 4.2, 7.0), source)
    reel.edits = reel_elements.ReelEdits(title="Mine")
    reel.save()
    cuts.refresh(reel, analysis, 3.2, 7.0)                    # a second earlier
    cuts.make(reel, source)
    again = cuts.load(reel.folder)
    assert again.offset == pytest.approx(3.0, abs=0.04) and again.edits.title == "Mine"
    assert sorted(p.name for p in reel.folder.iterdir()) == ["2_cut.mp4", "3_preview.mkv", "reel.json"]
    cuts.remove_cut(again)
    left = cuts.load(reel.folder)
    assert not left.has_cut() and left.edits.title == "Mine"


def test_a_missing_recording_is_said_plainly(tmp_path):
    analysis = _analysis(tmp_path / "gone.mp4")
    with pytest.raises(FileNotFoundError):
        cuts.make(cuts.new(analysis.path, analysis, 0, 4.2, 7.0), analysis.path)


def test_render_reads_the_reels_own_files_in_recording_seconds(tmp_path):
    source = _recording(tmp_path / "rec.mp4")
    reel = cuts.make(cuts.new(source, _analysis(source), 0, 4.2, 7.0), source)
    reel.edits = reel_elements.ReelEdits(template=reel_elements.Template(teaser=True))
    source.unlink()                                            # the recording is not needed any more
    out = cuts.render(reel, shorts.Settings.load(), "bars", log=lambda _l: None)
    info = video_io.probe(out)
    assert out == reel.final_file and (info.width, info.height) == (1080, 1920)
    # 2.8 s cut, 0.5 s of menu out, a 1.5 s teaser in front
    assert info.duration == pytest.approx(2.8 - 0.5 + 1.5, abs=0.15)
    assert cuts.load(reel.folder).rendered_at and not cuts.load(reel.folder).outdated()


def test_the_preview_is_rendered_unless_the_framing_needs_more_pixels():
    small = SimpleNamespace(width=1920, height=1080)
    settings = shorts.Settings.load(zoom=0.5)
    assert not cuts.needs_more(small, settings, "bars")          # 960 px of 1080: plenty
    assert cuts.needs_more(small, shorts.Settings.load(zoom=1.2), "bars")
    assert not cuts.needs_more(SimpleNamespace(width=0, height=0), settings, "bars")


def test_an_older_builds_reels_move_into_folders_of_their_own(tmp_path):
    source = tmp_path / "rec.mp4"
    source.write_bytes(b"recording")
    analysis = _analysis(source)
    old = library.reels_dir(source) / "rec_00m04s.mp4"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"reel")
    sent = library.reels_dir(source) / "rec_00m09s.mp4"
    sent.write_bytes(b"sent")
    youtube.record_render("gta6", [(old, 4.2, 7.0, "Big jump", ""), (sent, 9.0, 9.5, "Other", "")])
    videos = youtube.VideoList.load()
    videos.shorts[1].video_id = "abc"                          # on YouTube already
    videos.save()
    reel_elements.save_edits(source, {reel_elements.key(4.2, 7.0): reel_elements.ReelEdits(title="Typed")})
    moved = cuts.adopt(source, analysis, [(4.2, 7.0)], youtube.VideoList.load())
    assert len(moved) == 1 and not old.exists() and sent.exists()        # 9 s matches no moment: it stays
    reel = moved[0]
    assert reel.final_file.read_bytes() == b"reel" and reel.pending and reel.edits.title == "Typed"
    videos = youtube.VideoList.load()
    assert videos.file(videos.shorts[0]) == reel.final_file
    assert cuts.adopt(source, analysis, [(4.2, 7.0)], videos) == []      # once
    assert [r.id for r in cuts.of_recording(library.folder(source))] == [reel.id]
    assert cuts.for_file(reel.final_file).id == reel.id and cuts.for_file(sent) is None


def test_reels_are_listed_by_recording(tmp_path):
    for name in ("a.mp4", "b.mp4"):
        path = tmp_path / name
        path.write_bytes(name.encode() * 100)
        library.remember(path, "gta6")
        analysis = _analysis(path)
        cuts.new(path, analysis, 0, 4.2, 7.0).save()
    found = cuts.everything()
    assert len(found) == 2 and {r.recording for r in found} == {library.folder(tmp_path / n).name for n in ("a.mp4", "b.mp4")}
    assert cuts.find(found[0].id).id == found[0].id and config.DATA_DIR in found[0].folder.parents

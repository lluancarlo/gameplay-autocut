"""Create -> Upload: the `<recording>_shorts.json` ShortsStep._write_titles leaves beside the reels.

_write_titles only reads `clips`, `rendered` and `analysis` off the step, so it runs here on a plain
namespace: no window, no QApplication.
"""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from src import youtube  # noqa: E402
from src.steps import ShortsStep  # noqa: E402


def _step(tmp_path, clips, rendered_names):
    """A stand-in for ShortsStep: clips are (start, end, peak, label, ai), rendered maps (start, end) -> reel."""
    out = tmp_path / "reels"
    out.mkdir(exist_ok=True)
    rendered = {}
    for clip, name in zip(clips, rendered_names):
        if name:
            path = out / name
            path.write_bytes(b"\0")
            rendered[clip[:2]] = path
    analysis = SimpleNamespace(path=tmp_path / "rec" / "stream 2026.mkv", game="gta6")
    return SimpleNamespace(clips=clips, rendered=rendered, analysis=analysis), out


CLIPS = [
    (736.784, 779.5, 750.0, "destruction", {"title": "Truck flipped", "description": "Full send."}),
    (100.0, 118.25, 110.0, "chase", None),                                     # no AI review
    (2872.0, 2890.7, 2880.0, "gunfight", {"title": "Not rendered"}),
    (50.0, 70.0, 60.0, "crash", {"title": "", "description": "Only a description"}),
]


def test_write_titles_writes_the_manifest_beside_the_reels(tmp_path):
    step, out = _step(tmp_path, CLIPS, ["a.mp4", "b.mp4", None, "d.mp4"])
    ShortsStep._write_titles(step)

    assert (out / "stream 2026_titles.txt").is_file()
    path = out / "stream 2026_shorts.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["source"] == str(step.analysis.path) and raw["game"] == "gta6"

    manifest = youtube.Manifest.load(path)
    # only rendered clips, in recording order; the label stands in for a missing AI title
    assert [(s.file, s.start, s.end, s.title, s.description) for s in manifest.shorts] == [
        ("d.mp4", 50.0, 70.0, "crash", ""),                # the game has no description: empty, not the AI's
        ("b.mp4", 100.0, 118.25, "chase", ""),
        ("a.mp4", 736.78, 779.5, "Truck flipped", ""),
    ]
    assert all(manifest.file(s).is_file() for s in manifest.shorts)
    assert not any(s.uploaded or s.publish_at for s in manifest.shorts)


def test_a_rerender_keeps_tab5_edits_and_uploads_and_only_refreshes_the_cut(tmp_path):
    step, out = _step(tmp_path, CLIPS[:2], ["a.mp4", "b.mp4"])
    ShortsStep._write_titles(step)
    path = youtube.manifest_path(out, step.analysis.path)

    manifest = youtube.Manifest.load(path)
    first = next(s for s in manifest.shorts if s.file == "a.mp4")
    first.title, first.publish_at, first.video_id = "Edited in Upload", "2026-12-02T18:00", "abc123"
    manifest.save()

    # the same reel trimmed in AI Moments and rendered again; a new clip rendered alongside it
    trimmed = (740.0, 779.5, 750.0, "destruction", {"title": "Truck flipped"})
    step.clips = [trimmed, CLIPS[3]]
    step.rendered = {trimmed[:2]: out / "a.mp4", CLIPS[3][:2]: out / "d.mp4"}
    (out / "d.mp4").write_bytes(b"\0")
    ShortsStep._write_titles(step)

    shorts = {s.file: s for s in youtube.Manifest.load(path).shorts}
    assert list(shorts) == ["d.mp4", "b.mp4", "a.mp4"]          # b was not rendered now and stays
    a = shorts["a.mp4"]
    assert (a.title, a.publish_at, a.video_id, a.start) == ("Edited in Upload", "2026-12-02T18:00", "abc123", 740.0)


def test_an_unreadable_manifest_is_replaced_rather_than_losing_the_render(tmp_path):
    step, out = _step(tmp_path, CLIPS[:1], ["a.mp4"])
    path = youtube.manifest_path(out, step.analysis.path)
    path.write_text("{ not json", encoding="utf-8")
    ShortsStep._write_titles(step)
    assert [s.file for s in youtube.Manifest.load(path).shorts] == ["a.mp4"]


def test_a_manifest_problem_never_spoils_the_render(tmp_path, monkeypatch):
    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(youtube, "record_render", fail)
    step, out = _step(tmp_path, CLIPS[:1], ["a.mp4"])
    ShortsStep._write_titles(step)                                # no exception
    assert (out / "stream 2026_titles.txt").is_file()


def test_nothing_is_written_without_an_analysis_or_a_reel(tmp_path):
    step, out = _step(tmp_path, CLIPS, [None, None, None, None])
    ShortsStep._write_titles(step)
    step, out = _step(tmp_path, CLIPS, ["a.mp4"])
    step.analysis = None
    ShortsStep._write_titles(step)
    assert not list(out.glob("*.json")) and not list(out.glob("*.txt"))


def test_record_render_called_directly_and_the_old_titles_txt_opens_as_a_manifest(tmp_path):
    reel = tmp_path / "clip1.mp4"
    reel.write_bytes(b"\0")
    source = Path("D:/rec/session.mkv")
    path = youtube.record_render(tmp_path, source, "gta6", [(reel, 12.345, 30.0, "Title", "Desc")])
    assert path == tmp_path / "session_shorts.json"
    short, = youtube.Manifest.load(path).shorts
    assert (short.file, short.start, short.end, short.title) == ("clip1.mp4", 12.35, 30.0, "Title")

    # a recording rendered before manifests: its _titles.txt opens, a manifest beside it wins
    old = tmp_path / "older_titles.txt"
    old.write_text("x.mp4\n  Title: Old one\n  Description: From before\n\n", encoding="utf-8")
    loaded = youtube.Manifest.load(old)
    assert loaded.path.name == "older_shorts.json"
    assert [(s.file, s.title, s.description) for s in loaded.shorts] == [("x.mp4", "Old one", "From before")]
    (tmp_path / "session_titles.txt").write_text("other.mp4\n", encoding="utf-8")
    assert [s.file for s in youtube.Manifest.load(tmp_path / "session_titles.txt").shorts] == ["clip1.mp4"]


def test_a_title_typed_in_tab4_is_the_upload_title(tmp_path):
    from src import reel_elements
    from src.steps import upload_title

    step, out = _step(tmp_path, CLIPS[:2], ["a.mp4", "b.mp4"])
    edits = {reel_elements.key(*CLIPS[0][:2]): reel_elements.ReelEdits(title="My own title")}
    assert upload_title(CLIPS[0], edits) == "My own title"
    ShortsStep._write_titles(step, edits)
    path = youtube.manifest_path(out, step.analysis.path)
    titles = {s.file: s.title for s in youtube.Manifest.load(path).shorts}
    assert titles["a.mp4"] == "My own title" and titles["b.mp4"] == "chase"
    assert "Title: My own title" in (out / "stream 2026_titles.txt").read_text(encoding="utf-8")

    edits[reel_elements.key(*CLIPS[0][:2])].title = "Typed again"      # a later render takes the newer word
    ShortsStep._write_titles(step, edits)
    assert {s.file: s.title for s in youtube.Manifest.load(path).shorts}["a.mp4"] == "Typed again"


def test_without_a_typed_title_the_ai_title_or_label_is_used(tmp_path):
    from src.steps import upload_title

    assert upload_title(CLIPS[0], {}) == CLIPS[0][4]["title"]
    assert upload_title(CLIPS[1], {}) == "chase"

"""Create -> Upload: what ShortsStep._write_titles puts in the video list and in `_titles.txt`.

_write_titles only reads `clips`, `rendered` and `analysis` off the step, so it runs here on a plain
namespace: no window, no QApplication.
"""

import os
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


def _listed():
    """The video list as written, by file name."""
    videos = youtube.VideoList.load()
    return {videos.file(s).name: s for s in videos.shorts}


def test_write_titles_lists_the_reels(tmp_path):
    step, out = _step(tmp_path, CLIPS, ["a.mp4", "b.mp4", None, "d.mp4"])
    ShortsStep._write_titles(step)

    assert (out / "stream 2026_titles.txt").is_file() and not list(out.glob("*.json"))

    videos = youtube.VideoList.load()
    assert videos.path == youtube.list_path()
    # only rendered clips; the label stands in for a missing AI title
    assert sorted((videos.file(s).name, s.start, s.end, s.title, s.description, s.game) for s in videos.shorts) == [
        ("a.mp4", 736.78, 779.5, "Truck flipped", "", "gta6"),
        ("b.mp4", 100.0, 118.25, "chase", "", "gta6"),
        ("d.mp4", 50.0, 70.0, "crash", "", "gta6"),       # the game has no description: empty, not the AI's
    ]
    assert all(videos.file(s).is_file() for s in videos.shorts)
    assert not any(s.uploaded or s.publish_at for s in videos.shorts)


def test_a_rerender_keeps_edits_and_uploads_and_only_refreshes_the_cut(tmp_path):
    step, out = _step(tmp_path, CLIPS[:2], ["a.mp4", "b.mp4"])
    ShortsStep._write_titles(step)

    videos = youtube.VideoList.load()
    first = next(s for s in videos.shorts if videos.file(s).name == "a.mp4")
    first.title, first.publish_at, first.video_id = "Edited in Upload", "2026-12-02T18:00", "abc123"
    videos.save()

    # the same reel trimmed in AI Moments and rendered again; a new clip rendered alongside it
    trimmed = (740.0, 779.5, 750.0, "destruction", {"title": "Truck flipped"})
    step.clips = [trimmed, CLIPS[3]]
    step.rendered = {trimmed[:2]: out / "a.mp4", CLIPS[3][:2]: out / "d.mp4"}
    (out / "d.mp4").write_bytes(b"\0")
    ShortsStep._write_titles(step)

    shorts = _listed()
    assert sorted(shorts) == ["a.mp4", "b.mp4", "d.mp4"]          # b was not rendered now and stays
    a = shorts["a.mp4"]
    assert (a.title, a.publish_at, a.video_id, a.start) == ("Edited in Upload", "2026-12-02T18:00", "abc123", 740.0)


def test_an_unreadable_list_is_kept_as_bad_rather_than_losing_the_render(tmp_path):
    step, out = _step(tmp_path, CLIPS[:1], ["a.mp4"])
    path = youtube.list_path()
    path.parent.mkdir(parents=True)
    path.write_text("{ not json", encoding="utf-8")
    ShortsStep._write_titles(step)
    assert list(_listed()) == ["a.mp4"]
    assert path.with_name(path.name + ".bad").read_text(encoding="utf-8") == "{ not json"


def test_a_list_problem_never_spoils_the_render(tmp_path, monkeypatch):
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
    assert not youtube.list_path().exists() and not list(out.glob("*.txt"))


def test_record_render_keeps_one_entry_a_file(tmp_path):
    reel = tmp_path / "clip1.mp4"
    reel.write_bytes(b"\0")
    youtube.record_render("gta6", [(reel, 12.345, 30.0, "Title", "Desc")])
    youtube.record_render("gta6", [(reel, 13.0, 31.0, "AI again", "new")])
    short, = youtube.VideoList.load().shorts
    assert (short.start, short.end, short.title, short.description) == (13.0, 31.0, "Title", "Desc")


def test_a_title_typed_in_tab4_is_the_upload_title(tmp_path):
    from src import reel_elements
    from src.steps import upload_title

    step, out = _step(tmp_path, CLIPS[:2], ["a.mp4", "b.mp4"])
    edits = {reel_elements.key(*CLIPS[0][:2]): reel_elements.ReelEdits(title="My own title")}
    assert upload_title(CLIPS[0], edits) == "My own title"
    ShortsStep._write_titles(step, edits)
    titles = {name: s.title for name, s in _listed().items()}
    assert titles["a.mp4"] == "My own title" and titles["b.mp4"] == "chase"
    assert "Title: My own title" in (out / "stream 2026_titles.txt").read_text(encoding="utf-8")

    edits[reel_elements.key(*CLIPS[0][:2])].title = "Typed again"      # a later render takes the newer word
    ShortsStep._write_titles(step, edits)
    assert _listed()["a.mp4"].title == "Typed again"


def test_without_a_typed_title_the_ai_title_or_label_is_used(tmp_path):
    from src.steps import upload_title

    assert upload_title(CLIPS[0], {}) == CLIPS[0][4]["title"]
    assert upload_title(CLIPS[1], {}) == "chase"

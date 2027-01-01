"""Edit -> Upload: what ShortsStep._record puts in the video list and in `_titles.txt`.

_record reads only the reels it is given (cuts.ReelCut, in their folders) and `prefs` off the step, so it
runs here on a plain namespace: no window, no QApplication.
"""

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from src import cuts, reel_elements, youtube  # noqa: E402
from src.steps import ShortsStep  # noqa: E402

SOURCE = "stream 2026.mkv"
CLIPS = [  # id, start, end, label, ai
    ("a", 736.784, 779.5, "destruction", {"title": "Truck flipped", "description": "Full send."}),
    ("b", 100.0, 118.25, "chase", None),                                      # no AI review
    ("c", 2872.0, 2890.7, "gunfight", {"title": "Not rendered"}),
    ("d", 50.0, 70.0, "crash", {"title": "", "description": "Only a description"}),
]


def _reels(tmp_path, clips, rendered=True):
    """Each clip as a reel in tmp_path/rec/reels/<id>/, with its 4_final when `rendered`."""
    out = []
    for reel_id, start, end, label, ai in clips:
        reel = cuts.ReelCut(folder=tmp_path / "rec" / "reels" / reel_id, id=reel_id, source=str(tmp_path / SOURCE),
                            recording="rec", game="gta6", label=label, ai=ai or {}, start=start, end=end)
        reel.save()
        if rendered:
            reel.final_file.write_bytes(b"\0")
        out.append(reel)
    return out


def _step():
    step = SimpleNamespace(prefs=None)
    step._write_titles = lambda reel, made=None: ShortsStep._write_titles(step, reel, made)
    step._record_picks = lambda reels: None
    return step


def _listed():
    """The video list as written, by reel id."""
    videos = youtube.VideoList.load()
    return {videos.file(s).parent.name: s for s in videos.shorts}


def _titles(tmp_path):
    return tmp_path / "rec" / "reels" / "stream 2026_titles.txt"


def test_record_lists_the_reels(tmp_path):
    reels = _reels(tmp_path, [c for c in CLIPS if c[0] != "c"])
    _reels(tmp_path, CLIPS[2:3], rendered=False)
    ShortsStep._record(_step(), reels)

    assert _titles(tmp_path).is_file()
    videos = youtube.VideoList.load()
    assert videos.path == youtube.list_path()
    # only rendered reels; the label stands in for a missing AI title
    assert sorted((videos.file(s).parent.name, s.start, s.end, s.title, s.description, s.game) for s in videos.shorts) == [
        ("a", 736.78, 779.5, "Truck flipped", "", "gta6"),
        ("b", 100.0, 118.25, "chase", "", "gta6"),
        ("d", 50.0, 70.0, "crash", "", "gta6"),       # the game has no description: empty, not the AI's
    ]
    assert all(videos.file(s).name == cuts.FINAL and videos.file(s).is_file() for s in videos.shorts)
    assert not any(s.uploaded or s.publish_at for s in videos.shorts)
    text = _titles(tmp_path).read_text(encoding="utf-8")
    assert "Truck flipped" in text and "Not rendered" not in text


def test_a_rerender_keeps_edits_and_uploads_and_only_refreshes_the_cut(tmp_path):
    a, b = _reels(tmp_path, CLIPS[:2])
    ShortsStep._record(_step(), [a, b])

    videos = youtube.VideoList.load()
    first = next(s for s in videos.shorts if videos.file(s).parent.name == "a")
    first.title, first.publish_at, first.video_id = "Edited in Upload", "2026-12-02T18:00", "abc123"
    videos.save()

    # the same reel cut again (moved in Moments) and rendered again; another reel rendered alongside it
    a.start = 740.0
    d, = _reels(tmp_path, CLIPS[3:])
    ShortsStep._record(_step(), [a, d])

    shorts = _listed()
    assert sorted(shorts) == ["a", "b", "d"]          # b was not rendered now and stays
    s = shorts["a"]
    assert (s.title, s.publish_at, s.video_id, s.start) == ("Edited in Upload", "2026-12-02T18:00", "abc123", 740.0)


def test_an_unreadable_list_is_kept_as_bad_rather_than_losing_the_render(tmp_path):
    reels = _reels(tmp_path, CLIPS[:1])
    path = youtube.list_path()
    path.parent.mkdir(parents=True)
    path.write_text("{ not json", encoding="utf-8")
    ShortsStep._record(_step(), reels)
    assert list(_listed()) == ["a"]
    assert path.with_name(path.name + ".bad").read_text(encoding="utf-8") == "{ not json"


def test_a_list_problem_never_spoils_the_render(tmp_path, monkeypatch):
    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(youtube, "record_render", fail)
    ShortsStep._record(_step(), _reels(tmp_path, CLIPS[:1]))          # no exception
    assert _titles(tmp_path).is_file()


def test_nothing_is_written_without_a_reel(tmp_path):
    ShortsStep._record(_step(), [])
    assert not youtube.list_path().exists()


def test_record_render_keeps_one_entry_a_file(tmp_path):
    reel = tmp_path / "clip1.mp4"
    reel.write_bytes(b"\0")
    youtube.record_render("gta6", [(reel, 12.345, 30.0, "Title", "Desc")])
    youtube.record_render("gta6", [(reel, 13.0, 31.0, "AI again", "new")])
    short, = youtube.VideoList.load().shorts
    assert (short.start, short.end, short.title, short.description) == (13.0, 31.0, "Title", "Desc")


def test_a_title_typed_in_edit_is_the_upload_title(tmp_path):
    a, b = _reels(tmp_path, CLIPS[:2])
    a.edits = reel_elements.ReelEdits(title="My own title")
    assert cuts.upload_title(a) == "My own title"
    ShortsStep._record(_step(), [a, b])
    titles = {name: s.title for name, s in _listed().items()}
    assert titles["a"] == "My own title" and titles["b"] == "chase"     # only a's: every reel's file is 4_final.mp4
    assert "Title: My own title" in _titles(tmp_path).read_text(encoding="utf-8")

    a.edits.title = "Typed again"                                       # a later render takes the newer word
    ShortsStep._record(_step(), [a])
    assert _listed()["a"].title == "Typed again"


def test_without_a_typed_title_the_ai_title_or_label_is_used(tmp_path):
    a, b = _reels(tmp_path, CLIPS[:2])
    assert cuts.upload_title(a) == "Truck flipped"
    assert cuts.upload_title(b) == "chase"

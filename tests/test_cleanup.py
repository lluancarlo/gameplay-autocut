"""What the clean-up removes, and what it never does."""

import json
import os
from datetime import datetime, timedelta

import pytest

from src import cleanup, config, library, youtube

NOW = datetime(2026, 6, 30, 12, 0)


def _ago(days):
    return (NOW - timedelta(days=days)).isoformat(timespec="minutes")


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "cache")
    return tmp_path / "cache"


def _file(path, size=10, age=100):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    stamp = (NOW - timedelta(days=age)).timestamp()
    os.utime(path, (stamp, stamp))
    return path


def _recording(name, used, source=""):
    folder = library.videos_dir() / name
    _file(folder / "video.json", 0).write_text(json.dumps({"used": _ago(used), "source": source}))
    return folder


def _names(items):
    return sorted(i.path.relative_to(config.DATA_DIR).as_posix() for i in items)


def test_only_the_index_of_an_unused_recording_goes(cache):
    old, new = _recording("old", 31), _recording("new", 29)
    for folder in (old, new):
        for name in ("0-0/vision-a-10fps.npz", "0-0/voice/sounds.npz", "0-0/words-v3.json", "0-0/judge-x.json"):
            _file(folder / "analysis" / name)
        _file(folder / "clips.json")
    _file(cache / "old-analysis" / "k" / "a.npz")
    _file(cache / "models" / "x.part")
    _file(cache / "models" / "model.gguf")
    items = cleanup.plan(now=NOW)
    assert _names(items) == ["models/x.part", "old-analysis/k/a.npz", "videos/old/analysis/0-0/vision-a-10fps.npz",
                             "videos/old/analysis/0-0/voice/sounds.npz"]
    assert _names(cleanup.plan(open_folders=[old], now=NOW)) == ["models/x.part", "old-analysis/k/a.npz"]
    assert cleanup.delete(items) == 40 and not (cache / "old-analysis").exists()
    assert (old / "clips.json").is_file() and (new / "analysis/0-0/vision-a-10fps.npz").is_file()


def test_only_reels_public_for_two_weeks_go(cache):
    folder = _recording("r", 1)

    def short(name, age=100, **more):
        _file(folder / "reels" / f"{name}.mp4", age=age)
        given = dict(video_id=name, privacy="public", publish_at=_ago(20), uploaded_at=_ago(40))
        return youtube.Short(f"../videos/r/reels/{name}.mp4", **{**given, **more})

    shorts = [short("due"), short("fresh", publish_at=_ago(13)), short("scheduled", privacy="private"),
              short("unlisted", privacy="unlisted"), short("waiting", video_id=None), short("removed", removed=True),
              short("rendered-again", age=2)]
    outside = _file(cache.parent / "mine.mp4")
    shorts.append(youtube.Short(str(outside), video_id="o", privacy="public", publish_at=_ago(20),
                                uploaded_at=_ago(40)))
    youtube.VideoList(youtube.list_path(), shorts).save()
    assert _names(cleanup.plan(now=NOW)) == ["videos/r/reels/due.mp4"]


def test_over_the_limit_younger_indexes_go_oldest_first_and_nothing_else(cache, tmp_path, monkeypatch):
    monkeypatch.setattr(cleanup, "GB", 1)                   # limits in bytes
    source = _file(tmp_path / "rec.mkv")
    for name, used, where in (("a", 10, str(source)), ("b", 5, str(source)), ("gone", 20, str(tmp_path / "no.mkv")),
                              ("today", 0, str(source))):
        _file(_recording(name, used, where) / "analysis" / "0-0" / "sounds.npz", 100)
    _file(library.videos_dir() / "a" / "reels" / "keep.mp4", 500)
    # the reels' folders do not count towards the limit (their cuts are only deleted by Clear cache)
    size = cleanup.size_of(library.videos_dir()) - cleanup.reels_size()
    limit = size - 50                                       # 50 bytes over, whatever the paths add to the size
    assert _names(cleanup.plan(limit, now=NOW)) == ["videos/a/analysis/0-0/sounds.npz"]
    assert _names(cleanup.plan(1, now=NOW)) == ["videos/a/analysis/0-0/sounds.npz", "videos/b/analysis/0-0/sounds.npz"]
    assert cleanup.plan(0, now=NOW) == []


def test_a_render_keeps_what_the_ai_saw(cache, tmp_path):
    reel = _file(tmp_path / "clip.mp4")
    youtube.record_render("gta6", [(reel, 1, 2, "T", "D")], reviews={reel: {"event": "chase", "score": 7}})
    mine = youtube.VideoList.load()
    assert (mine.shorts[0].event, mine.shorts[0].ai_score) == ("chase", 7)
    youtube.record_render("gta6", [(reel, 3, 4, "T", "D")], reviews={reel: {"event": "crash", "score": 8}})
    mine.save(keep_cuts=True)                       # Upload, holding the older copy
    kept, = youtube.VideoList.load().shorts
    assert (kept.start, kept.event, kept.ai_score) == (3, "crash", 8)


def test_the_app_starts_through_run_with_the_clean_up(cache, tmp_path, monkeypatch):
    """gui.run as the exe calls it, the window and its event loop faked."""
    widgets = pytest.importorskip("PySide6.QtWidgets")
    from src import gui, migrate, steps

    app = widgets.QApplication.instance() or widgets.QApplication([])
    monkeypatch.setattr(steps, "settings_file", lambda: tmp_path / "t.ini")
    monkeypatch.setattr(migrate, "needed", lambda: False)
    monkeypatch.setattr(gui, "adopt_legacy_settings", lambda: None)
    monkeypatch.setattr(gui, "MainWindow", lambda: type("W", (), {"show": lambda self: None})())
    monkeypatch.setattr(app, "exec", lambda: 0)
    old = _file(cache / "old-analysis" / "k" / "a.npz")
    assert gui.run() == 0 and not old.exists()

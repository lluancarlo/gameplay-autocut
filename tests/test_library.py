"""cache/: one folder per recording, kept cuts, removal, and the move from an older build."""

import json
import os
from types import SimpleNamespace

import pytest

from src import channel, config, library, migrate, reel_elements, youtube

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _video(path, content=b"abc"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content * 1000)
    return path


def test_a_renamed_or_moved_recording_keeps_its_folder(tmp_path):
    first = _video(tmp_path / "game.mp4")
    folder = library.remember(first, "gta6")
    moved = tmp_path / "done" / "renamed.mp4"
    moved.parent.mkdir()
    first.rename(moved)
    assert library.folder(moved) == folder
    assert library.folder(_video(tmp_path / "game.mp4", b"xyz")) != folder
    assert [d["game"] for _f, d in library.recordings()] == ["gta6"]


def test_cuts_and_selection_come_back(tmp_path):
    pytest.importorskip("PySide6")
    from src.steps import Session

    from src import cuts

    moments = [SimpleNamespace(start=10.0, end=20.0, peak=15.0, label="chase", ai=None),
               SimpleNamespace(start=40.0, end=50.0, peak=45.0, label="crash", ai={"title": "Boom"})]
    analysis = SimpleNamespace(path=_video(tmp_path / "game.mp4"), moments=moments, menus=[], player_words=[],
                               game_words=[], voice={}, duration=60.0, game="gta6")
    session = Session()
    session.load(analysis)
    session.set_range(1, 41.0, 52.0)
    reel = cuts.new(analysis.path, analysis, 1, 41.0, 52.0)       # what Select's Generate cut leaves
    reel.folder.mkdir(parents=True)
    reel.cut_file.write_bytes(b"\0")
    reel.preview_file.write_bytes(b"\0")
    reel.save()
    again = Session()
    again.load(analysis)
    assert again.ranges == [(10.0, 20.0), (41.0, 52.0)] and again.picked == {1}
    assert again.status(1) == "cut" and again.status(0) == ""
    again.set_range(1, 40.0, 52.0)                                 # moved in Moments after the cut
    assert again.status(1) == "changed"


def test_removal_waits_for_the_next_start_and_stays_inside_cache(tmp_path):
    folder = library.remember(_video(tmp_path / "game.mp4"))
    outside = _video(tmp_path / "keep" / "me.mp4")
    library.remove_later(folder)
    library.remove_later(outside.parent)
    assert folder.is_dir()
    assert library.apply_removals() == [] and not folder.exists() and outside.is_file()
    library.remove_later(config.DATA_DIR)
    library.apply_removals()
    assert not config.DATA_DIR.exists()


def test_the_last_report_is_kept():
    from datetime import date

    report = channel.Report(date(2026, 1, 1), date(2026, 1, 28), channel.Stats(views=3), channel.Stats(),
                            [channel.Video(video_id="a", views=3)], channel.Stats(views=1), "2026-01-02", 1)
    channel.save_report(report)
    assert channel.load_report(report.days) == report


def test_an_older_builds_data_moves_in_once(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    home, videos, downloads = tmp_path / "app", tmp_path / "Videos", tmp_path / "Downloads"
    monkeypatch.setattr(config, "_home", lambda: home)
    monkeypatch.setattr(config, "DATA_DIR", home / "cache")
    old = home / "GameplayAutoCut-data"
    for name in ("models/m.bin", "youtube/token.json", "youtube/history.json", "cache/0123/words.json"):
        _video(old / name)
    recording = _video(downloads / "done" / "game.mp4")
    _video(videos / "game_00m10s.mp4", b"reel")
    _video(videos / "unrelated.mp4")
    (videos / "game_titles.txt").write_text("t", encoding="utf-8")
    (videos / "game_shorts.json").write_text(json.dumps(
        {"source": str(downloads / "game.mp4"), "game": "gta6",
         "shorts": [{"file": "game_00m10s.mp4", "title": "T", "video_id": "abc"}]}), encoding="utf-8")
    (downloads / "done" / "game_reels.json").write_text("{}", encoding="utf-8")
    (home / "GameplayAutoCut.ini").write_text(
        f"[app]\nsource_dir={downloads.as_posix()}\ndest={videos.as_posix()}\n", encoding="utf-8")

    _video(home / "cache" / "models" / "already.bin")           # a folder that is there is merged into
    assert migrate.output_folder(tmp_path) == videos
    assert migrate.needed() and migrate.run(videos) == []
    cache = home / "cache"
    target = library.folder(recording)
    assert (target / "reels" / "game_00m10s.mp4").is_file() and (target / "reels.json").is_file()
    listed, = youtube.VideoList.load().shorts                 # the moved list is read into the new one
    assert (listed.video_id, listed.game) == ("abc", "gta6")
    assert (cache / "models" / "m.bin").is_file() and (cache / "account" / "token.json").is_file()
    assert (cache / "channel" / "history.json").is_file() and (cache / "old-analysis" / "0123").is_dir()
    assert "dest" not in (cache / "settings.ini").read_text(encoding="utf-8")
    assert sorted(p.name for p in videos.iterdir()) == ["unrelated.mp4"]
    assert sorted(p.name for p in home.iterdir()) == ["cache"] and not migrate.needed()
    assert recording.is_file() and not (downloads / "done" / "game_reels.json").exists()
    assert reel_elements.sidecar(recording).parent == target


def test_the_window_writes_nothing_outside_cache(tmp_path, monkeypatch):
    widgets = pytest.importorskip("PySide6.QtWidgets")
    _app = widgets.QApplication.instance() or widgets.QApplication([])
    from src.gui import MainWindow

    home = tmp_path / "app"
    home.mkdir()
    monkeypatch.setattr(config, "_home", lambda: home)
    monkeypatch.setattr(config, "DATA_DIR", home / "cache")
    window = MainWindow()
    window.prefs.set("app/min_score", 55)
    window.close()
    assert [p.name for p in home.iterdir()] == ["cache"] and (home / "cache" / "settings.ini").is_file()

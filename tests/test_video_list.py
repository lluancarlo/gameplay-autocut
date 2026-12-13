"""src/youtube.py: the one video list (cache/channel/uploads.json) and reading the channel into it."""

import json
from datetime import datetime

from src import config, library, youtube
from src.youtube import Short, VideoList


def _list(*shorts, channel=""):
    return VideoList(youtube.list_path(), list(shorts), channel)


def _old_reels(recording, shorts, game="gta6"):
    """What an older build left beside the reels of `recording` (a folder of cache/videos/)."""
    folder = library.videos_dir() / recording / "reels"
    folder.mkdir(parents=True)
    for short in shorts:
        if short.get("there", True):
            (folder / short["file"]).write_bytes(b"x")
    (folder / f"{recording}_shorts.json").write_text(json.dumps(
        {"source": f"D:/{recording}.mp4", "game": game,
         "shorts": [{k: v for k, v in s.items() if k != "there"} for s in shorts]}), encoding="utf-8")
    return folder


def test_the_list_round_trips_and_drops_empty_fields():
    shorts = [Short("../videos/a.mp4", "Truck flipped 😱", "Full send.", 1.5, 20.0, "2026-12-05T18:00", "abc",
                    "2026-12-01T10:00", "2026-12-05T21:00:00Z", game="gta6", channel="me", privacy="private"),
              Short("b.mp4")]
    _list(*shorts, channel="me").save()
    raw = json.loads(youtube.list_path().read_text(encoding="utf-8"))
    assert raw["videos"][1] == {"file": "b.mp4"} and raw["channel"] == "me"
    loaded = VideoList.load()
    assert (loaded.shorts, loaded.channel) == (shorts, "me")
    assert loaded.shorts[0].when() == datetime(2026, 12, 5, 18, 0) and loaded.shorts[1].when() is None
    assert not youtube.list_path().with_suffix(".tmp").exists()


def test_unknown_keys_and_nulls_are_tolerated():
    youtube.list_path().parent.mkdir(parents=True)
    youtube.list_path().write_text(json.dumps({"videos": [{"file": "a.mp4", "title": None, "future_key": 1,
                                                           "publish_at": "not a date"}]}), encoding="utf-8")
    short = VideoList.load().shorts[0]
    assert (short.title, short.description, short.when()) == ("", "", None)


def test_files_inside_cache_are_stored_relative(tmp_path):
    videos = _list(Short("old.mp4"))
    inside = config.DATA_DIR / "videos" / "rec" / "reels" / "a.mp4"
    assert videos.stored(inside) == "../videos/rec/reels/a.mp4"
    assert videos.file(Short(videos.stored(inside))).resolve() == inside.resolve()
    assert videos.file(Short()) is None
    short = videos.shorts[0]
    videos.relink(short, tmp_path / "moved.mp4")                   # renamed: the key stays
    assert (short.key, videos.file(short)) == ("old.mp4", (tmp_path / "moved.mp4").resolve())


def test_the_old_lists_beside_the_reels_start_the_list_once():
    _old_reels("first", [{"file": "a.mp4", "title": "Posted", "video_id": "v1", "there": False},
                         {"file": "b.mp4", "title": "Waiting"},
                         {"file": "gone.mp4", "title": "Never posted", "there": False}])
    _old_reels("second", [{"file": "c.mp4", "title": "Renamed", "rendered_as": "rec_00m10s.mp4"},
                          {"file": "d.mp4", "title": "Posted twice", "video_id": "v1"}], game="wardogs")
    videos = VideoList.load()
    assert sorted((s.title, s.game, s.uploaded) for s in videos.shorts) == [
        ("Posted", "gta6", True), ("Renamed", "wardogs", False), ("Waiting", "gta6", False)]
    renamed = next(s for s in videos.shorts if s.title == "Renamed")
    assert renamed.key.endswith("rec_00m10s.mp4") and videos.file(renamed).is_file()
    assert youtube.list_path().is_file()
    _old_reels("third", [{"file": "e.mp4", "title": "Too late"}])     # read once only
    assert len(VideoList.load().shorts) == 3


def test_status():
    now = datetime(2026, 6, 1, 12, 0)
    later, before = "2026-07-01T00:00:00Z", "2026-05-01T00:00:00Z"
    status = lambda **kw: Short(**kw).status(now)
    assert status(file="a.mp4") == ""
    assert status(video_id="v", published_at=later) == "Scheduled"                  # just posted
    assert status(video_id="v", published_at=later, privacy="private") == "Scheduled"
    assert status(video_id="v", published_at=before, privacy="private") == "Public"  # its time came
    assert status(video_id="v", privacy="private") == "Private"
    assert status(video_id="v", privacy="unlisted") == "Unlisted"
    assert status(video_id="v", privacy="public") == "Public"
    assert status(video_id="v", privacy="public", removed=True) == "Removed"


def _item(video_id, title, privacy="public", publish_at=None, channel="me"):
    status = {"privacyStatus": privacy, **({"publishAt": publish_at} if publish_at else {})}
    return {"id": video_id, "status": status,
            "snippet": {"title": title, "description": "d", "publishedAt": "2026-01-02T12:00:00Z",
                        "channelId": channel}}


def test_merge_channel_adds_updates_and_marks_removed():
    videos = _list(Short("a.mp4", "Typed", video_id="kept", game="gta6"),
                   Short(video_id="deleted", channel="me"),
                   Short(video_id="never_known"),
                   Short(video_id="theirs", channel="other"),
                   Short("b.mp4", "Waiting"))
    videos.merge_channel("me", [_item("kept", "As posted"),
                                _item("phone", "From the phone", "private", "2099-01-01T12:00:00Z")])
    by_id = {s.video_id: s for s in videos.shorts if s.video_id}
    assert videos.channel == "me" and len(videos.shorts) == 6
    kept = by_id["kept"]
    assert (kept.title, kept.file, kept.game, kept.channel, kept.status()) == ("As posted", "a.mp4", "gta6", "me",
                                                                                "Public")
    assert by_id["phone"].status() == "Scheduled" and by_id["phone"].publish_at.startswith("2099-01-01T")
    assert by_id["deleted"].status() == "Removed" and by_id["never_known"].status() == "Removed"
    assert not by_id["theirs"].removed
    assert by_id["theirs"] not in videos.visible() and len(videos.visible()) == 5
    videos.merge_channel("me", [_item("deleted", "Back")])          # there again: no longer removed
    assert by_id["deleted"].status() == "Public"


def test_read_channel_pages_through_every_upload(monkeypatch):
    ids = [f"v{n}" for n in range(120)]
    asked = []

    def get(url, params):
        asked.append((url.rsplit("/", 1)[1], params.get("pageToken")))
        if url.endswith("/channels"):
            return {"items": [{"id": "me", "contentDetails": {"relatedPlaylists": {"uploads": "UU"}}}]}
        if url.endswith("/playlistItems"):
            first = int(params.get("pageToken") or 0)
            answer = {"items": [{"contentDetails": {"videoId": i}} for i in ids[first:first + 50]]}
            if first + 50 < len(ids):
                answer["nextPageToken"] = str(first + 50)
            return answer
        wanted = params["id"].split(",")
        assert len(wanted) <= 50
        return {"items": [_item(i, i, channel="other" if i == "x_other" else "me")
                          for i in wanted if i != "x_deleted"]}

    monkeypatch.setattr(youtube, "api_get", lambda _creds, _cancelled: get)
    channel, items = youtube.read_channel(None, ["v1", "x_fresh", "x_deleted", "x_other"])
    # every page, then the known ids the list does not show: still there (ours), deleted, another's
    assert channel == "me" and [i["id"] for i in items] == ids + ["x_fresh"]
    assert [a for a in asked if a[0] == "playlistItems"] == [
        ("playlistItems", None), ("playlistItems", "50"), ("playlistItems", "100")]


def test_an_account_without_a_channel_reads_nothing(monkeypatch):
    monkeypatch.setattr(youtube, "api_get", lambda _c, _x: lambda _url, _params: {"items": []})
    assert youtube.read_channel(None, ["v1"]) == ("", [])


def test_save_keeps_what_create_added_and_uploads_recorded_on_disk(tmp_path):
    _list(Short("a.mp4", "A", start=1, end=2), Short("b.mp4", "B", start=3, end=4)).save()
    mine = VideoList.load()                                   # Upload holds this copy...
    youtube.record_render("gta6", [(tmp_path / "c.mp4", 9, 10, "C", "")])      # ...while Create adds c
    theirs = VideoList.load()
    theirs.shorts[0].video_id, theirs.shorts[0].end = "vidA", 2.5       # an upload lands, a cut changes
    theirs.save()
    mine.shorts[1].title = "B edited"
    added = mine.save(keep_cuts=True)
    assert [s.title for s in added] == ["C"]
    assert [(s.title, s.video_id, s.end) for s in VideoList.load().shorts] == [
        ("A", "vidA", 2.5), ("B edited", None, 4), ("C", None, 10)]


def test_save_with_drop_does_not_bring_the_dropped_back():
    _list(Short("a.mp4"), Short("b.mp4")).save()
    videos = VideoList.load()
    assert videos.save(frozenset({"a.mp4"})) == []
    assert [s.file for s in videos.shorts] == ["b.mp4"] == [s.file for s in VideoList.load().shorts]


def test_duration_seconds():
    assert youtube.duration_seconds("PT1H2M3S") == 3723 and youtube.duration_seconds("PT17S") == 17
    assert youtube.duration_seconds("P1DT1S") == 86401 and youtube.duration_seconds("") == 0

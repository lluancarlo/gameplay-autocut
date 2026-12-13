"""What the list and the report must survive: a refused query, another account, a removed recording."""

from src import channel, config, youtube
from src.youtube import Short, VideoList


def test_the_report_stands_when_youtube_refuses_the_extra_numbers(monkeypatch):
    asked = []

    def get(url, params):
        if url == channel.REPORTS_URL:
            asked.append(params)
            if "shares" in params["metrics"] or "creatorContentType==shorts" in params.get("filters", ""):
                raise youtube.UploadError("YouTube said: not supported")
            return {"columnHeaders": [{"name": "video"}, {"name": "views"}], "rows": [["a", 7]]}
        if url.endswith("/channels"):
            return {"items": [{"id": "me", "contentDetails": {"relatedPlaylists": {"uploads": "u"}}}]}
        if url.endswith("/playlistItems"):
            return {"items": [{"contentDetails": {"videoId": "a"}}]}
        return {"items": [{"id": "a", "contentDetails": {"duration": "PT20S"}}]}

    monkeypatch.setattr(youtube, "can_read_reports", lambda _creds: True)
    monkeypatch.setattr(youtube, "api_get", lambda _creds, _cancelled: get)
    report = channel.fetch(None, 28)
    assert report.basic and [(v.video_id, v.views, v.short) for v in report.videos] == [("a", 7, True)]
    assert sum("shares" in p["metrics"] for p in asked) == 1          # refused once, then not asked again


def test_another_account_does_not_mark_unknown_uploads_as_removed(tmp_path):
    videos = VideoList(tmp_path / "uploads.json", [Short(video_id="old")], channel="first")
    videos.merge_channel("second", [])
    assert not videos.shorts[0].removed
    videos.merge_channel("second", [])
    assert not videos.shorts[0].removed


def test_waiting_shorts_of_a_removed_recording_leave_the_list():
    videos = VideoList(youtube.list_path())
    kept = config.DATA_DIR / "videos" / "rec-1" / "reels"
    kept.mkdir(parents=True)
    gone = config.DATA_DIR / "videos" / "rec-2" / "reels"
    videos.shorts = [Short(file=videos.stored(kept / "a.mp4")), Short(file=videos.stored(gone / "b.mp4")),
                     Short(file=videos.stored(gone / "c.mp4"), video_id="posted")]
    videos.save()
    assert [s.file.rsplit("/", 1)[1] for s in VideoList.load().shorts] == ["a.mp4", "c.mp4"]


def test_an_upload_that_could_not_be_saved_survives_reading_the_list_again(tmp_path):
    before = VideoList(tmp_path / "uploads.json", [Short(file="a.mp4", video_id="up")])
    after = VideoList(tmp_path / "uploads.json", [Short(file="a.mp4")])
    after.keep_uploads(before)
    assert after.shorts[0].video_id == "up"

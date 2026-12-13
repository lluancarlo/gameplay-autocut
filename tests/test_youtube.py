"""src/youtube.py: the shorts manifest, the schedule, the video resource and the resumable upload.

The upload runs against a fake AuthorizedSession that plays YouTube's side of the protocol: no network.
"""

import json
from datetime import date, datetime, time, timedelta, timezone

import pytest

from src import youtube
from src.video_io import Cancelled
from src.youtube import Defaults, Manifest, Short

TAGS = ["gta6", "gtavi", "gta", "grandtheftauto", "grandtheftauto6", "ps5", "gameplay", "moments"]


# --------------------------------------------------------------------------- manifest


def test_manifest_round_trip_keeps_every_field_and_drops_empty_ones(tmp_path):
    path = tmp_path / "rec_shorts.json"
    shorts = [Short("a.mp4", "Truck flipped 😱", "Full send.", 1.5, 20.0, "2026-12-05T18:00",
                    "abc123", "2026-12-01T10:00", "2026-12-05T21:00:00Z"),
              Short("b.mp4")]
    Manifest(path, source="D:/rec.mkv", game="gta6", shorts=shorts).save()

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["shorts"][1] == {"file": "b.mp4"} and "😱" in path.read_text(encoding="utf-8")
    loaded = Manifest.load(path)
    assert (loaded.source, loaded.game, loaded.shorts) == ("D:/rec.mkv", "gta6", shorts)
    assert loaded.shorts[0].uploaded and not loaded.shorts[1].uploaded
    assert loaded.shorts[0].when() == datetime(2026, 12, 5, 18, 0) and loaded.shorts[1].when() is None
    assert not path.with_suffix(".tmp").exists()


def test_unknown_keys_and_null_texts_are_tolerated(tmp_path):
    path = tmp_path / "rec_shorts.json"
    path.write_text(json.dumps({"shorts": [{"file": "a.mp4", "title": None, "future_key": 1,
                                            "publish_at": "not a date"}]}), encoding="utf-8")
    short = Manifest.load(path).shorts[0]
    assert (short.title, short.description, short.when()) == ("", "", None)


TITLES = """rec_01.mp4
    Title: Fugi da polícia
    Description: Uma perseguição.

rec_02.mp4
    Title: Sem descrição
rec 03.mp4
"""


def test_read_titles_parses_names_and_indented_fields(tmp_path):
    path = tmp_path / "rec_titles.txt"
    path.write_text(TITLES, encoding="utf-8")
    assert youtube.read_titles(path) == [Short("rec_01.mp4", "Fugi da polícia", "Uma perseguição."),
                                         Short("rec_02.mp4", "Sem descrição"), Short("rec 03.mp4")]


def test_a_titles_file_opens_as_the_manifest_beside_it(tmp_path):
    titles = tmp_path / "rec_titles.txt"
    titles.write_text(TITLES, encoding="utf-8")
    manifest = Manifest.load(titles)
    assert manifest.path == tmp_path / "rec_shorts.json" and len(manifest.shorts) == 3
    assert not manifest.path.exists()             # written only when saved
    manifest.shorts[0].video_id = "xyz"
    manifest.save()
    # once a manifest exists, the old text file opens it instead
    assert Manifest.load(titles).shorts[0].video_id == "xyz"


def test_relink_keeps_a_name_in_the_folder_and_a_full_path_outside(tmp_path):
    manifest = Manifest(tmp_path / "rec_shorts.json", shorts=[Short("old.mp4")])
    short = manifest.shorts[0]
    manifest.relink(short, tmp_path / "renamed.mp4")
    assert short.file == "renamed.mp4" and manifest.file(short) == tmp_path / "renamed.mp4"
    elsewhere = tmp_path / "moved" / "x.mp4"
    manifest.relink(short, elsewhere)
    assert short.file == str(elsewhere) and manifest.file(short) == elsewhere


def test_record_render_merges_with_what_the_user_edited(tmp_path):
    source = tmp_path / "stream 2026.mkv"
    path = youtube.record_render(tmp_path, source, "gta6", [
        (tmp_path / "b.mp4", 300.123, 320.0, "B", "b desc"),
        (tmp_path / "a.mp4", 100.0, 130.0, "A", "a desc")])
    assert path == youtube.manifest_path(tmp_path, source) == tmp_path / "stream 2026_shorts.json"
    manifest = Manifest.load(path)
    assert [s.file for s in manifest.shorts] == ["a.mp4", "b.mp4"]            # recording order

    manifest.shorts[1].title, manifest.shorts[1].video_id = "Edited", "vid1"
    manifest.save()
    youtube.record_render(tmp_path, source, "gta6", [
        (tmp_path / "b.mp4", 299.0, 321.0, "AI again", "new desc"),
        (tmp_path / "c.mp4", 50.0, 60.0, "C", "")])
    shorts = Manifest.load(path).shorts
    assert [s.file for s in shorts] == ["c.mp4", "a.mp4", "b.mp4"]
    b = shorts[2]
    assert (b.title, b.description, b.video_id, b.start, b.end) == ("Edited", "b desc", "vid1", 299.0, 321.0)
    assert Manifest.load(path).source == str(source)


def test_record_render_starts_again_over_an_unreadable_manifest(tmp_path):
    source = tmp_path / "rec.mkv"
    youtube.manifest_path(tmp_path, source).write_text("{broken", encoding="utf-8")
    path = youtube.record_render(tmp_path, source, "gta6", [(tmp_path / "a.mp4", 1, 2, "A", "")])
    assert [s.title for s in Manifest.load(path).shorts] == ["A"]
    assert (tmp_path / (path.name + ".bad")).is_file()


# --------------------------------------------------------------------------- schedule and checks


def test_schedule_is_one_a_day_at_the_chosen_time():
    assert youtube.schedule(3, date(2026, 12, 31), time(18, 0)) == [
        datetime(2026, 12, 31, 18), datetime(2027, 1, 1, 18), datetime(2027, 1, 2, 18)]
    assert youtube.schedule(0, date(2026, 12, 1), time(18, 0)) == []


def test_utc_is_rfc3339_zulu_from_local_time():
    local = datetime(2026, 12, 5, 18, 0)
    expected = local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert youtube.utc(local) == expected
    aware = datetime(2026, 12, 5, 18, 0, tzinfo=timezone(timedelta(hours=-3)))      # Brasília
    assert youtube.utc(aware) == "2026-12-05T21:00:00Z"


def test_parse_time_split_tags_and_tags_length():
    assert youtube.parse_time(" 7:05 ") == time(7, 5) and youtube.parse_time("24:00") is None
    assert youtube.parse_time("18h") is None
    assert youtube.split_tags(" gta6, ,ps5 ,grand theft auto ") == ["gta6", "ps5", "grand theft auto"]
    assert youtube.tags_length(["ab", "c d"]) == 2 + 5 + 1 and youtube.tags_length([]) == 0
    assert youtube.tags_length(TAGS) < youtube.TAGS_MAX


NOW = datetime(2026, 12, 1, 12, 0)


def test_problems_lists_what_blocks_an_upload(tmp_path):
    video = tmp_path / "a.mp4"
    video.write_bytes(b"\0")
    good = Short("a.mp4", "Title", "Desc", publish_at="2026-12-02T18:00")
    assert youtube.problems(good, video, TAGS, now=NOW) == []

    bad = Short("x.mp4", "T" * 101, "é" * 2501 + "<b>", publish_at="2026-12-01T12:10")
    found = youtube.problems(bad, tmp_path / "x.mp4", ["x" * 300, "y" * 300], now=NOW)
    assert found == ["video file not found", "title longer than 100 characters",
                     "description longer than 5000 bytes",
                     "YouTube does not allow < or > in titles and descriptions",
                     "tags longer than 500 characters", "publish time already passed"]
    assert youtube.problems(Short("a.mp4", " "), video, TAGS, now=NOW) == ["no title", "no publish date"]


def test_body_is_a_private_scheduled_gaming_upload():
    short = Short("a.mp4", "  Title ", " Desc ", publish_at="2026-12-05T18:00")
    resource = youtube.body(short, Defaults(tags=TAGS), TAGS)
    assert resource == {
        "snippet": {"title": "Title #gta6 #gtavi #gta #grandtheftauto #grandtheftauto6 #ps5 #gameplay #moments",
                    "description": "Desc", "tags": TAGS, "categoryId": "20"},
        "status": {"privacyStatus": "private", "publishAt": youtube.utc(datetime(2026, 12, 5, 18)),
                   "selfDeclaredMadeForKids": False, "containsSyntheticMedia": False}}


def test_defaults_load_reads_the_config(monkeypatch):
    monkeypatch.setattr(youtube.config, "load", lambda name: {
        "tags": ["gta6"], "made_for_kids": False, "publish_time": "nonsense",
        "title_prefix": " [GTA<6>] "})
    defaults = Defaults.load()
    assert (defaults.tags, defaults.publish_time, defaults.title_prefix) == (["gta6"], time(18, 0), "[GTA6]")
    assert defaults.title_pattern == youtube.DEFAULT_PATTERN
    assert defaults.category_id == "20" and defaults.altered_content is False


def test_the_shipped_config_loads():
    defaults = Defaults.load()
    assert defaults.tags == ["gta6", "gameplay", "moments"] and defaults.publish_time == time(18, 0) and defaults.category_id == "20"
    assert not defaults.made_for_kids and not defaults.altered_content
    assert defaults.title_prefix == "GTA6" and defaults.title_uppercase


# --------------------------------------------------------------------------- errors


class Response:
    def __init__(self, status, payload=None, headers=None, text=""):
        self.status_code, self.headers = status, headers or {}
        self._payload, self.text = payload, text or (json.dumps(payload) if payload is not None else "")

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _error(status, reason, message="boom"):
    return Response(status, {"error": {"code": status, "message": message,
                                       "errors": [{"reason": reason, "message": message}]}})


@pytest.mark.parametrize("response, kind", [
    (_error(403, "quotaExceeded"), youtube.QuotaExceeded),
    (_error(400, "uploadLimitExceeded"), youtube.QuotaExceeded),
    (_error(401, "authError"), youtube.NotConnected),
    (_error(403, "insufficientPermissions"), youtube.NotConnected),
    (Response(400, {"error": "invalid_grant"}), youtube.NotConnected),
    (_error(401, "youtubeSignupRequired"), youtube.UploadError),
    (_error(400, "invalidTitle", "Bad <b>title</b>"), youtube.UploadError),
    (Response(502, text="<html>Bad gateway</html>"), youtube.UploadError),
])
def test_raise_maps_youtube_errors(response, kind):
    with pytest.raises(kind) as caught:
        youtube._raise(response)
    assert type(caught.value) is kind
    if response.status_code == 400 and kind is youtube.UploadError:
        assert str(caught.value) == "YouTube said: Bad title"
    if "youtubeSignupRequired" in response.text:
        assert "no YouTube channel" in str(caught.value)


# --------------------------------------------------------------------------- upload


class FakeSession:
    """YouTube's side of the resumable protocol.

    `script` maps the n-th PUT (from 1) to a forced answer or exception; `lost` lists PUTs that are
    stored but whose answer never arrives; `preload` is what the server already holds.
    """

    def __init__(self, script, lost=(), preload=b""):
        self.script, self.lost = script, set(lost)
        self.received, self.puts = bytearray(preload), []

    def post(self, url, params=None, json=None, headers=None, timeout=None):
        assert url == youtube.UPLOAD_URL and params == {"uploadType": "resumable", "part": "snippet,status"}
        assert headers["X-Upload-Content-Type"] == "video/mp4"
        self.size, self.resource = int(headers["X-Upload-Content-Length"]), json
        return Response(200, headers={"Location": "https://upload.example/session"})

    def put(self, url, data=None, headers=None, timeout=None):
        import requests

        assert url == "https://upload.example/session"
        self.puts.append(headers["Content-Range"])
        forced = self.script.get(len(self.puts))
        if isinstance(forced, Exception):
            raise forced
        if forced is not None:
            return forced
        spec = headers["Content-Range"][len("bytes "):]
        if spec.startswith("*"):
            assert data == b""
        else:
            first = int(spec.split("-")[0])
            assert first == len(self.received), "a piece must start where the server stopped"
            self.received += data
        if len(self.puts) in self.lost:
            raise requests.ConnectionError("answer lost")
        if len(self.received) == self.size:
            return Response(201, {"id": "vid42", "status": {"privacyStatus": "private"}})
        return Response(308, headers={"Range": f"bytes=0-{len(self.received) - 1}"} if self.received else {})


@pytest.fixture
def fake(monkeypatch, tmp_path):
    """Returns (video, make): make(**kw) sets up the session the next upload talks to."""
    import google.auth.transport.requests as transport

    box = {}

    def make(script=None, **kwargs):
        box["session"] = FakeSession(script or {}, **kwargs)
        return box["session"]

    make()
    monkeypatch.setattr(transport, "AuthorizedSession", lambda creds: box["session"])
    monkeypatch.setattr(youtube, "CHUNK", 4)
    monkeypatch.setattr(youtube._time, "sleep", lambda _s: None)
    video = tmp_path / "a.mp4"
    video.write_bytes(b"0123456789")                      # 10 bytes: pieces of 4, 4, 2
    return video, make


def _run(video, cancelled=lambda: False):
    seen, logs = [], []
    result = youtube.upload(object(), video, {"snippet": {"title": "T"}}, lambda d, t: seen.append((d, t)),
                            cancelled, logs.append)
    return result, seen, logs


def test_upload_sends_the_file_in_pieces(fake):
    video, make = fake
    session = make()
    result, seen, _ = _run(video)
    assert result["id"] == "vid42" and bytes(session.received) == b"0123456789"
    assert session.puts == ["bytes 0-3/10", "bytes 4-7/10", "bytes 8-9/10"]
    assert seen == [(4, 10), (8, 10), (10, 10)] and session.resource == {"snippet": {"title": "T"}}


def test_upload_resumes_from_the_range_a_308_reports(fake):
    video, make = fake
    # the server kept only 2 bytes of the first piece: the next one starts at byte 2
    session = make({1: Response(308, headers={"Range": "bytes=0-1"})}, preload=b"01")
    result, seen, _ = _run(video)
    assert result["id"] == "vid42" and bytes(session.received) == b"0123456789"
    assert session.puts == ["bytes 0-3/10", "bytes 2-5/10", "bytes 6-9/10"] and seen[0] == (2, 10)


def test_a_308_without_range_starts_again_from_zero(fake):
    video, make = fake
    session = make({1: Response(308)})
    result, _, _ = _run(video)
    assert result["id"] == "vid42" and session.puts[:2] == ["bytes 0-3/10", "bytes 0-3/10"]


def test_upload_asks_where_it_stopped_after_a_server_error(fake):
    video, make = fake
    session = make({2: Response(503, text="unavailable")})          # the second piece fails
    result, seen, logs = _run(video)
    assert result["id"] == "vid42" and bytes(session.received) == b"0123456789"
    assert session.puts == ["bytes 0-3/10", "bytes 4-7/10", "bytes */10", "bytes 4-7/10", "bytes 8-9/10"]
    assert seen == [(4, 10), (4, 10), (8, 10), (10, 10)] and any("retrying" in line for line in logs)


def test_upload_survives_a_dropped_connection_and_a_failed_status_query(fake):
    import requests

    video, make = fake
    session = make({1: requests.ConnectionError("reset"), 2: Response(502)})
    result, _, _ = _run(video)
    assert result["id"] == "vid42"
    assert session.puts[:4] == ["bytes 0-3/10", "bytes */10", "bytes */10", "bytes 0-3/10"]


def test_upload_finished_while_the_answer_was_lost(fake):
    video, make = fake
    video.write_bytes(b"012")                             # one piece, stored, but its 201 is lost
    session = make(lost={1})
    result, seen, _ = _run(video)
    assert result["id"] == "vid42" and session.puts == ["bytes 0-2/3", "bytes */3"] and seen == [(3, 3)]


def test_upload_stops_between_pieces_when_cancelled(fake):
    video, make = fake
    session = make()
    polls = []

    def cancelled():
        polls.append(1)
        return len(polls) > 2                             # after two pieces

    with pytest.raises(Cancelled):
        _run(video, cancelled)
    assert session.puts == ["bytes 0-3/10", "bytes 4-7/10"]


def test_upload_stops_while_waiting_to_retry_when_cancelled(fake):
    video, make = fake
    session = make({1: Response(500)})
    polls = []

    def cancelled():
        polls.append(1)
        return len(polls) > 3

    with pytest.raises(Cancelled):
        _run(video, cancelled)
    assert session.puts == ["bytes 0-3/10"]


def test_upload_gives_up_after_the_retries(fake):
    video, make = fake
    make({n: Response(500) for n in range(1, 30)})
    with pytest.raises(youtube.UploadError, match="stopped answering"):
        _run(video)


def test_upload_reports_a_refused_piece_and_a_refused_start(fake, monkeypatch):
    video, make = fake
    make({1: _error(404, "notFound", "Session expired")})
    with pytest.raises(youtube.UploadError, match="Session expired"):
        _run(video)

    make()
    monkeypatch.setattr(FakeSession, "post", lambda self, url, **kw: _error(403, "quotaExceeded"))
    with pytest.raises(youtube.QuotaExceeded):
        _run(video)


def test_a_sign_in_lost_mid_upload_is_not_connected(fake):
    from google.auth.exceptions import RefreshError

    video, make = fake
    make({2: RefreshError("invalid_grant")})
    with pytest.raises(youtube.NotConnected):
        _run(video)


# --------------------------------------------------------------------------- review fixes


def test_save_keeps_shorts_another_writer_added_and_uploads_recorded_on_disk(tmp_path):
    path = tmp_path / "rec_shorts.json"
    Manifest(path, shorts=[Short(file="a.mp4", title="A", start=1), Short(file="b.mp4", title="B", start=2)]).save()
    mine = Manifest.load(path)                              # Upload holds this copy...
    youtube.record_render(tmp_path, tmp_path / "rec.mkv", "gta6",
                          [(tmp_path / "c.mp4", 9, 10, "C", "")])   # ...while Create adds c
    theirs = Manifest.load(path)
    theirs.shorts[0].video_id = "vidA"                      # and an upload lands on disk
    theirs.save()
    mine.shorts[1].title = "B edited"
    added = mine.save()
    assert [s.file for s in added] == ["c.mp4"]
    on_disk = Manifest.load(path).shorts
    assert [(s.file, s.title, s.video_id) for s in on_disk] == [
        ("a.mp4", "A", "vidA"), ("b.mp4", "B edited", None), ("c.mp4", "C", None)]


def test_an_unreadable_manifest_is_kept_as_bad_not_overwritten(tmp_path):
    source = tmp_path / "rec.mkv"
    path = youtube.manifest_path(tmp_path, source)
    path.write_text('{"shorts": [{"file": "a.mp4", "video_id": "posted"}', encoding="utf-8")
    youtube.record_render(tmp_path, source, "gta6", [(tmp_path / "b.mp4", 1, 2, "B", "")])
    assert (tmp_path / (path.name + ".bad")).read_text(encoding="utf-8").startswith('{"shorts"')
    assert [s.file for s in Manifest.load(path).shorts] == ["b.mp4"]


def test_a_renamed_short_is_not_listed_again_when_its_clip_is_rendered_again(tmp_path):
    source = tmp_path / "rec.mkv"
    path = youtube.record_render(tmp_path, source, "gta6", [(tmp_path / "rec_00m10s.mp4", 10, 20, "A", "")])
    manifest = Manifest.load(path)
    manifest.relink(manifest.shorts[0], tmp_path / "Epic Escape.mp4")
    manifest.shorts[0].video_id = "vidA"
    manifest.save()
    youtube.record_render(tmp_path, source, "gta6", [(tmp_path / "rec_00m10s.mp4", 10, 21, "A", "")])
    shorts = Manifest.load(path).shorts
    assert [(s.file, s.key, s.video_id, s.end) for s in shorts] == [
        ("Epic Escape.mp4", "rec_00m10s.mp4", "vidA", 21)]


def test_a_cancel_after_the_last_byte_still_returns_the_video_youtube_made(fake):
    video, make = fake
    video.write_bytes(b"012")                             # one piece, stored, but its 201 is lost
    session = make(lost={1})
    polls = []

    def cancelled():
        polls.append(1)
        return len(polls) > 1                             # cancel pressed while waiting to retry

    result, _, _ = _run(video, cancelled)
    assert result["id"] == "vid42" and session.puts == ["bytes 0-2/3", "bytes */3"]


def test_the_session_start_is_retried_on_a_server_error(fake, monkeypatch):
    video, make = fake
    session = make()
    real_post, answers = FakeSession.post, [Response(503)]
    monkeypatch.setattr(FakeSession, "post",
                        lambda self, url, **kw: answers.pop() if answers else real_post(self, url, **kw))
    result, _, _ = _run(video)
    assert result["id"] == "vid42" and bytes(session.received) == b"0123456789"


def test_sign_in_can_be_cancelled_while_the_browser_is_open(monkeypatch, tmp_path):
    import threading

    from google_auth_oauthlib.flow import InstalledAppFlow

    release = threading.Event()

    class Flow:
        def run_local_server(self, **_kw):
            release.wait(5)

    monkeypatch.setattr(youtube, "CLIENT_FILE", tmp_path / "client_secret.json")
    youtube.CLIENT_FILE.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(InstalledAppFlow, "from_client_secrets_file", classmethod(lambda cls, *a, **k: Flow()))
    try:
        with pytest.raises(Cancelled):
            youtube.connect(lambda: True)
    finally:
        release.set()


# --------------------------------------------------------------------------- the posted title


def test_full_title_is_prefix_capitals_then_the_hashtags_that_fit():
    title = youtube.full_title("I got a surprise outside the store", "[GTAVI]", TAGS, upper=True)
    # #gameplay (10) no longer fits after #ps5; the shorter tags after it are still tried
    assert title == "[GTAVI] I GOT A SURPRISE OUTSIDE THE STORE #gta6 #gtavi #gta #grandtheftauto #grandtheftauto6 #ps5"
    assert youtube.title_length(title) <= 100
    short = youtube.full_title("Short one", "[GTAVI]", ["averyveryverylonghashtag" * 4, "gta6"], upper=True)
    assert short == "[GTAVI] SHORT ONE #gta6"


def test_full_title_keeps_emoji_counts_them_as_two_and_never_doubles():
    title = youtube.full_title("Truck flipped 😱", "[GTAVI]", TAGS, upper=True)
    assert title.startswith("[GTAVI] TRUCK FLIPPED 😱 #gta6") and youtube.title_length(title) <= 100
    assert youtube.title_length("😱") == 2
    again = youtube.full_title(title, "[GTAVI]", TAGS, upper=True)       # already formatted: unchanged
    assert again == title
    assert youtube.full_title("  ", "", [], False) == ""


def test_problems_measure_the_title_with_its_prefix(tmp_path):
    video = tmp_path / "a.mp4"
    video.write_bytes(b"\0")
    short = Short("a.mp4", "x" * 95, publish_at="2026-12-02T18:00")
    assert youtube.problems(short, video, TAGS, now=NOW) == []
    assert youtube.problems(short, video, TAGS, now=NOW, prefix="[GTAVI]", upper=True) == [
        "title longer than 100 characters with [GTAVI]"]


def test_body_posts_the_formatted_title():
    defaults = Defaults(tags=TAGS, title_prefix="[GTAVI]", title_uppercase=True)
    short = Short("a.mp4", "Red car chase 🚗", "Desc", publish_at="2026-12-05T18:00")
    assert youtube.body(short, defaults, TAGS)["snippet"]["title"].startswith("[GTAVI] RED CAR CHASE 🚗 #gta6 #gtavi")


def test_the_title_follows_the_pattern():
    title = lambda pattern, **kw: youtube.full_title("Big jump", "[GTAVI]", ["gta6", "ps5"], pattern=pattern, **kw)
    assert title("$PREFIX $TITLE $TAGS") == "[GTAVI] Big jump #gta6 #ps5"
    assert title("$TITLE | $PREFIX") == "Big jump | [GTAVI]"                  # no $TAGS: no hashtags
    assert title("$TAGS $TITLE", upper=True) == "#gta6 #ps5 BIG JUMP"
    assert title("$PREFIX $TAGS") == title(youtube.DEFAULT_PATTERN)           # no $TITLE: the default
    assert youtube.full_title("Cost $TAGS", "", ["a"]) == "Cost $TAGS #a"     # typed text is not replaced
    assert youtube.full_title("Jump", "", ["a"]) == "Jump #a"                 # empty prefix: no double space


def test_the_hashtags_only_take_the_room_the_rest_of_the_pattern_leaves():
    title = youtube.full_title("x" * 80, "", ["a" * 30, "bb"], pattern="$TAGS $TITLE by me")
    assert title == "#bb " + "x" * 80 + " by me" and youtube.title_length(title) <= youtube.TITLE_MAX


def test_pattern_problems():
    assert youtube.pattern_problem("$PREFIX $TITLE $TAGS") == ""
    assert "$TITLE" in youtube.pattern_problem("$PREFIX $TAGS")
    assert "$TITLES" in youtube.pattern_problem("$TITLE $TITLES")

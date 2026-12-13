"""The coach's advice, and the record of how each reel was made."""

from datetime import date

from src import coach, history, youtube
from src.channel import Report, Stats, Video


def _report(stayed, shorts=Stats(views=1000, engaged=150, percent=110)):
    videos = [Video(video_id=str(i), title=f"v{i}", short=True, views=100, engaged=s, percent=90)
              for i, s in enumerate(stayed)]
    return Report(date(2026, 1, 1), date(2026, 1, 28), shorts, shorts, videos)


def test_a_low_stayed_makes_the_opening_the_focus():
    advice = coach.advise(_report([5, 20, 21, 22, 23, 60]))
    assert advice.headline == "Fix the opening" and advice.metric == "stayed"
    assert [v.video_id for v in advice.best] == ["5", "4", "3"]
    assert [v.video_id for v in advice.worst] == ["0", "1", "2"]
    assert advice.notes == {"0": ["Weak opening"], "5": ["Strong opening"]}


def test_the_focus_moves_on_once_people_stay():
    advice = coach.advise(_report([60] * 5, Stats(views=500, engaged=300, percent=50)))
    assert advice.metric == "percent"


def test_too_few_shorts_gives_no_ranking():
    advice = coach.advise(_report([10, 20]))
    assert not advice.best and not advice.notes and "Not enough" in advice.headline


def test_how_a_reel_was_made_follows_it_to_the_upload(tmp_path, monkeypatch):
    monkeypatch.setattr(youtube, "FOLDER", tmp_path / "yt")
    item = {"start": 10.0, "end": 30.0, "peak": 20.0, "menus": [(12.0, 14.0)]}
    how = history.made(item, "Chase", {"score": 8}, None, "bars", 0.5)
    assert (how["length_s"], how["menus_cut_s"], how["teaser_s"], how["subtitles"]) == (18.0, 2.0, 0.0, False)

    reel = tmp_path / "a.mp4"
    path = youtube.record_render(tmp_path, tmp_path / "rec.mkv", "gta6", [(reel, 10, 30, "A", "")],
                                 how={"a.mp4": how})
    short = youtube.Manifest.load(path).shorts[0]
    short.video_id = "abc"
    history.remember(short, "gta6", "rec.mkv", "A!")
    assert history.load()["abc"]["made"]["moment"] == "Chase"
    assert history.describe(history.load()["abc"]) == "18 s · Chase"


def test_a_rerender_updates_the_record_until_it_is_uploaded(tmp_path):
    reel, source = tmp_path / "a.mp4", tmp_path / "rec.mkv"
    cut = [(reel, 1, 2, "A", "")]
    path = youtube.record_render(tmp_path, source, "gta6", cut, how={"a.mp4": {"at": "1"}})
    held = youtube.Manifest.load(path)              # Upload has it open
    youtube.record_render(tmp_path, source, "gta6", cut, how={"a.mp4": {"at": "2"}})
    held.save()
    assert youtube.Manifest.load(path).shorts[0].made == {"at": "2"}
    held.shorts[0].video_id = "abc"
    held.save()
    youtube.record_render(tmp_path, source, "gta6", cut, how={"a.mp4": {"at": "3"}})
    assert youtube.Manifest.load(path).shorts[0].made == {"at": "2"}


def test_the_empty_channels_are_told_apart():
    def headline(videos, **more):
        return coach.advise(Report(date(2026, 1, 1), date(2026, 1, 28), Stats(), Stats(), videos, **more)).headline

    assert headline([]) == "Post your first Shorts"
    assert headline([], scheduled=2) == "Nothing to measure in this period"
    assert headline([Video(video_id="a", views=500)]) == "The coach covers Shorts only"


def test_numbers_over_every_line_are_doing_well():
    good = Stats(views=1000, engaged=700, percent=95, likes=40, subscribers=3)
    assert coach.advise(_report([60] * 5, good)).headline.startswith("Doing well")


def test_the_second_line_takes_the_most_pressing_thing():
    report = _report([20] * 5)
    today = date(2026, 2, 1)
    assert coach.advise(report, today=today).also == ""
    report.previous = Stats(views=400)
    assert coach.advise(report, today=today).also.startswith("Keep what's working")
    report.videos[2].views = 900
    assert coach.advise(report, today=today).also.startswith("Make a follow-up to \u201cv2")
    report.previous = Stats(views=5000)
    assert "down 80%" in coach.advise(report, today=today).also
    report.last_upload = "2026-01-20"
    assert "12 days ago" in coach.advise(report, today=today).also
    report.scheduled = 1
    assert coach.advise(report, today=today).also.startswith("Reach is dropping")


def test_games_are_compared_apart():
    report = _report([10, 20, 30, 40, 50, 60, 70])
    for number, video in enumerate(report.videos):
        video.title = ("[ONE] " if number < 4 else "[TWO] ") + video.title
    advice = coach.advise(report)
    assert advice.game == "ONE" and {v.video_id for v in advice.pool} == {"0", "1", "2", "3"}
    assert [v.video_id for v in advice.best] == ["3", "2"]

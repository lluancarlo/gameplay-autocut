"""The coach's saved reports, with YouTube and the model faked."""

from datetime import date

import pytest

from src import ai_coach, analysis, config, video_io, youtube
from src.channel import Report, Stats, Video

TODAY = date(2026, 1, 29)


def _report(engaged=(5, 10, 20, 30, 40, 45)):
    videos = [Video(video_id=str(i), title=f"Clip {i}", short=True, privacy="public", views=100, engaged=e,
                    length=20, published=f"2026-01-0{i + 1}", published_at=f"2026-01-0{i + 1}T18:00:00Z")
              for i, e in enumerate(engaged)]
    return Report(date(2026, 1, 1), date(2026, 1, 28), Stats(), Stats(), videos)


def _get(_url, params):
    names = [params["dimensions"], "audienceWatchRatio"]
    rows = [[0.1, 1.0], [1.0, 0.5]] if params["dimensions"] == "elapsedVideoTimeRatio" else []
    return {"columnHeaders": [{"name": n} for n in names], "rows": rows}


@pytest.fixture()
def model(monkeypatch):
    """What the model was asked: (curves, previous) of each call."""
    asked = []

    def suggest(_report, _selection, curves, previous, _cancel, _log):
        asked.append((curves, previous))
        return ai_coach.Suggestion(f"seen {len(asked)}", f"try {len(asked)}")

    monkeypatch.setattr(ai_coach, "suggest", suggest)
    return asked


def _run(report=None, count=10, get=_get, today=TODAY):
    return analysis.run(report or _report(), "", count, get, video_io.Canceller(), today=today)


def test_a_report_is_saved_for_its_period_and_game(model):
    result = _run()
    assert (result.days, result.game, result.requested, result.analyzed_on) == (28, "", 10, "2026-01-29")
    assert result.videos == ["5", "4", "3", "2", "1", "0"]
    assert (result.best, result.weakest) == (["5", "4", "3"], ["0", "1", "2"])
    assert (result.published_from, result.published_to) == ("2026-01-01", "2026-01-06")
    assert (result.observation, result.experiment, result.problem) == ("seen 1", "try 1", "")
    assert (result.compared, result.curves, result.since) == (6, 6, None)
    assert result.scores[0].value == 25 and len(model[0][0]) == 6
    assert result.analyzed_at and analysis.load(28, "", 10) == result
    assert analysis.load(7, "", 10) is None and analysis.load(28, "ONE", 10) is None and analysis.load(28, "", 5) is None


def test_the_same_videos_and_scores_do_not_start_the_model_again(model):
    first = _run()
    report = _report()
    report.fetched = "2026-01-30T10:00"                          # a Refresh with the same numbers
    again = _run(report, today=date(2026, 1, 30))
    assert (again.experiment, again.fetched, len(model)) == (first.experiment, "2026-01-30T10:00", 1)
    more = _run(count=20)                                        # another count is another report
    assert more.requested == 20 and analysis.load(28, "", 20) == more and len(model) == 2
    assert analysis.load(28, "", 10) == again


def test_a_changed_score_is_compared_with_the_report_before(model):
    _run()
    result = _run(_report((15, 20, 30, 40, 50, 55)), today=date(2026, 2, 3))
    assert result.since == {"date": "2026-01-29", "metric": "stayed", "then": 25.0, "now": 35.0}
    assert model[1][1] == {"date": "2026-01-29", "metric": "stayed", "then": "25%", "now": "35%",
                           "suggested": "try 1"}


def test_without_the_ai_the_report_says_why_and_is_asked_again(model, monkeypatch):
    fake = ai_coach.suggest

    def unavailable(*_args):
        raise ai_coach.Unavailable("no model")

    monkeypatch.setattr(ai_coach, "suggest", unavailable)
    result = _run(get=None)                                                  # not signed in either
    assert (result.problem, result.experiment, result.compared, result.curves) == ("no model", "", 0, 0)
    assert analysis.load(28, "", 10) == result
    monkeypatch.setattr(ai_coach, "suggest", fake)
    again = _run()
    assert again.problem == "" and again.experiment == "try 1" and again.since is None and model[0][1] is None


def test_a_refused_retention_never_stops_it(model):
    def refuse(_url, _params):
        raise youtube.NotConnected("gone")

    result = _run(get=refuse)
    assert result.experiment == "try 1" and result.curves == 0


def test_too_few_videos_are_saved_without_the_model(model):
    result = _run(_report((5, 10)))
    assert (result.metric, result.scores, result.compared) == ("", [], 0) and result.headline and result.tip
    assert analysis.load(28, "", 10) == result and not model


def test_a_stop_is_not_swallowed(model):
    def stop(_url, _params):
        raise video_io.Cancelled("Cancelled")

    with pytest.raises(video_io.Cancelled):
        _run(get=stop)
    assert analysis.load(28, "", 10) is None


@pytest.mark.parametrize("text", ['{"last": {"key": "k", "suggestion": {}}}', "not json", "[]",
                                  '{"reports": {"28 ": {"days": 28}}}', '{"reports": []}'])
def test_an_older_or_damaged_file_is_no_report(model, text):
    path = config.DATA_DIR / "channel" / "coach.json"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    assert analysis.load(28, "", 10) is None
    assert _run() == analysis.load(28, "", 10)


def test_a_report_that_cannot_be_written_is_told(model, monkeypatch):
    def locked(_path, _text):
        raise PermissionError("held by another program")

    monkeypatch.setattr(youtube, "_write_atomic", locked)
    with pytest.raises(PermissionError):
        _run()

"""Menus cut out of the moments, the AI review and the shorts (timeline.py and everything that uses it)."""

import json
from types import SimpleNamespace

import numpy as np

from src import games, pipeline, video_io
from src.moments import engine, judge, labels, ocr, voice
from src.moments.speech import Word
from src.moments.timeline import Timeline


def mask(n, *spans):
    out = np.zeros(n, dtype=bool)
    for a, b in spans:
        out[a:b] = True
    return out


# -- the AI review -------------------------------------------------------------------------------------


def test_frames_are_shared_out_by_length():
    assert judge.allot([(0, 10), (20, 30)], 16) == [8, 8]
    assert judge.allot([(0, 30), (40, 50)], 16) == [12, 4]
    assert sum(judge.allot([(0, 1), (2, 3), (4, 5)], 16)) == 16


def test_gameplay_seconds_map_back_through_the_pieces():
    pieces = [(90.0, 100.0), (110.0, 130.0)]
    assert judge.to_real(5, pieces) == 95.0
    assert judge.to_real(12, pieces) == 112.0
    assert judge.to_real(99, pieces) == 130.0


def test_answers_about_a_clip_with_a_menu_cut_out_land_on_the_recording():
    cfg = {"weight": 0.6, "pre_roll_s": 2, "look_before_s": 10}
    moment = engine.Moment(100.0, 130.0, 120.0, 40, [])
    moment.detector_score = 40
    answer = {"score": 8, "event": "chase", "title": "t", "description": "d", "why": "w", "window_start": 90.0,
              "pieces": [[90.0, 100.0], [110.0, 130.0]], "action_starts_at": 14, "best_moment_at": 18}
    judge._apply(moment, answer, cfg)
    assert moment.start == 112.0                # gameplay 14 s = real 114 s, minus the pre-roll
    assert moment.ai["best_at"] == 118.0        # gameplay 18 s = real 118 s, after the menu


def test_a_menu_inside_the_clip_changes_its_review_key():
    moment = engine.Moment(100.0, 130.0, 120.0, 40, [])
    assert judge._key(moment) == "100.0-130.0"
    assert judge._key(moment, [(200, 210)], 10) == "100.0-130.0"
    assert judge._key(moment, [(105, 112)], 10) == "100.0-130.0|menus 105-112"
    assert judge._key(moment, [(92, 95)], 10) == "100.0-130.0|menus 92-95"   # inside the look-before


def test_dossier_leaves_out_what_was_said_during_the_menu():
    heard = voice.Voice("mixed", player_words=[Word(101, 101.5, "caraca", "pt"), Word(106, 106.4, "mapa", "pt")])
    screen = ocr.ScreenText(0.5, [{"t": 107, "text": "Configurações do jogo", "zone": "hud"}])
    text = judge.dossier(SimpleNamespace(explanation=""), 100, 130, heard, screen, "GTA 6", [(100, 105), (110, 130)])
    assert "caraca" in text and "mapa" not in text and "Configurações" not in text
    assert "(25 s)" in text and "cut out" in text


# -- the shorts ----------------------------------------------------------------------------------------


def test_menus_are_cut_from_the_short_and_the_teaser_is_never_a_menu():
    item = {"start": 100.0, "end": 130.0, "peak": 108.0, "best_at": None, "menus": [[105, 112], [400, 410]]}
    best, segments = pipeline.plan_pieces(item)
    assert segments == [(100.0, 105.0), (112.0, 130.0)]
    assert not 105 <= best < 112
    plain = {"start": 100.0, "end": 130.0, "peak": 108.0}
    assert pipeline.plan_pieces(plain)[1] == [(100.0, 130.0)]


# -- the engine ----------------------------------------------------------------------------------------


def test_moments_move_back_onto_the_recording():
    tl = Timeline.build(100, mask(100, (30, 40)), 60)
    moment = engine.Moment(20.0, 30.0, 25.0, 50, [])
    moment.evidence = [labels.Evidence("audio", "gunfire", 0.9, 28.0), labels.Evidence("audio", "crash", 0.8, 32.0)]
    engine._to_real(moment, tl)
    assert (moment.start, moment.end, moment.peak) == (20.0, 30.0, 25.0)   # ends at the menu: before it
    assert [e.at for e in moment.evidence] == [28.0, 42.0]   # after the menu: 10 s later
    across = engine.Moment(25.0, 35.0, 31.0, 50, [])
    engine._to_real(across, tl)
    assert (across.start, across.end, across.peak) == (25.0, 45.0, 41.0)   # spans the menu


def test_settle_keeps_a_moment_off_menus_and_long_menus():
    tl = Timeline.build(300, mask(300, (30, 40), (100, 200)), 60)
    m = engine.Moment(35.0, 60.0, 50.0, 50, [])
    engine._settle(m, tl)
    assert m.start == 40.0                      # never opens on a menu
    m = engine.Moment(80.0, 230.0, 210.0, 50, [])
    engine._settle(m, tl)
    assert m.start == 200.0                     # never across a long menu


def test_moments_either_side_of_a_wall_are_not_merged():
    tl = Timeline.build(300, mask(300, (100, 200)), 60)          # wall at gameplay second 100
    a = engine.Moment(80.0, 99.0, 90.0, 50, [], label="combat")
    b = engine.Moment(101.0, 115.0, 110.0, 40, [], label="combat")
    cfg = {"visual": {"merge_gap_s": 5, "dedupe_cos": 0.95}, "clip": {"max": 35}}
    per_second = np.eye(200, 4)
    assert len(engine._dedupe([a, b], per_second, cfg, tl)) == 2
    assert len(engine._dedupe([a, b], per_second, cfg, None)) == 1


# -- games and the window ------------------------------------------------------------------------------


def test_games_know_which_have_a_menu_detector():
    assert games.get(None).id == games.default_id() == "gta6"
    assert games.get("gta6").menus == "gta6" and games.get("gta6").judge_name == "GTA 6"
    assert games.get("other").menus is None
    assert games.get("some-new-game").menus is None    # never another game's detector


def test_the_second_after_a_menu_never_peaks_alone():
    curves = {"loudness": np.array([0.2, 0.3, 0.9, 0.4, 0.5]), "speech": np.array([0.0, 0.0, 0.1, 0.8, 0.0])}
    engine._bridge_joins(curves, [2])
    assert curves["loudness"].tolist() == [0.2, 0.3, 0.3, 0.4, 0.5]
    assert curves["speech"].tolist() == [0.0, 0.0, 0.0, 0.8, 0.0]
    engine._bridge_joins(curves, [0, 99])          # edges and joins past the end are fine


def test_the_title_language_is_the_one_picked_or_the_one_spoken():
    words = [Word(1, 1.2, "caraca", "pt"), Word(2, 2.2, "mano", ""), Word(3, 3.1, "wow", "en")]
    assert engine._title_language("it", words, "pt") == "it"
    assert engine._title_language("auto", words, "pt") == "pt"          # "" = the recording's main language
    assert engine._title_language("auto", [], "") == "en"


def test_the_ai_writes_in_the_chosen_language_and_reviews_every_candidate():
    assert judge.language({"language": "en"})["name"] == "English"
    assert judge.language({})["name"] == "Brazilian Portuguese"
    text = judge.PROMPT.format(dossier="d", count=1, frame_list="1: 0.0", peak="0", game="GTA 6",
                               lang_name="Italian", creator="an Italian creator", examples='"x"')
    assert "natural Italian" in text and "one sentence in Italian" in text and "Brazilian" not in text


def test_a_lead_in_that_is_all_menu_does_not_shift_the_answers():
    # The window opens 10 s early at 1272, but 1182-1282 is a map: the AI sees gameplay from 1282 only.
    pieces = [(1282.0, 1302.7)]
    answer = judge.finish({"action_starts_frame": 2, "best_moment_frame": 3}, [0.0, 4.0, 14.0], 1272.0, pieces)
    assert answer["pieces"] == [[1282.0, 1302.7]]
    moment = engine.Moment(1282.0, 1302.7, 1296.0, 50, [])
    moment.detector_score = 50
    judge._apply(moment, dict(answer, score=6, event="crash", title="t", description="d", why="w"),
                 {"weight": 0.6, "pre_roll_s": 1.5, "look_before_s": 10})
    assert moment.ai["best_at"] == 1296.0                     # 14 s into the gameplay, not 1272 + 14 = 1286
    plain = judge.finish({"best_moment_frame": 1}, [0.0], 90.0, [(90.0, 130.0)])
    assert "pieces" not in plain                              # nothing cut: nothing to remember


def test_answers_cached_before_the_fix_are_healed():
    old = {"window_start": 1272.0, "best_moment_at": 14.0}
    judge._heal(old, SimpleNamespace(end=1302.7), [(1182, 1282)])
    assert old["pieces"] == [[1282, 1302.7]]
    untouched = {"window_start": 90.0}
    judge._heal(untouched, SimpleNamespace(end=130.0), [(400, 410)])
    assert "pieces" not in untouched


def test_the_dossier_counts_from_where_the_gameplay_starts():
    heard = voice.Voice("none")
    text = judge.dossier(SimpleNamespace(explanation=""), 1272, 1302.7, heard, None, "GTA 6", [(1282.0, 1302.7)])
    assert "Second 0 below is 21:22" in text and "cut out" in text


def test_a_cached_review_ranks_like_the_first_run_without_starting_the_model(tmp_path, monkeypatch):
    def no_model(*_args, **_kwargs):
        raise AssertionError("everything is cached: the model must not start")

    monkeypatch.setattr(judge, "ensure", no_model)
    cfg = {"review_all": True, "model": "4b", "look_before_s": 10, "rerank_top": 8, "weight": 1.0,
           "pre_roll_s": 1.5, "game": "GTA 6", "language": "en"}
    a, b = engine.Moment(100.0, 130.0, 120.0, 50, []), engine.Moment(200.0, 230.0, 220.0, 50, [])
    for m in (a, b):
        m.detector_score = 50
    answer = {"score": 8, "event": "crash", "title": "t", "description": "d", "why": "w", "best_moment_at": 20.0,
              "action_starts_at": 0.0}
    store = {"100.0-130.0": dict(answer, window_start=90.0), "200.0-230.0": dict(answer, score=7, window_start=190.0),
             "pair:100.0-130.0|200.0-230.0": {"better": "B", "why": "the second is better"}}
    (tmp_path / f"judge-{judge.model_id(judge.model_for(cfg))}.json").write_text(json.dumps(store), encoding="utf-8")
    summary = judge.review(tmp_path / "v.mp4", 300, [a, b], None, None, cfg, tmp_path, log=lambda *_: None,
                           progress=lambda *_: None, cancel=video_io.Canceller())
    assert summary["reranked"] == 1 and b.score == 80 and a.score == 70    # the cached comparison applied

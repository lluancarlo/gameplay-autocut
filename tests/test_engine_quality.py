"""The engine's quality changes: fair scores, game-only signals, the mic as a bonus, edges last."""

import numpy as np
import pytest

from src import games, learning, library
from src.moments import audio, engine, signals
from src.moments.speech import Word
from src.moments.timeline import Timeline

CLIP = {"min": 10, "max": 35, "tail": 2, "onset": {"pre_roll_s": 2},
        "edges": {"tail_max": 10, "level": 0.3, "pause_s": 0.4, "reach_s": 2.5, "pad_s": 0.1}}


# -- fuse and weights ------------------------------------------------------------------------------------

def test_missing_player_signals_cost_nothing():
    """No mic: the player's curves are absent, and the score is normalised by the weights that are there."""
    cfg = {"weights": {"action": 0.2, "vision": 0.2, "speech": 0.2, "keywords": 0.2, "voice": 0.2},
           "agreement_bonus": 0.0, "smooth_sigma": 1.0}
    game = {"action": np.full(50, 0.8), "vision": np.full(50, 0.8)}
    alone, shares = engine.fuse(game, cfg)
    assert set(shares) == {"action", "vision"} and sum(shares.values()) == pytest.approx(1.0)
    assert alone[25] == pytest.approx(0.8)
    quiet_mic = dict(game, speech=np.zeros(50), keywords=np.zeros(50), voice=np.zeros(50))
    assert engine.fuse(quiet_mic, cfg)[0][25] < alone[25]          # a mic that hears nothing would cost
    loud_mic = dict(game, speech=np.ones(50), keywords=np.ones(50), voice=np.ones(50))
    assert engine.fuse(loud_mic, cfg)[0][25] > alone[25]           # one that hears a reaction adds


def test_weights_without_a_voice_and_with_learning():
    cfg = {"weights": {"reaction": 0.3, "action": 0.2}, "voice": {"no_voice_reaction": 0.5}}
    assert engine._weights(cfg, "mixed", {}) == {"reaction": 0.3, "action": 0.2}
    assert engine._weights(cfg, "none", {}) == pytest.approx({"reaction": 0.15, "action": 0.2})
    assert engine._weights(cfg, "mixed", {"action": 1.4}) == pytest.approx({"reaction": 0.3, "action": 0.28})


def test_learning_is_neutral_without_data():
    assert learning.weights("gta6").get("action", 1.0) == 1.0
    assert learning.bonus("gta6", "combat") == 0
    assert learning.note("gta6") == ""


def test_every_curve_name_is_a_weight_key():
    cfg = games.moments_config("gta6")
    for name in ("loudness", "reaction", "action", "vehicle", "siren", "crash", "vision", "novelty", "text",
                 "speech", "keywords", "voice", "dialogue", "contrast"):
        assert name in cfg["weights"], name
    assert all(cfg["weights"][k] > 0 for k in ("vehicle", "siren", "crash", "novelty"))


def test_moments_json_has_no_per_game_sections():
    from src import config

    raw = config.load("moments")
    assert "games" not in raw and "games" not in raw["ocr"]
    assert "wanted" not in raw["ocr"]["lexicon"]                     # GTA-only: in the GTA pack
    assert "wanted" in games.moments_config("gta6")["ocr"]["lexicon"]
    assert games.moments_config("wardogs")["sound_groups"]["siren"] == []


# -- fair scores -------------------------------------------------------------------------------------------

def test_scores_are_against_the_recordings_own_best():
    quiet = engine._scorer([0.1, 0.2, 0.3], {"rank_share": 0.5})
    loud = engine._scorer([0.4, 0.8, 1.2], {"rank_share": 0.5})
    assert quiet(0.3) == 100 and loud(1.2) == 100                     # a quiet recording's best is still 100
    assert quiet(0.1) == loud(0.4) < quiet(0.2) < 100                  # the others spread below
    assert engine._scorer([], {})(0.5) == 0
    assert 0 <= quiet(0.05) < quiet(0.1)                               # a marker between peaks


# -- new signals -----------------------------------------------------------------------------------------

def test_contrast_rewards_action_after_a_calm():
    calm = np.zeros(40)
    calm[20:25] = 1.0
    busy = np.full(40, 0.8)
    busy[20:25] = 1.0
    assert signals.contrast(calm, 10, 0.5)[20] == 1.0
    assert signals.contrast(busy, 10, 0.5)[20] == pytest.approx(0.4)
    assert signals.contrast(calm, 10, 0.5)[0] == 0.0
    assert len(signals.contrast(np.zeros(0), 10, 0.5)) == 0


def test_dialogue_reads_shouts_exclamations_and_bursts():
    cfg = {"baseline_s": 60, "span": 2.5, "burst_rate": 3.0, "exclaim": 0.6, "loud_floor_db": 4, "loud_span_db": 8}
    db = np.full(60, -30.0)
    db[40] = -14.0                                                     # shouted: 16 dB over the usual speech
    words = [Word(t, t + 0.3, "ok", "en") for t in (5, 10, 15, 20)]
    words += [Word(30.0, 30.3, "Freeze!", "en"), Word(40.0, 40.4, "run", "en")]
    curve = signals.dialogue(words, 60, db, cfg)
    assert curve[30] == pytest.approx(0.6) and curve[40] == 1.0 and curve[10] < 0.3
    assert curve[50] == 0.0
    assert not signals.dialogue([], 60, db, cfg).any()


# -- game pack rules ---------------------------------------------------------------------------------------

def test_relabel_rule_from_the_pack():
    rules = games.rules("gta6", "relabel_on")
    moment = engine.Moment(100.0, 120.0, 110.0, 50, [], label="vehicle")
    engine._relabel(moment, [{"t": 135.0, "kind": "escaped", "text": "fugiram"}], rules)
    assert (moment.label, moment.label2) == ("vehicle", "escape")
    late = engine.Moment(100.0, 120.0, 110.0, 50, [], label="vehicle")
    engine._relabel(late, [{"t": 145.0, "kind": "escaped", "text": "fugiram"}], rules)
    assert late.label2 == ""
    combat = engine.Moment(100.0, 120.0, 110.0, 50, [], label="combat")
    engine._relabel(combat, [{"t": 110.0, "kind": "escaped", "text": "fugiram"}], rules)
    assert combat.label2 == ""
    assert games.rules("other", "relabel_on") == [] and games.rules("other", "start_on") == []


# -- edges last ------------------------------------------------------------------------------------------

def test_utterances_split_on_pauses():
    words = [Word(1.0, 1.3, "a"), Word(1.5, 1.8, "b"), Word(2.5, 2.8, "c")]
    assert engine._utterances(words, 0.4) == [[1.0, 1.8], [2.5, 2.8]]


def test_bounds_move_to_a_pause_not_mid_sentence():
    spans = [[19.0, 21.0], [39.5, 41.0]]
    start, end = engine._snap_pauses(20.0, 40.0, spans, CLIP, [], 100.0)
    assert (start, end) == pytest.approx((18.9, 39.4))                               # the nearer side of each run of speech
    assert engine._snap_pauses(20.0, 40.0, [[38.0, 40.5]], CLIP, [], 100.0) == pytest.approx((20.0, 40.6))
    far = [[10.0, 30.0]]                                               # a 20 s speech: out of reach both ways
    assert engine._snap_pauses(20.0, 40.0, far, CLIP, [], 100.0) == (20.0, 40.0)
    assert engine._snap_pauses(20.0, 40.0, [[39.0, 40.6]], CLIP, [], 40.5) == pytest.approx((20.0, 38.9))  # never past
    assert engine._snap_pauses(20.0, 40.0, spans, CLIP, [(18, 19)], 100.0)[0] == 21.1  # not into a menu


def test_end_carries_on_while_the_action_lasts():
    activity = np.zeros(100)
    activity[30:36] = 0.8
    moment = engine.Moment(10.0, 30.0, 28.0, 50, [])
    assert engine._tail(moment, activity, [], CLIP, [], 100.0) == 36.0
    talking = engine.Moment(10.0, 30.0, 28.0, 50, [])
    assert engine._tail(talking, np.zeros(100), [[29.0, 32.5]], CLIP, [], 100.0) == 32.5  # the sentence ends
    chatter = engine.Moment(10.0, 30.0, 28.0, 50, [])                 # nonstop talk does not carry it on
    assert engine._tail(chatter, np.zeros(100), [[29.0, 60.0]], CLIP, [], 100.0) == 30.0
    capped = engine.Moment(10.0, 30.0, 25.0, 50, [])
    assert engine._tail(capped, np.ones(100), [], CLIP, [], 100.0) == 35.0  # tail_max after the peak
    walled = engine.Moment(10.0, 30.0, 28.0, 50, [])
    assert engine._tail(walled, np.ones(100), [], CLIP, [(32, 40)], 100.0) == 32.0


def test_marked_moment_keeps_its_end_before_the_phrase():
    moment = engine.Moment(10.0, 29.7, 28.0, 50, [], marked=30.0)
    engine._edges(moment, [Word(29.5, 31.0, "clipar")], np.ones(100), CLIP, [], 29.7)
    assert moment.end <= 29.7


# -- the whole engine, on a synthetic recording without a microphone ------------------------------------------

NAMES = ["Gunshot, gunfire", "Explosion", "Shout", "Car", "Siren", "Smash, crash", "Speech"]


def _fake_run(monkeypatch, tmp_path, n=300):
    rng = np.random.default_rng(0)
    samples = (rng.standard_normal(n * audio.SAMPLE_RATE) * 0.01).astype(np.float32)
    samples[100 * audio.SAMPLE_RATE:110 * audio.SAMPLE_RATE] *= 30           # a loud fight at 100-110 s
    probs = np.zeros((n, len(NAMES)), dtype=np.float32)
    probs[100:110, 0] = 0.9
    probs[200:204, 5] = 0.8                                                  # a crash at 200 s
    words = [Word(float(t), t + 0.4, "talk", "en") for t in range(20, 90, 7)] + [Word(105.0, 105.5, "Down!", "en")]
    calls = []

    monkeypatch.setattr(audio, "load", lambda *_a, **_k: samples)
    monkeypatch.setattr(audio, "track_count", lambda _p: 1)
    monkeypatch.setattr(engine, "_cache_dir", lambda *_a: tmp_path / "analysis")
    monkeypatch.setattr(library, "remember", lambda *_a: tmp_path)
    monkeypatch.setattr(engine, "_sounds", lambda *_a: calls.append("sounds") or {"probs": probs, "names": NAMES})
    monkeypatch.setattr(engine, "_speech", lambda *_a: calls.append("speech") or ("en", list(words), []))
    monkeypatch.setattr(engine, "_vision", lambda *_a: None)
    monkeypatch.setattr(engine, "_screen", lambda *_a, **_k: None)
    real = games.moments_config
    monkeypatch.setattr(games, "moments_config", lambda g: dict(real(g), judge={"enabled": False}))
    return calls


def test_find_moments_without_a_mic(monkeypatch, tmp_path):
    calls = _fake_run(monkeypatch, tmp_path)
    analysis = engine.find_moments(tmp_path / "rec.mp4", game="gta6")
    assert sorted(calls) == ["sounds", "speech"]
    assert analysis.voice["mode"] == "none"
    assert {"contrast", "dialogue", "loudness", "action"} <= set(analysis.signals)
    assert "voice" not in analysis.signals and "speech" not in analysis.signals
    best = analysis.moments[0]
    assert best.score == 100 and best.start <= 100 <= best.end
    assert all(10 <= m.length <= 35 for m in analysis.moments)
    assert all(0 <= m.score <= 100 for m in analysis.moments)


def test_find_moments_is_the_same_for_any_learning_state_with_no_data(monkeypatch, tmp_path):
    _fake_run(monkeypatch, tmp_path)
    first = engine.find_moments(tmp_path / "rec.mp4", game="other")
    monkeypatch.setattr(learning, "weights", lambda _g: {})
    monkeypatch.setattr(learning, "bonus", lambda _g, _e: 0.0)
    again = engine.find_moments(tmp_path / "rec.mp4", game="other")
    assert [(m.start, m.end, m.score) for m in first.moments] == [(m.start, m.end, m.score) for m in again.moments]


def test_listen_runs_both_and_reports_progress(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(engine, "_sounds", lambda samples, cache, *_a: {"probs": samples, "names": [cache.name]})
    monkeypatch.setattr(engine, "_speech", lambda *_a: ("pt", [], []))
    span = engine.Span(lambda done, total: seen.append(done / total))
    game, mic = np.zeros(3), np.ones(3)
    tagged, reaction, heard = engine._listen(game, mic, True, tmp_path, print, span, None)
    assert tagged["probs"] is game and reaction["probs"] is mic and reaction["names"] == ["voice"]
    assert heard == ("pt", [], []) and seen[-1] == pytest.approx(1.0)
    _t, same, _h = engine._listen(game, game, False, tmp_path, print, span, None)
    assert same is _t


def test_timeline_expand_keeps_activity_off_menus():
    tl = Timeline.build(10, np.array([0, 0, 1, 1, 0, 0, 0, 0, 0, 0], dtype=bool), 60)
    assert tl.expand(np.ones(tl.m)).tolist() == [1, 1, 0, 0, 1, 1, 1, 1, 1, 1]


def test_find_moments_with_a_mic_track_adds_the_voice(monkeypatch, tmp_path):
    calls = _fake_run(monkeypatch, tmp_path)
    monkeypatch.setattr(engine, "_game_speech", lambda *_a: [Word(150.0, 150.4, "Freeze!", "en")])
    analysis = engine.find_moments(tmp_path / "rec.mp4", game="wardogs", voice_track=1)
    assert sorted(calls) == ["sounds", "sounds", "speech"]           # the game track and the microphone
    assert analysis.voice["mode"] == "track"
    assert {"voice", "speech", "dialogue", "contrast"} <= set(analysis.signals)
    assert analysis.moments and analysis.moments[0].score == 100


def test_edges_stay_off_zero_shot_menus_for_games_without_a_detector():
    tl = Timeline.build(100, None, 60)                       # no detector: nothing cut
    runs = np.zeros(100)
    runs[40:50] = 1.0                                        # the zero-shot menu score saw a map here
    walls = engine._walls(tl, runs)
    assert walls == [(40.0, 50.0)]
    clip = {"min": 10, "max": 35, "edges": {"tail_max": 10, "level": 0.3, "pause_s": 0.4, "reach_s": 2.5,
                                            "pad_s": 0.1}}
    moment = engine.Moment(15.0, 38.0, 30.0, 50, [])
    engine._edges(moment, [Word(37.0, 41.0, "talking")], np.ones(100), clip, walls, 100.0)
    assert moment.end <= 40.0                                # neither the tail nor the pause snap reach the map


def test_a_start_snap_never_reaches_the_peak():
    spans = [[19.0, 21.0]]
    assert engine._snap_pauses(20.0, 40.0, spans, CLIP, [], 100.0, peak=25.0)[0] == pytest.approx(18.9)
    assert engine._snap_pauses(20.0, 40.0, spans, CLIP, [], 100.0, peak=21.5)[0] == pytest.approx(18.9)
    late = [[19.5, 21.5]]                                              # back is out of reach, forward hits the peak
    assert engine._snap_pauses(19.6, 40.0, [[17.0, 20.5]], CLIP, [], 100.0, peak=20.9)[0] == 19.6
    assert engine._snap_pauses(20.0, 40.0, late, CLIP, [], 100.0, peak=30.0)[0] == pytest.approx(19.4)


def test_a_failed_transcription_stops_the_tagger(monkeypatch, tmp_path):
    import threading

    started, stopped = threading.Event(), []

    def slow_tagger(_samples, _cache, _log, _span, cancel):
        started.set()
        try:
            for _ in range(500):
                cancel.check()
                threading.Event().wait(0.01)
        except engine.video_io.Cancelled:
            stopped.append(True)
            raise
        return {}

    def broken_whisper(*_a):
        started.wait(2)
        raise RuntimeError("CUDA out of memory")

    monkeypatch.setattr(engine, "_sounds", slow_tagger)
    monkeypatch.setattr(engine, "_speech", broken_whisper)
    span = engine.Span(lambda *_a: None)
    with pytest.raises(RuntimeError, match="CUDA"):
        engine._listen(np.zeros(3), np.zeros(3), False, tmp_path, print, span, engine.video_io.Canceller())
    assert stopped == [True]                                           # it stopped, not left running


def test_whisper_is_closed_when_the_analysis_fails(monkeypatch, tmp_path):
    closed = []
    monkeypatch.setattr(engine.speech.Whisper, "close", lambda self: closed.append(True))
    monkeypatch.setattr(engine, "_find_moments", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        engine.find_moments(tmp_path / "rec.mp4", game="gta6")
    assert closed == [True]


def test_a_detector_that_sees_menus_everywhere_is_not_trusted():
    lines = []
    cfg = {"menus": {"max_share": 0.6}}
    assert engine._trust_menus(None, cfg, lines.append)
    some = np.zeros(100, dtype=bool)
    some[:30] = True
    assert engine._trust_menus(some, cfg, lines.append) and not lines
    assert not engine._trust_menus(np.ones(100, dtype=bool), cfg, lines.append)
    assert lines and "100%" in lines[0] and "scored down" in lines[0]


def test_a_zero_shot_menu_score_that_sees_menus_everywhere_is_not_trusted():
    lines = []
    cfg = {"menus": {"max_share": 0.6}, "visual": {"menu_run": {"level": 0.75}}}
    some = np.zeros(100)
    some[:30] = 0.9
    assert engine._trust_zero_shot(some, cfg, lines.append) and not lines
    assert engine._trust_zero_shot(np.zeros(0), cfg, lines.append)
    assert not engine._trust_zero_shot(np.full(100, 0.99), cfg, lines.append)
    assert lines and "100%" in lines[0]


def test_a_commander_view_still_finds_moments(monkeypatch, tmp_path):
    """WarDogs' commander role: the menu detector calls every second a menu. The analysis falls back to the
    zero-shot menu score instead of finding nothing."""
    _fake_run(monkeypatch, tmp_path)
    monkeypatch.setattr(engine, "_menus", lambda _seen, n, *_a: (np.ones(n), np.ones(n, dtype=bool)))
    lines = []
    analysis = engine.find_moments(tmp_path / "rec.mp4", game="wardogs", log=lines.append)
    assert analysis.moments and analysis.menus == []
    assert any("doesn't know this view" in line for line in lines)

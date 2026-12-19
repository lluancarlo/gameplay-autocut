import numpy as np
import pytest

from src.moments import menus, vision
from src.moments.vision import Embeddings

CFG = {"enter": 0.8, "stay": 0.5, "min_s": 1, "gap_s": 2, "pad_s": 0}


def series(n: int, *runs: tuple[int, int, float], base: float = 0.0) -> np.ndarray:
    p = np.full(n, base)
    for a, b, v in runs:
        p[a:b] = v
    return p


def test_a_run_needs_a_sure_second_and_keeps_its_unsure_edges():
    p = series(30, (10, 12, 0.6), (12, 15, 0.95), (15, 17, 0.6))
    assert menus.spans(p, CFG) == [(10, 17)]
    # Never sure anywhere: nothing is cut, however long.
    assert menus.spans(series(30, (5, 25, 0.7)), CFG) == []


def test_short_gaps_are_filled_long_ones_split():
    p = series(40, (5, 10, 0.9), (12, 16, 0.9), (25, 30, 0.9))
    assert menus.spans(p, CFG) == [(5, 16), (25, 30)]


def test_min_length_and_padding():
    p = series(30, (10, 11, 0.9), (20, 24, 0.9))
    assert menus.spans(p, dict(CFG, min_s=2)) == [(20, 24)]
    assert menus.spans(p, dict(CFG, pad_s=1)) == [(9, 12), (19, 25)]
    assert menus.spans(series(10, (0, 3, 0.9), (8, 10, 0.9)), dict(CFG, pad_s=2)) == [(0, 5), (6, 10)]


def test_mask_matches_spans():
    p = series(20, (3, 6, 0.9))
    assert np.flatnonzero(menus.mask(p, CFG)).tolist() == [3, 4, 5]


def test_second_probs_takes_the_median_so_one_odd_frame_does_not_decide():
    times = np.arange(30) / 10.0                      # 3 s at 10 frames/s
    frames = np.zeros(30)
    frames[3] = 1.0                                   # one odd frame in second 0
    frames[10:20] = 1.0                               # all of second 1
    out = menus.second_probs(frames, times, 4)        # second 3 has no frame
    assert out.tolist() == [0.0, 1.0, 0.0, 0.0]


def test_detector_roundtrip_and_encoder_check(tmp_path):
    rng = np.random.default_rng(0)
    w = rng.normal(size=vision.DIM).astype(np.float32)
    det = menus.Detector("game", w, -0.5, vision.ENCODER_ID, {"recordings": ["a", "b"]})
    assert menus.save(det, tmp_path / "game") == tmp_path / "game" / "menus.npz"
    back = menus.load("game", tmp_path / "game")
    assert np.allclose(back.weights, w) and back.bias == pytest.approx(-0.5) and back.info["recordings"] == ["a", "b"]
    assert menus.load("other", tmp_path / "other") is None
    menus.save(menus.Detector("old", w, 0.0, "not-this-encoder", {}), tmp_path / "old")
    with pytest.raises(menus.DetectorMismatch):
        menus.load("old", tmp_path / "old")


def test_detect_on_embeddings():
    menu_dir = np.zeros(vision.DIM, dtype=np.float32)
    menu_dir[0] = 1.0
    game_dir = np.zeros(vision.DIM, dtype=np.float32)
    game_dir[1] = 1.0
    vectors = np.array([game_dir] * 50 + [menu_dir] * 30 + [game_dir] * 20, dtype=np.float16)
    emb = Embeddings(vectors, (np.arange(100) / 10.0).astype(np.float32), 10.0, "CPU", 0.0)
    det = menus.Detector("g", menu_dir * 20, -10.0, vision.ENCODER_ID, {})
    prob, mask = menus.detect(emb, 10, det, CFG)
    assert np.flatnonzero(mask).tolist() == [5, 6, 7]
    assert prob[6] > 0.99 and prob[2] < 0.01


def test_the_shipped_detector_loads():
    det = menus.load("gta6")
    assert det is not None and det.weights.shape == (vision.DIM,)
    assert "gta6-sample-01" not in det.info["recordings"]   # the test recording never trains it

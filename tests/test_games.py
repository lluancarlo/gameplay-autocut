import numpy as np

from src import games
from src.moments import menus, ocr


def test_known_games_and_defaults():
    ids = [g.id for g in games.all_games()]
    assert ids[0] == "gta6" and "wardogs" in ids and "other" in ids
    assert games.get(None).id == games.default_id() == "gta6"
    assert games.get("no-such-game").id == "other"          # never another game's detector
    assert games.get("gta6").webcam is None


def test_wardogs_entry():
    g = games.get("wardogs")
    assert g.name == "WarDogs" and g.menus == "wardogs"
    assert g.webcam == (0.0058, 0.0167, 0.276, 0.369)
    assert "shooter" in g.judge_name


def test_game_is_frozen():
    import dataclasses
    import pytest

    with pytest.raises(dataclasses.FrozenInstanceError):
        games.get("wardogs").menus = "x"


def test_ocr_settings_override_per_game():
    cfg = {"fps": 0.5, "lexicon": {"failure": ["wasted"]},
           "games": {"wardogs": {"lexicon": {"failure": ["defeat"]}}}}
    assert ocr.settings(cfg, "gta6")["lexicon"] == {"failure": ["wasted"]}
    assert ocr.settings(cfg, None)["lexicon"] == {"failure": ["wasted"]}
    wd = ocr.settings(cfg, "wardogs")
    assert wd["lexicon"] == {"failure": ["defeat"]} and wd["fps"] == 0.5 and "games" not in wd


def test_wardogs_lexicon_from_config():
    from src import config

    cfg = ocr.settings(config.load("moments")["ocr"], "wardogs")
    lines = [{"t": 1, "text": "DEFEAT", "zone": "big"}, {"t": 2, "text": "Zone Captured", "zone": "big"},
             {"t": 3, "text": "wasted", "zone": "big"}]
    found = [(e["t"], e["kind"]) for e in ocr.match_events(lines, cfg["lexicon"])]
    assert found == [(1, "failure"), (2, "achievement")]


def test_webcam_mask_blanks_only_the_rect():
    image = np.full((ocr.H, ocr.W, 3), 255, dtype=np.uint8)
    out = ocr.mask_rect(image.copy(), games.get("wardogs").webcam)
    assert out[50, 50].sum() == 0 and out[ocr.H - 1, ocr.W - 1].sum() > 0
    assert out[:, int(0.3 * ocr.W):].min() == 255             # right of the webcam untouched
    assert ocr.mask_rect(image.copy(), None).min() == 255


def test_wardogs_detector_loads_and_separates():
    det = menus.load("wardogs")
    assert det is not None and det.weights.shape == (768,) and det.info["sparse"]
    rng = np.random.default_rng(0)
    v = rng.normal(size=(4, 768)).astype(np.float32)
    p = det.frame_probs(v / np.linalg.norm(v, axis=1, keepdims=True))
    assert p.shape == (4,) and ((p >= 0) & (p <= 1)).all()

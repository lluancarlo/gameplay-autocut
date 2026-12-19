import json
from pathlib import Path

import numpy as np

from src import games
from src.moments import sounds

CFG = json.loads((Path(__file__).resolve().parents[1] / "config" / "moments.json").read_text(encoding="utf-8"))


def test_gta6_groups_unchanged():
    cfg = games.moments_config("gta6")
    assert sounds.groups_for(cfg, "gta6") == CFG["sound_groups"]
    assert sounds.groups_for(games.moments_config(None), None) == CFG["sound_groups"]
    assert sounds.density_settings(cfg, "gta6")["weight"] == 0


def test_groups_are_the_configs_own():
    cfg = {"sound_groups": {"a": [], "b": ["y"]}}
    assert sounds.groups_for(cfg, "g") == {"a": [], "b": ["y"]}
    assert sounds.density_settings({}, "g") == {"window_s": 5, "threshold": 0.3, "weight": 0.0}


def test_wardogs_profile():
    cfg = games.moments_config("wardogs")
    groups = sounds.groups_for(cfg, "wardogs")
    assert groups["siren"] == [] and "Helicopter" in groups["vehicle"]
    assert groups["gunfire"] == CFG["sound_groups"]["gunfire"]
    assert 0 < sounds.density_settings(cfg, "wardogs")["weight"] < 1


def test_empty_group_is_flat():
    tags = {"probs": np.ones((4, 2), dtype=np.float32), "names": ["a", "b"]}
    values, labels = sounds.group(tags, [])
    assert not values.any() and labels == [""] * 4


def test_density():
    p = np.array([0, 0, 0.9, 0, 0, 0, 0.9, 0.9, 0.9, 0.9, 0.9, 0, 0])
    d = sounds.density(p, 5, 0.3)
    assert len(d) == len(p)
    assert np.allclose([d[2], d[8], d[0], d[12], d[3]], [0.2, 1.0, 0.2, 0.2, 0.2])
    assert sounds.density(np.zeros(3)).tolist() == [0, 0, 0]
    assert sounds.density(np.array([])).size == 0

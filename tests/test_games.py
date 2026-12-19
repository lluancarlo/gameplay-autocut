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


def test_ocr_settings_come_from_the_pack():
    gta, wd = (ocr.settings(games.moments_config(g)["ocr"], g) for g in ("gta6", "wardogs"))
    assert "wanted" in gta["lexicon"] and "wanted" not in wd["lexicon"]
    assert wd["fps"] == gta["fps"] and "games" not in wd


def test_wardogs_lexicon_from_config():
    cfg = ocr.settings(games.moments_config("wardogs")["ocr"], "wardogs")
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


# -- game packs ----------------------------------------------------------------------------------------

import json  # noqa: E402

import pytest  # noqa: E402

from src import config  # noqa: E402


@pytest.fixture
def user_packs(tmp_path, monkeypatch):
    """An empty user pack folder in place of <DATA_DIR>/games; the cache is cleared before and after."""
    folder = tmp_path / "games"
    folder.mkdir()
    monkeypatch.setattr(games, "USER_DIR", folder)
    games.reload()
    yield folder
    games.reload()


def write_pack(root, game_id, data):
    (root / game_id).mkdir(parents=True, exist_ok=True)
    (root / game_id / "game.json").write_text(json.dumps(data), encoding="utf-8")
    return root / game_id


def test_builtin_packs_carry_what_games_json_had():
    gta, wd, other = games.get("gta6"), games.get("wardogs"), games.get("other")
    assert gta.pack["name"] == "GTA 6" and gta.folder == config.CONFIG_DIR / "games" / "gta6"
    assert gta.menus == "gta6" and wd.menus == "wardogs" and other.menus is None
    assert games.pack_file("gta6", "menus.npz") == config.CONFIG_DIR / "games" / "gta6" / "menus.npz"
    assert games.pack_file("other", "menus.npz") is None
    assert games.setting("gta6", "game_language") == "en"
    assert games.setting("other", "game_language") is None and games.setting("other", "x", 3) == 3


def test_merge_rules():
    base = {"weights": {"a": 1, "b": 2}, "sound_groups": {"x": ["1"], "y": ["2"]},
            "ocr": {"fps": 0.5, "lexicon": {"wanted": ["w"], "failure": ["f"]}}, "list": [1, 2]}
    over = {"weights": {"b": 5, "c": 1}, "sound_groups": {"y": []}, "ocr": {"lexicon": {"failure": ["g"]}},
            "list": [3]}
    out = games.merge(base, over)
    assert out["weights"] == {"a": 1, "b": 5, "c": 1}
    assert out["sound_groups"] == {"x": ["1"], "y": []}
    assert out["ocr"] == {"fps": 0.5, "lexicon": {"failure": ["g"]}}      # the lexicon is replaced whole
    assert out["list"] == [3]
    assert base["weights"] == {"a": 1, "b": 2}                            # the inputs are not touched


def test_moments_config_per_game():
    raw = config.load("moments")
    gta, wd, other = (games.moments_config(g) for g in ("gta6", "wardogs", "other"))
    for cfg in (gta, wd, other):
        assert "games" not in cfg and "games" not in cfg["ocr"]
        assert cfg["weights"] == raw["weights"] and cfg["clip"] == raw["clip"]
    assert "wanted" in gta["ocr"]["lexicon"] and "escaped" in gta["ocr"]["lexicon"]
    assert set(wd["ocr"]["lexicon"]) == {"achievement", "failure"} and wd["ocr"]["fps"] == raw["ocr"]["fps"]
    assert wd["sound_groups"]["siren"] == [] and wd["sound_density"]["weight"] == 0.3
    assert wd["sound_groups"]["gunfire"] == raw["sound_groups"]["gunfire"]
    assert gta["voice"]["game_language"] == "en"
    gta["weights"]["action"] = 99                                          # a copy: the next call is fresh
    assert games.moments_config("gta6")["weights"]["action"] == raw["weights"]["action"]


def test_rules_accessor():
    assert games.rules("gta6", "start_on") == [{"type": "start_on", "text": "wanted"}]
    relabel = games.rules("gta6", "relabel_on")
    assert len(relabel) == 1 and relabel[0]["text"] == "escaped" and relabel[0]["label2"] == "escape"
    assert games.rules("wardogs", "start_on") == [] and games.rules("other", "relabel_on") == []
    assert games.rules("no-such-game", "start_on") == []


def test_missing_pack_is_other(user_packs):
    game = games.get("minecraft")
    assert game.id == "other" and game.menus is None and game.judge_name == "video game"
    assert games.moments_config("minecraft")["weights"] == config.load("moments")["weights"]


def test_user_pack_overrides_builtin_by_id(user_packs):
    folder = write_pack(user_packs, "gta6", {"name": "GTA VI", "moments": {"weights": {"action": 0.5}},
                                              "rules": []})
    games.reload()
    gta = games.get("gta6")
    assert gta.name == "GTA VI" and gta.judge_name == "GTA 6"             # merged over the built-in pack
    assert gta.folder == folder and gta.menus == "gta6"                    # the built-in detector still found
    assert games.pack_file("gta6", "menus.npz") == config.CONFIG_DIR / "games" / "gta6" / "menus.npz"
    cfg = games.moments_config("gta6")
    assert cfg["weights"]["action"] == 0.5 and "wanted" in cfg["ocr"]["lexicon"]
    assert games.rules("gta6", "start_on") == []
    (folder / "menus.npz").write_bytes(b"x")
    assert games.pack_file("gta6", "menus.npz") == folder / "menus.npz"   # the user's own file first


def test_new_user_pack_is_listed_and_broken_ones_skipped(user_packs):
    write_pack(user_packs, "minecraft", {"name": "Minecraft", "game_language": "pt", "menus": False,
                                         "moments": {"ocr": {"lexicon": {"failure": ["voce morreu"]}}}})
    (user_packs / "broken").mkdir()
    (user_packs / "broken" / "game.json").write_text("{not json", encoding="utf-8")
    (user_packs / "empty").mkdir()
    games.reload()
    ids = [g.id for g in games.all_games()]
    assert ids[0] == "gta6" and ids[-1] == "other" and "minecraft" in ids
    assert "broken" not in ids and "empty" not in ids
    mc = games.get("minecraft")
    assert mc.name == mc.judge_name == "Minecraft" and mc.menus is None and mc.webcam is None
    cfg = games.moments_config("minecraft")
    assert cfg["ocr"]["lexicon"] == {"failure": ["voce morreu"]} and cfg["voice"]["game_language"] == "pt"


def test_menus_off_in_a_pack(user_packs):
    write_pack(user_packs, "wardogs", {"menus": False})
    games.reload()
    assert games.get("wardogs").menus is None and games.get("wardogs").webcam is not None


def test_prompt_bank_per_pack(user_packs):
    from src.moments import concepts

    assert concepts.folder_for("gta6") == config.CONFIG_DIR
    own = write_pack(user_packs, "gta6", {})
    (own / "events.npz").write_bytes(b"x")
    (own / "events.json").write_text("{}", encoding="utf-8")
    games.reload()
    assert concepts.folder_for("gta6") == own
    assert "combat" in concepts.describe(config.CONFIG_DIR)


def test_a_pack_with_wrong_types_does_not_break_the_app(user_packs):
    write_pack(user_packs, "typo", {"name": 5, "judge_name": ["x"], "webcam": [0.1, 0.2], "moments": [],
                                    "rules": "start_on"})
    write_pack(user_packs, "wardogs", {"webcam": "left"})
    games.reload()
    ids = [g.id for g in games.all_games()]                     # sorting by name needs a str
    assert "typo" in ids
    typo = games.get("typo")
    assert typo.name == "5" and typo.webcam is None and games.rules("typo", "start_on") == []
    assert games.moments_config("typo")["weights"] == config.load("moments")["weights"]
    assert games.get("wardogs").webcam is None


def test_a_pack_bank_without_its_events_json_falls_back(user_packs):
    from src.moments import concepts

    own = write_pack(user_packs, "gta6", {})
    (own / "events.npz").write_bytes(b"x")                       # no events.json beside it
    games.reload()
    assert concepts.folder_for("gta6") == config.CONFIG_DIR


def test_no_pack_at_all_still_gives_one_game(tmp_path, monkeypatch):
    monkeypatch.setattr(games, "BUILTIN_DIR", tmp_path / "none")
    monkeypatch.setattr(games, "USER_DIR", tmp_path / "none-either")
    games.reload()
    try:
        assert [g.id for g in games.all_games()] == ["other"]
        assert games.default_id() == "other"                     # the configured "gta6" has no pack
        assert games.get(None).id == games.get("gta6").id == "other"
        assert games.get("other").folder is None and games.get("other").menus is None
        assert games.moments_config("gta6")["weights"] == config.load("moments")["weights"]
    finally:
        games.reload()


def test_default_falls_back_when_its_pack_is_missing(tmp_path, monkeypatch):
    write_pack(tmp_path, "wardogs", {"name": "WarDogs"})
    monkeypatch.setattr(games, "BUILTIN_DIR", tmp_path)
    monkeypatch.setattr(games, "USER_DIR", tmp_path / "none")
    games.reload()
    try:
        assert games.default_id() == "wardogs" and games.get(None).id == "wardogs"
        assert games.get("no-such-game").id == "wardogs"         # no "other" pack: the default
    finally:
        games.reload()

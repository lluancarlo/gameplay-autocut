"""tools/build.py: a second output folder, without running PyInstaller."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("build", ROOT / "tools" / "build.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


def test_publish_uses_the_real_spec():
    assert build.spec_for("publish") == ROOT / "GameplayAutoCut.spec"


def test_other_folder_gets_a_renamed_copy(tmp_path, monkeypatch):
    (tmp_path / "GameplayAutoCut.spec").write_text('coll = COLLECT(exe, name="publish")\n', encoding="utf-8")
    monkeypatch.setattr(build, "ROOT", tmp_path)
    copy = build.spec_for("publish-test")
    assert copy.parent == tmp_path
    assert 'name="publish-test")' in copy.read_text(encoding="utf-8")


def test_left_over_keep_folder_blocks(tmp_path, monkeypatch):
    (tmp_path / "publish-test-keep").mkdir()
    monkeypatch.setattr(build, "ROOT", tmp_path)
    monkeypatch.setattr(build.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": ""})())
    assert build.main(["--dist", "publish-test"]) == 1


def test_dist_must_be_a_plain_folder_name():
    assert build.main(["--dist", "../elsewhere"]) == 1

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from src.reel_player import ReelPlayer  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_a_file_shown_again_keeps_its_real_length(app, tmp_path):
    """Tab 5 shows the same file again after every save; an open file sends no new durationChanged,
    and the bar used to stay a billion seconds long (broken clock, clicks seeking past the end)."""
    player = ReelPlayer()
    player.player.duration = lambda: 3000          # the file is open and its length known
    path = tmp_path / "clip.mp4"
    player.show_file(path, 30.0, play=False)
    assert player.reel.length == pytest.approx(3.0)
    assert player.time_label.text().endswith("/ 00:03.0")
    player.bar.resize(208, 26)
    assert player.bar._t(player.bar.width() / 2) == pytest.approx(1.5, abs=0.05)
    player.clear()

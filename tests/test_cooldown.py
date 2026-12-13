"""The pause after a Refresh: one countdown for both pages."""

import pytest

widgets = pytest.importorskip("PySide6.QtWidgets")


@pytest.fixture
def pages(tmp_path, monkeypatch):
    app = widgets.QApplication.instance() or widgets.QApplication([])
    from src import config, cooldown, steps, youtube
    from src.channel_tab import ChannelTab
    from src.upload_tab import UploadTab

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "cache")
    monkeypatch.setattr(steps, "settings_file", lambda: tmp_path / "t.ini")
    monkeypatch.setattr(youtube, "TOKEN_FILE", tmp_path / "no-token.json")     # nothing is read
    clock = [1000.0]
    monkeypatch.setattr(cooldown.time, "monotonic", lambda: clock[0])
    shared = cooldown.Cooldown()
    prefs = steps.Prefs()
    report, upload = ChannelTab(prefs, shared), UploadTab(prefs, shared)
    reads = []
    monkeypatch.setattr(report, "refresh", lambda: reads.append("report"))
    monkeypatch.setattr(upload, "sync", lambda: reads.append("upload"))

    def wait(seconds):
        clock[0] += seconds
        shared._tick()

    return report, upload, reads, wait


@pytest.mark.parametrize("first", (0, 1))
def test_a_click_closes_both_buttons_for_30_seconds(pages, first):
    report, upload, reads, wait = pages
    buttons = (report.refresh_button, upload.refresh_button)
    assert all(b.isEnabled() and b.text() == "Refresh" for b in buttons)
    buttons[first].click()
    assert all(not b.isEnabled() and b.text() == "Refresh (30s)" for b in buttons)
    assert report.days_combo.isEnabled()          # the period reads nothing: it stays free
    wait(1)
    assert buttons[0].text() == buttons[1].text() == "Refresh (29s)"
    buttons[0].click()
    buttons[1].click()
    assert len(reads) == 1
    wait(28.5)
    assert buttons[0].text() == "Refresh (1s)" and not buttons[0].isEnabled()
    wait(0.5)
    assert all(b.isEnabled() and b.text() == "Refresh" for b in buttons)


def test_a_read_ending_does_not_reopen_the_buttons(pages):
    report, upload, _reads, _wait = pages
    report.refresh_button.click()
    report._busy()
    upload._sync_state()
    upload._set_uploading(False)
    assert not report.refresh_button.isEnabled() and not upload.refresh_button.isEnabled()

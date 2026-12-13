"""The two sections and their pages: order, start page, locks, the unsaved-cut guard and the jump to Upload."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from test_steps_ui import _analysis  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app, monkeypatch):
    from src import gui, steps

    monkeypatch.setattr(steps.Prefs, "save", lambda self: None)
    window = gui.MainWindow()
    yield window
    for step in window.steps:
        step.stop_for_close()
    window._stop_monitoring()


def _shown(nav):
    """(the highlighted section, the highlighted page, the page on screen)."""
    return ([b.text() for b in nav.section_buttons if b.isChecked()],
            [i for i, b in nav.page_buttons.items() if b.isChecked()], nav.pages.currentIndex())


def test_sections_page_order_and_start(window):
    nav = window.tabs
    assert [b.text() for b in nav.section_buttons] == ["Channel", "Creation"]
    listed = [[b.text() for b in nav.menus.widget(n).findChildren(QtWidgets.QPushButton)] for n in range(2)]
    assert listed == [["Report", "Upload"], ["1  Analyze", "2  AI Moments", "3  Select", "4  Create"]]
    assert nav.currentIndex() == window.CHANNEL and _shown(nav) == (["Channel"], [window.CHANNEL], window.CHANNEL)
    assert not nav.isTabEnabled(window.CLIPS) and "Analyze" in nav.page_buttons[window.CLIPS].toolTip()
    assert nav.isTabEnabled(window.UPLOAD)                    # the channel's videos need no reels


def test_a_section_returns_to_its_last_page_never_a_locked_one(window, tmp_path):
    nav = window.tabs
    channel, creation = nav.section_buttons
    creation.click()
    assert nav.currentIndex() == window.ANALYZE
    window._loaded(_analysis(tmp_path))
    nav.page_buttons[window.SELECT].click()
    channel.click()
    assert nav.currentIndex() == window.CHANNEL
    creation.click()
    assert nav.currentIndex() == window.SELECT
    channel.click()
    window._analysis_running(True)                # Select is locked now
    creation.click()
    assert nav.currentIndex() == window.ANALYZE


@pytest.mark.parametrize("route", ["side bar", "top tab"])
def test_an_unsaved_cut_holds_the_page_and_the_highlight(window, tmp_path, monkeypatch, route):
    from src import steps

    nav = window.tabs
    window._loaded(_analysis(tmp_path))
    window.clips_tab.open_clip(0)
    window.clips_tab._start_edit(0)
    window.clips_tab._nudge("end", 0.5)
    seen = []

    def ask(*_args, **_kwargs):
        seen.append(_shown(nav))                  # while the question is open nothing has moved
        return answer

    monkeypatch.setattr(steps.QMessageBox, "question", ask)
    button = nav.page_buttons[window.SELECT] if route == "side bar" else nav.section_buttons[0]
    stayed = (["Creation"], [window.CLIPS], window.CLIPS)
    answer = steps.QMessageBox.StandardButton.Cancel
    button.click()
    assert seen == [stayed] and _shown(nav) == stayed and nav.currentIndex() == window.CLIPS
    answer = steps.QMessageBox.StandardButton.Save
    button.click()
    assert nav.currentIndex() == (window.SELECT if route == "side bar" else window.CHANNEL)
    assert window.clips_tab.editing is None


def _render(window, tmp_path, button, monkeypatch, outcome="done"):
    """Press `button` on Create with the encode faked."""
    from src import library, steps

    def start(_job, _cancel, done, failed, cancelled):
        window.shorts_tab.mode_changed.emit("rendering")
        if outcome == "failed":
            failed("boom")
        elif outcome == "cancelled":
            cancelled()
        else:
            rows = window.shorts_tab._rendering
            folder = library.reels_dir(window.shorts_tab.analysis.path)
            folder.mkdir(parents=True, exist_ok=True)
            files = [folder / f"reel{r}.mp4" for r in rows]
            for file in files:
                file.write_bytes(b"x")
            done(files)

    monkeypatch.setattr(window.shorts_tab.render_runner, "start", start)
    monkeypatch.setattr(window.shorts_tab, "_record_picks", lambda rows: None)
    monkeypatch.setattr(steps.QMessageBox, "critical", lambda *a, **k: None)
    getattr(window.shorts_tab, button).click()


def _on_create(window, tmp_path, picked=(0, 1)):
    window._loaded(_analysis(tmp_path))
    window.session.set_picked(list(picked), True)
    window.tabs.setCurrentIndex(window.SHORTS)


@pytest.mark.parametrize("button, outcome", [("one_button", "done"), ("go_button", "failed"),
                                             ("go_button", "cancelled")])
def test_only_a_finished_generate_leaves_create(window, tmp_path, monkeypatch, button, outcome):
    _on_create(window, tmp_path)
    _render(window, tmp_path, button, monkeypatch, outcome)
    assert window.tabs.currentIndex() == window.SHORTS


def test_generate_goes_to_upload_with_the_reels_listed_also_the_second_time(window, tmp_path, monkeypatch):
    _on_create(window, tmp_path, picked=[0])
    _render(window, tmp_path, "go_button", monkeypatch)
    assert window.tabs.currentIndex() == window.UPLOAD and window.upload_tab.table.rowCount() == 1
    window.session.set_picked([1], True)                 # the same recording, its list already open
    window.tabs.setCurrentIndex(window.SHORTS)
    _render(window, tmp_path, "go_button", monkeypatch)
    assert window.tabs.currentIndex() == window.UPLOAD and window.upload_tab.table.rowCount() == 2


def test_generate_during_an_upload_lists_the_new_reels_when_it_ends(window, tmp_path, monkeypatch):
    upload = window.upload_tab
    _on_create(window, tmp_path, picked=[0])
    _render(window, tmp_path, "go_button", monkeypatch)
    uploading = [True]
    monkeypatch.setattr(upload.runner, "busy", lambda: uploading[0])
    window.session.set_picked([1], True)
    window.tabs.setCurrentIndex(window.SHORTS)
    _render(window, tmp_path, "go_button", monkeypatch)
    assert window.tabs.currentIndex() == window.UPLOAD and not upload._released
    upload._save()                                       # as when one short finishes uploading
    assert upload.table.rowCount() == 1
    uploading[0] = False
    upload._upload_cancelled()                           # any way an upload ends
    assert upload.table.rowCount() == 2

"""Gameplay AutoCut's window: a long recording in, vertical shorts of its best moments out.

This module holds what the whole app shares -- where files go, the settings
file, the background Worker, the zoom bar -- and the main window, which walks
through the four steps in steps.py and the channel's
pages; the navigation is nav.py and the look theme.py. Work runs on a QThread; touching widgets
from it would crash Qt, so everything it has to say comes back as signals
(`message`, `progress`, `finished`) that Qt delivers on the UI thread.
"""

from __future__ import annotations

import os
import sys
import traceback
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QEvent, QObject, QProcess, QSettings, QStandardPaths, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QSlider,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from . import applog, channel, config, library, migrate, sysmon, theme, video_io
from .nav import Navigation

APP_NAME = "Gameplay AutoCut"
TAGLINE = "A totally offline solution to transform gameplay into viral clips"

# Beside the project root when running from source, and unpacked next to
# config/ in the frozen build -- config._root() already knows which is which.
# This is the *window* icon: the .exe's own icon is set in GameplayAutoCut.spec.
ICON_PATH = config.ROOT / "gameplay-autocut-logo.png"


@lru_cache(maxsize=1)
def videos_dir() -> Path:
    """The user's Videos folder.

    Not %USERPROFILE%\\Videos, which is only where it usually is: Windows keeps
    the real location in the FOLDERID_Videos known folder, and that moves when
    someone relocates it -- to a second drive, or to OneDrive, which takes it
    over on a lot of machines. Qt's MoviesLocation reads that same known folder
    (and the XDG videos dir elsewhere), so it follows. Home/Videos is only the
    fallback for when Qt has nothing to report.
    """
    location = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.MoviesLocation
    )
    return Path(location) if location else Path.home() / "Videos"


def default_source() -> Path:
    """Where the window looks for clips until told otherwise."""
    return videos_dir()


def _drop_legacy_registry_key() -> None:
    """Remove HKCU\\Software\\VVideo (the old name) once nothing is left in it.

    QSettings empties the values but leaves the keys themselves standing, and
    an empty key is still a key -- exactly the trace this build is trying not
    to leave. Deepest first: a key with subkeys under it will not delete.
    """
    if sys.platform != "win32":
        return
    import winreg

    legacy = config.LEGACY_NAME
    for path in (rf"Software\{legacy}\{legacy}", rf"Software\{legacy}"):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
        except OSError:
            pass  # already gone, or not empty -- either way, nothing to do


def adopt_legacy_settings() -> None:
    """Move an older build's settings out of the registry and delete them.

    Builds before this one used QSettings' Windows default, which is a registry
    key under HKCU\\Software. Shipping the ini alone would leave that key
    sitting on every machine that ever ran one of them, so the first launch of
    this build carries the values across and takes the key with it. On a
    machine that never ran an older build this finds nothing and does nothing.
    """
    legacy = QSettings(config.LEGACY_NAME, config.LEGACY_NAME)
    keys = legacy.allKeys()
    if keys:
        target = QSettings(str(settings_file()), QSettings.Format.IniFormat)
        # Only if the ini has nothing to say yet -- a file next to the .exe is
        # this build's own state and outranks whatever the registry remembers.
        if not target.allKeys():
            for key in keys:
                # Only groups a tab still reads. Older builds had pages this
                # one does not, and copying their leftovers across would keep
                # the ini alive forever holding values nothing ever looks at.
                if key.startswith("short/"):
                    target.setValue(key, legacy.value(key))
            target.sync()
        legacy.clear()
        legacy.sync()
    _drop_legacy_registry_key()


def same(value: object, default: object) -> bool:
    """Is this control still on its default?

    Floats go through a slider's integer steps and a spin box's decimals on the
    way out, so a value nobody touched can come back a hair off the number it
    started as. Comparing exactly would write a settings file for a difference
    of 1e-16.
    """
    if isinstance(value, float) and isinstance(default, (int, float)):
        return abs(value - float(default)) < 1e-9
    return value == default


def settings_file() -> Path:
    """Where preferences live: cache/settings.ini (not the registry, where QSettings would put them).
    Written only when a value differs from its default, and removed again when none do."""
    return config.DATA_DIR / "settings.ini"


# How often the strip along the bottom re-reads CPU, GPU and memory. Fast
# enough to show an encode starting and stopping; the reads themselves are a
# few kernel calls, so the cost of doing it twice a second is not measurable.
STATUS_INTERVAL_MS = 500

# Each gauge keeps this width whether it reads 0% or 100%, so the three of them
# stay put instead of shuffling sideways every time a digit is gained or lost.
GAUGE_WIDTH = 96
GAUGE_WARN, GAUGE_HOT = 50.0, 80.0          # percent: the gauge's text turns yellow, then red
GAUGE_WARN_COLOR, GAUGE_HOT_COLOR = "#f5c518", "#ff4d4d"


def gauge_color(value: float | None) -> str:
    """The text colour for a gauge: "" (the theme's own, white on a dark one) below 50 %, yellow from 50, red from 80."""
    if value is None or value < GAUGE_WARN:
        return ""
    return GAUGE_HOT_COLOR if value >= GAUGE_HOT else GAUGE_WARN_COLOR


@dataclass
class Outcome:
    """What a finished job hands back to the window.

    `folder` is what the "Open output folder" button opens, and `preview` --
    when the job produced a still rather than a video -- is shown right away,
    since the whole point of a preview is looking at it.
    """

    summary: str
    folder: Path | None = None
    preview: Path | None = None


class Worker(QObject):
    """Runs one job off the UI thread and reports back by signal."""

    message = Signal(str)
    progress = Signal(int, int)
    finished = Signal(bool, object)
    cancelled = Signal()

    def __init__(self, job: Callable[..., Outcome]) -> None:
        super().__init__()
        self._job = job

    def run(self) -> None:
        try:
            def report(line: str) -> None:
                applog.write(line)
                self.message.emit(line)

            outcome = self._job(report, self.progress.emit)
        except video_io.Cancelled:
            applog.write("Cancelled")
            # Asked for, so not an error: no traceback, no dialog.
            self.message.emit("")
            self.message.emit("🛑 Cancelled.")
            self.cancelled.emit()
            return
        except Exception as error:  # noqa: BLE001 -- the UI is the error handler
            # The traceback is the only diagnostic a windowed .exe can offer;
            # there is no console for it to fall out of.
            self.message.emit("")
            applog.write(traceback.format_exc())
            self.message.emit(traceback.format_exc().rstrip())
            self.finished.emit(False, str(error) or error.__class__.__name__)
            return
        self.finished.emit(True, outcome)


class ZoomBar(QWidget):
    """Zoom as a drag bar, with the factor it is sitting on beside it.

    Qt sliders are integer-only and zoom is not, so the slider counts in the
    fractions below and everything outside this class keeps talking in the
    float the pipeline actually takes. The readout is not decoration: dragging a bare bar
    tells you nothing about the number you landed on.
    """

    valueChanged = Signal(float)

    # Thousandths rather than the hundredths the spin box used to step in. It
    # is finer than anyone drags, and that is the point: the pixel boxes below
    # can only land on a size the bar can represent, and at 1/100 a typed 1920
    # snapped to 1912.
    STEPS_PER_UNIT = 1000

    def __init__(self, *, low: float, high: float, value: float, step: float) -> None:
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(self._raw(low), self._raw(high))
        self.slider.setSingleStep(self._raw(step))
        self.slider.setPageStep(self._raw(step) * 2)
        self.slider.setValue(self._raw(value))
        self.slider.setMinimumWidth(150)

        self._readout = QLabel()
        # Fixed width, so the bar does not twitch sideways as the number under
        # it goes from 0.5 to 1.25 mid-drag.
        self._readout.setFixedWidth(40)
        self._readout.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )

        row.addWidget(self.slider, stretch=1)
        row.addWidget(self._readout)

        self.slider.valueChanged.connect(self._relay)
        self._show()

    @classmethod
    def _raw(cls, zoom: float) -> int:
        return round(float(zoom) * cls.STEPS_PER_UNIT)

    def value(self) -> float:
        return self.slider.value() / self.STEPS_PER_UNIT

    def setValue(self, zoom: float) -> None:  # noqa: N802 -- matches QSpinBox
        self.slider.setValue(self._raw(zoom))

    def _relay(self, _raw: int) -> None:
        self._show()
        self.valueChanged.emit(self.value())

    def _show(self) -> None:
        # %g, not a fixed 2dp: the bar is finer than 2dp now, and a readout
        # that rounded would disagree with the pixels underneath it.
        self._readout.setText(f"{self.value():g}")



class MainWindow(QMainWindow):
    """Six pages in three sections. Channel: Report (channel_tab.py), which is always open, and Upload
    (upload_tab.py). Creation: Analyze -> Moments -> Select (see steps.py). Edit: the reels cut in
    Select, of every recording (cuts.py).

    Moments and Select unlock once a recording is analysed and share one Session; Edit once a reel
    has its cut. While an analysis runs the others are locked (their clips are about to be replaced),
    while reels render only Edit and Report stay open, and while Select makes cuts Edit waits.
    Leaving Moments with an unsaved cut asks first.
    """

    ANALYZE, CLIPS, SELECT, SHORTS, UPLOAD, CHANNEL = range(6)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self._discard = False          # set when what is open was deleted: closing must not write it back
        self._had_cache = config.DATA_DIR.is_dir()

        from .steps import AnalyzeTab, ClipsTab, Prefs, SelectTab, Session, ShortsTab

        self.prefs = Prefs()
        self.session = Session()
        self.analyze_tab = AnalyzeTab(self.prefs)
        self.clips_tab = ClipsTab(self.prefs, self.session)
        self.select_tab = SelectTab(self.prefs, self.session)
        self.shorts_tab = ShortsTab(self.prefs)
        from .channel_tab import ChannelTab
        from .cooldown import Cooldown
        from .upload_tab import UploadTab

        cooldown = Cooldown(self)             # one for both Refresh buttons: they use the same YouTube quota
        self.upload_tab = UploadTab(self.prefs, cooldown)
        self.channel_tab = ChannelTab(self.prefs, cooldown)
        self.analyze_tab.game_combo.currentIndexChanged.connect(lambda _i: self.upload_tab.apply_defaults())
        self.steps = (self.analyze_tab, self.clips_tab, self.select_tab, self.shorts_tab, self.upload_tab,
                      self.channel_tab)
        pages = [(self.analyze_tab, "1  Analyze", "fa6s.magnifying-glass", "Choose a recording and find its clips"),
                 (self.clips_tab, "2  Moments", "fa6s.wand-magic-sparkles", "Watch the clips and fix their cuts"),
                 (self.select_tab, "3  Select", "fa6s.square-check", "Cut the clips that become reels"),
                 (self.shorts_tab, "Edit", "fa6s.film", "Framing, subtitles and render of every reel cut"),
                 (self.upload_tab, "Upload", "fa6s.cloud-arrow-up", "Post the reels to YouTube, scheduled one a day"),
                 (self.channel_tab, "Report", "fa6s.chart-column", "How your videos are doing on YouTube")]
        sections = [("Channel", (self.CHANNEL, self.UPLOAD)),
                    ("Creation", (self.ANALYZE, self.CLIPS, self.SELECT)),
                    ("Edit", (self.SHORTS,))]
        self.tabs = Navigation(pages, sections, start=self.CHANNEL, logo=ICON_PATH)
        self.tabs.guard = self._may_leave
        self._current = self.CHANNEL
        self._analyzing = False
        self._edit_focus: str | None = None       # the reel Edit opens on next (Upload's "Edit")
        self.tabs.currentChanged.connect(self._tab_changed)
        self.setCentralWidget(self.tabs)

        self.analyze_tab.finished.connect(self._loaded)
        self.analyze_tab.running.connect(self._analysis_running)
        self.session.picks_changed.connect(self._update_tabs)
        self.select_tab.open_clip.connect(self._open_clip)
        self.select_tab.files_changing.connect(self.shorts_tab.release)
        self.select_tab.cuts_made.connect(self._update_tabs)
        self.select_tab.running.connect(lambda _on: self._update_tabs())
        self.upload_tab.edit_requested.connect(self._edit_reel)
        self.shorts_tab.restart.connect(self._restart)
        self.shorts_tab.generated.connect(lambda: self._go(self.UPLOAD))   # all reels made: on to posting them
        self.analyze_tab.remove_requested.connect(self.remove_recording)
        self.shorts_tab.mode_changed.connect(self._shorts_mode)

        from .settings_dialog import SettingsDialog

        self.settings_dialog = SettingsDialog(self, self.prefs, self.analyze_tab, self.shorts_tab, self.upload_tab)
        self._build_menu()
        self._build_status_bar()
        self._update_tabs()
        self.resize(1280, 820)
        self.setMinimumSize(1000, 680)

    def _build_menu(self) -> None:
        """Behind the gear at the bottom of the left bar. The actions also belong to the window, so that
        their shortcuts work with the menu closed."""
        for text, slot, keys, apart in (("&Settings…", self.open_settings, "Ctrl+,", False),
                                        ("Clear &cache…", self.clear_cache, "", True),
                                        ("&About", self.about, "", True),
                                        ("E&xit", self.close, "Ctrl+Q", False)):
            if apart:
                self.tabs.gear_menu.addSeparator()
            action = QAction(text, self)
            action.triggered.connect(lambda _on=False, run=slot: run())
            if keys:
                action.setShortcut(QKeySequence(keys))
                self.addAction(action)
            self.tabs.gear_menu.addAction(action)

    def _update_tabs(self) -> None:
        loaded = self.session.analysis is not None and not self._analyzing
        rendering = self.shorts_tab.mode == "rendering"
        cutting = self.select_tab.busy()
        busy = "Locked while the reels are rendered" if rendering else ""
        unloaded = busy or ("Locked while the analysis runs" if self._analyzing else "Analyze a recording first")
        self.tabs.setTabEnabled(self.ANALYZE, not rendering, busy)
        self.tabs.setTabEnabled(self.CLIPS, loaded and not rendering, unloaded)
        self.tabs.setTabEnabled(self.SELECT, loaded and not rendering, unloaded)
        self.tabs.setTabEnabled(self.SHORTS, rendering or (not cutting and self.shorts_tab.available()),
                                "Locked while Select makes cuts" if cutting
                                else "Generate a cut first (Creation › 3 Select)")
        # The channel's videos need no reels; only not while reels are being written.
        self.tabs.setTabEnabled(self.UPLOAD, not rendering, busy)

    def about(self) -> None:
        QMessageBox.about(self, f"About {APP_NAME}",
                          f"<b>{APP_NAME}</b><br>{TAGLINE}.<br><br>Runs on your PC. Nothing goes online "
                          "except for YouTube: when you connect, and on the Channel pages (your videos, numbers and uploads)."
                          "<br>MIT license.")

    # -- deleting what the app has made ----------------------------------

    def clear_cache(self) -> None:
        answer = QMessageBox.warning(
            self, APP_NAME,
            "Delete everything the app has made and start as new?\n\n"
            "• all analyses, cuts and settings\n• all finished reels, uploaded or not\n"
            "• the AI models (several GB download again)\n• the YouTube sign-in and client file\n"
            "• the record of what was uploaded\n\nYour recordings and your videos on YouTube are not touched.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Yes:
            self.restart_without(config.DATA_DIR)

    def remove_recording(self, folder) -> None:
        name = library.info(folder).get("name") or folder.name
        answer = QMessageBox.question(
            self, APP_NAME, f"Remove “{name}” from the app?\n\nIts analysis, cuts and finished reels are deleted. "
            "The recording itself stays. The app restarts.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Yes:
            self.restart_without(folder)

    def restart_without(self, folder=None) -> None:
        """Close and start again; `folder` is deleted before the new window opens anything in it."""
        for step in self.steps:
            step.stop_for_close()
        if folder is not None:
            if folder != config.DATA_DIR:
                self.prefs.save()
            library.remove_later(folder)
        self._discard = True
        os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"      # a new instance, not a child of this one
        arguments = sys.argv[1:] if getattr(sys, "frozen", False) else sys.argv
        QProcess.startDetached(sys.executable, arguments)
        self.close()

    def folders_in_use(self) -> list[Path] | None:
        """The recordings a clean-up must leave alone, or None while a job is running."""
        return None if any(step.busy() for step in self.steps) else self._open_folders()

    def _open_folders(self) -> list[Path]:
        analysis = self.session.analysis
        return [library.folder(analysis.path)] if analysis is not None else []

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow() and not self._discard:
            self.check_deleted()

    def check_deleted(self) -> None:
        """Folders may be deleted by hand while the app is open: forget what is gone."""
        if not hasattr(self, "analyze_tab") or any(step.busy() for step in self.steps):
            return
        if self._had_cache and not config.DATA_DIR.is_dir():
            self.restart_without(config.DATA_DIR)          # all of it deleted: start as new
            return
        self._had_cache = config.DATA_DIR.is_dir()
        gone = [f for f in self._open_folders() if not f.is_dir()]
        shown = self.channel_tab.report
        report = shown is not None and shown.fetched and not channel.report_file(shown.days).is_file()
        listed = bool(self.upload_tab.rows) and not self.upload_tab.videos.path.is_file()
        if gone or report or listed:
            self.restart_without(gone[0] if gone else None)
        else:
            self.analyze_tab.refresh_recent()
            self._update_tabs()

    def open_settings(self) -> None:
        self.settings_dialog.exec()
        self.prefs.save()
        if not any(step.busy() for step in self.steps):
            self.upload_tab.reload()          # Clean now may have removed reels

    def _go(self, index: int) -> None:
        self.tabs.setCurrentIndex(index)

    def _may_leave(self, _index: int) -> bool:
        """Another page was asked for while a cut is being edited in Moments: ask before the page changes."""
        if self._current != self.CLIPS or self.clips_tab.editing is None:
            return True
        self.clips_tab.leave()
        return self.clips_tab.finish_edit()

    def _tab_changed(self, index: int) -> None:
        previous = self._current
        if index == previous:
            return
        self.steps[previous].leave()
        self._current = index
        if index == self.SHORTS and self.shorts_tab.mode != "rendering":
            self.shorts_tab.prepare(self._edit_focus)
            self._edit_focus = None
        if index == self.UPLOAD:
            self.upload_tab.enter(self.shorts_tab.last_rendered(), self.shorts_tab.render_count)

    def _shorts_mode(self, mode: str) -> None:
        if mode == "rendering":
            self.upload_tab.release()          # Windows keeps a playing file locked: let go before it is rewritten
        self._update_tabs()

    def _analysis_running(self, on: bool) -> None:
        self._analyzing = on
        self._update_tabs()

    def _loaded(self, analysis) -> None:
        self.session.load(analysis)
        self._update_tabs()
        self._go(self.CLIPS)

    def _open_clip(self, index: int) -> None:
        self._go(self.CLIPS)
        if self._current == self.CLIPS:
            self.clips_tab.open_clip(index)

    def _edit_reel(self, reel_id: str) -> None:
        """Upload's "Edit": the reel opens in Edit, as it was left."""
        self._edit_focus = reel_id
        self._update_tabs()
        if self._current == self.SHORTS:
            self.shorts_tab.prepare(reel_id)
            self._edit_focus = None
        else:
            self._go(self.SHORTS)

    def _restart(self) -> None:
        self.analyze_tab.reset()
        self._go(self.ANALYZE)

    # -- the strip along the bottom ---------------------------------------

    def _build_status_bar(self) -> None:
        """CPU, GPU and memory, under the log.

        It belongs to the window rather than to the page: one timer and one set
        of counters for the whole app, sitting below the page -- which is below
        the log either way.
        """
        self.monitor = sysmon.Monitor()

        bar = QStatusBar()
        # No grip: the window is resizable from any edge anyway, and it would
        # sit in the corner competing with the numbers.
        bar.setSizeGripEnabled(False)
        self.setStatusBar(bar)

        self.gauges: dict[str, QLabel] = {}
        for key, caption in (("cpu", "CPU"), ("gpu", "GPU"), ("memory", "Memory")):
            label = QLabel(f"{caption} --")
            label.setMinimumWidth(GAUGE_WIDTH)
            self.gauges[key] = label
            bar.addWidget(label)

        gpu = self.monitor.gpu_name
        self.gauges["gpu"].setToolTip(gpu or "No NVIDIA GPU found")

        self._ticker = QTimer(self)
        self._ticker.setInterval(STATUS_INTERVAL_MS)
        self._ticker.timeout.connect(self._refresh_status)
        self._ticker.start()
        self._refresh_status()

    def _refresh_status(self) -> None:
        reading = self.monitor.read()
        gpu = self.monitor.gpu_name

        self._set_gauge("cpu", "CPU", reading.cpu, "")
        self._set_gauge(
            "gpu",
            "GPU",
            reading.gpu,
            # The card's name is the useful half of this: it is what says
            # whether the encode is landing on the GPU it was meant to.
            "\n".join(
                part
                for part in (gpu, sysmon.gigabytes(reading.vram_used, reading.vram_total))
                if part
            )
            or "No NVIDIA GPU found",
        )
        self._set_gauge(
            "memory",
            "Memory",
            reading.memory,
            sysmon.gigabytes(reading.memory_used, reading.memory_total),
        )

    def _set_gauge(self, key: str, caption: str, value: float | None, tip: str) -> None:
        """One gauge. A dash rather than a zero when the counter is unreadable.

        No GPU, or a platform without the Win32 counters, has to look like the
        absence of a number -- "GPU 0%" is a reading, and a wrong one.
        """
        label = self.gauges[key]
        label.setText(f"{caption} --" if value is None else f"{caption} {value:.0f}%")
        color = gauge_color(value)
        label.setStyleSheet(f"color: {color};" if color else "")
        if tip:
            label.setToolTip(tip)

    def closeEvent(self, event) -> None:
        if self._discard:
            self._stop_monitoring()
            event.accept()
            return
        busy = [step for step in self.steps if step.busy()]
        if busy:
            # Killing a running ffmpeg or a half-written mp4 on a stray click is
            # worth one confirmation.
            answer = QMessageBox.question(
                self, APP_NAME, f"{APP_NAME} is still working. Stop it and quit?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        # Quitting has to take the work with it: ffmpeg is a separate process
        # and would otherwise run its encode to the end with no window to show.
        for step in self.steps:
            step.stop_for_close()
        self.prefs.save()
        self._stop_monitoring()
        event.accept()

    def _stop_monitoring(self) -> None:
        """Let go of NVML before the window does, on the way out.

        Stopping the timer first matters: a tick that lands between the
        shutdown and the process actually ending would be reading through a
        handle that is no longer good for anything.
        """
        self._ticker.stop()
        self.monitor.close()


def _migrate() -> bool:
    """Ask, then move an older build's data into cache/. False: the user said not now."""
    output = migrate.output_folder(videos_dir() / APP_NAME)
    lists = migrate.reel_lists(output)
    answer = QMessageBox.question(
        None, APP_NAME,
        f"This version keeps everything it makes in one folder:\n{config.DATA_DIR}\n\nIt will move there:\n"
        f"• models, sign-in and analyses from {migrate.old_data().name}\n"
        f"• the reels of {len(lists)} recording(s) from {output}\n"
        "• the reel settings (_reels.json) beside your recordings\n\n"
        "Your recordings stay where they are. Move now?",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes)
    if answer != QMessageBox.StandardButton.Yes:
        return False
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        problems = migrate.run(output, applog.write)
    finally:
        QApplication.restoreOverrideCursor()
    if problems:
        for line in problems:
            applog.write(line)
        QMessageBox.warning(None, APP_NAME, "These could not be moved and stay where they were; "
                            "they are tried again next time:\n\n" + "\n".join(problems[:10]))
    return True


def run() -> int:
    QApplication.setApplicationName(APP_NAME)
    QApplication.setOrganizationName(APP_NAME)
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    # Before the window opens anything: what was asked to be deleted, then an older build's data.
    left = library.apply_removals()
    if left:
        QMessageBox.warning(None, APP_NAME, "Some files were in use and could not be deleted. Delete these "
                            "folders by hand:\n\n" + "\n".join(str(f) for f in left))
    if migrate.needed() and not _migrate():
        return 0
    # Before the window, which reads its settings while it is being built.
    adopt_legacy_settings()
    from . import storage_panel
    from .steps import Prefs

    storage_panel.at_start(Prefs())
    if ICON_PATH.exists():
        app.setWindowIcon(QIcon(str(ICON_PATH)))
    window = MainWindow()
    window.show()
    return app.exec()

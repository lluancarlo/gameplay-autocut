"""The four Creation pages of the window: Analyze -> AI Moments -> Select -> Create.

Analyze finds the clips; the other three share one Session (the clips, their cuts, which
ones become reels) and unlock once a recording is analysed (see gui.MainWindow). Long work -- the analysis, the renders, the preview frame --
runs on a Worker thread through JobRunner, so the window never freezes.
"""

from __future__ import annotations

import dataclasses
import threading
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QSettings, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QCursor, QDesktopServices, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QScrollArea, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QHeaderView, QSizePolicy, QSlider, QSplitter, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import games, library, pipeline, reel_elements, shorts, theme, video_io, youtube
from .audio_output import default_audio_output
from .gui import APP_NAME, Worker, default_source, same, settings_file
from .moments import Analysis, clock, find_moments
from .moments.audio import track_count
from .moments.labels import ICONS, UNLABELLED
from .moments.timeline import subtract
from .reel_player import Reel, ReelPlayer
from .reels_panel import ReelsPanel, dragged_span, game_webcam, parse_rect
from .timeline_view import TimelineView
from .timeline_view import clock as _clock

THUMB = QSize(240, 135)


def precise(seconds: float) -> str:
    return _clock(seconds, tenths=True)


def _title(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("pageTitle")
    return label


def _primary(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setMinimumHeight(38)
    button.setMinimumWidth(180)
    theme.set_role(button, "primary")
    return button


def _flag(value) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes")


def _plain(text: str) -> str:
    """Without emoji: on a card, Qt measures the line without the emoji font and elides what follows."""
    return " ".join("".join(c for c in text if ord(c) < 0x2600 and c not in "️‍").split())


def _typed_title(clip, edits: dict) -> str:
    """The Title text the user typed for this cut in Create, or ""."""
    typed = edits.get(reel_elements.key(clip[0], clip[1]))
    return (typed.title or "") if typed else ""


def start_description(prefs, game: str) -> str:
    """A reel's starting description: the game's (Settings > Youtube posts), empty when it has none."""
    return prefs.post_settings(game)["description"].strip() if prefs is not None else ""


def upload_title(clip, edits: dict) -> str:
    """The title a reel is uploaded with: what was typed in Create, else the AI's, else its label."""
    return _typed_title(clip, edits) or (clip[4] or {}).get("title") or clip[3]


def _elastic(label: QLabel) -> QLabel:
    """Long paths in a label must not set the window's minimum width."""
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    label.setMinimumWidth(0)
    return label


# --------------------------------------------------------------------------- shared


class Prefs:
    """What the window remembers, in Gameplay AutoCut.ini -- only values that differ from their default.

    Leave everything at its default and there is no file at all; delete the file
    and the app is back to new.
    """

    GROUPS = ("app", "framing", "youtube", "shorts", "short", "moments", "reels")  # save() drops what older builds left in them

    def __init__(self) -> None:
        self.settings = QSettings(str(settings_file()), QSettings.Format.IniFormat)
        self.values: dict[str, object] = {}
        self.defaults: dict[str, object] = {}
        framing = Framing.defaults()
        self.register("app/source_dir", str(default_source()), legacy="moments/source_dir")
        self.register("app/min_score", 30, int)
        self.register("app/game", games.default_id())
        self.register("app/language", "auto")
        self.register("app/min_ai", 6.0, float)
        for key, legacy, value, cast in (
            ("zoom", "short/zoom", framing.zoom, float), ("offset_y", "short/offset_y", framing.offset_y, int),
            ("opacity", "short/opacity", framing.opacity, float), ("blur", "short/blur", framing.blur_sigma, float),
        ):
            self.register(f"framing/{key}", value, cast, legacy)
        self.register("framing/mode", "bars", lambda v: v if v in ("bars", "webcam") else "bars")   # an old "follow" -> bars
        self.register("framing/cam_rect", "")    # "x,y,w,h" normalized; "" = the game's default
        self.register("framing/game_rect", "")
        self.register("reels/templates", "")     # an older build's per-game styles (reel_elements.game_styles)
        # How each game's reels are posted. All registered here: save() keeps only registered keys.
        for game in games.all_games():
            for field, value in youtube.template_defaults(game.id).items():
                # An older build had one set for every game (it became gta6's) and one capitals switch.
                legacy = ("youtube/upper" if field == "upper" else
                          f"youtube/{field}" if game.id == "gta6" and field in ("tags", "prefix") else None)
                self.register(f"youtube/{game.id}/{field}", value, _flag if field == "upper" else str, legacy)

    def register(self, key: str, default, cast=str, legacy: str | None = None) -> None:
        self.defaults[key] = default
        raw = self.settings.value(key)
        if raw is None and legacy:
            raw = self.settings.value(legacy)
        try:
            self.values[key] = default if raw is None else cast(raw)
        except (TypeError, ValueError):
            self.values[key] = default

    def get(self, key: str):
        return self.values[key]

    def post_settings(self, game: str) -> dict:
        """A game's "Youtube posts" settings: "pattern", "prefix", "tags", "description" and "upper".
        No game means the default one, and an unknown id "other" (games.get)."""
        game = games.get(game).id
        return {field: self.get(f"youtube/{game}/{field}") for field in youtube.template_defaults(game)}

    def set(self, key: str, value) -> None:
        self.values[key] = value

    def save(self) -> None:
        for group in self.GROUPS:
            self.settings.remove(group)
        for key, value in self.values.items():
            if not same(value, self.defaults[key]):
                self.settings.setValue(key, value)
        self.settings.sync()
        if not self.settings.allKeys():
            settings_file().unlink(missing_ok=True)


class Framing:
    @staticmethod
    def defaults() -> shorts.Settings:
        try:
            return shorts.Settings.load()
        except Exception:  # noqa: BLE001 -- a missing config must not stop the window
            return shorts.Settings(canvas_w=1080, canvas_h=1920, zoom=0.5, offset_y=0,
                                   opacity=0.75, blur_sigma=8.0, blur_downscale=8, crop=(0, 0, 0, 0))

    @staticmethod
    def from_prefs(prefs: Prefs) -> shorts.Settings:
        settings = shorts.Settings.load(zoom=prefs.get("framing/zoom"), offset_y=prefs.get("framing/offset_y"),
                                        opacity=prefs.get("framing/opacity"), blur_sigma=prefs.get("framing/blur"))
        cam = parse_rect(prefs.get("framing/cam_rect")) or game_webcam(prefs.get("app/game"))
        try:
            return dataclasses.replace(settings, cam_rect=cam, game_rect=parse_rect(prefs.get("framing/game_rect")))
        except TypeError:        # Settings without the webcam fields yet
            return settings


class JobRunner(QObject):
    """One background job at a time, reported back on the UI thread."""

    message = Signal(str)
    progress = Signal(int, int)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._thread: QThread | None = None
        self._worker: Worker | None = None
        self.cancel: video_io.Canceller | None = None
        self._done = self._failed = self._cancelled = None

    def busy(self) -> bool:
        return self._thread is not None

    def start(self, job, cancel: video_io.Canceller, on_done, on_failed=None, on_cancelled=None) -> bool:
        if self._thread is not None:
            return False
        self.cancel = cancel
        self._done, self._failed, self._cancelled = on_done, on_failed, on_cancelled
        self._thread = QThread(self)
        self._worker = Worker(job)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.message.connect(self.message)
        self._worker.progress.connect(self.progress)
        self._worker.finished.connect(self._finished)
        self._worker.cancelled.connect(self._was_cancelled)
        self._thread.start()
        return True

    def stop(self) -> None:
        if self.cancel is not None:
            self.cancel.cancel()

    def wait(self, ms: int) -> bool:
        """Block until the job has ended, at most `ms`; True when it has (or none was running).

        For closing only: the thread's event loop is told to end once the job returns, so its
        finished signal is never delivered here.
        """
        if self._thread is None:
            return True
        self._thread.quit()
        return self._thread.wait(ms)

    def stop_for_close(self) -> None:
        self.stop()
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait(5000)

    def _retire(self) -> None:
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait()
            self._thread.deleteLater()
        self._thread = self._worker = self.cancel = None

    def _finished(self, ok: bool, payload: object) -> None:
        done, failed = self._done, self._failed
        self._retire()
        if ok:
            done(payload)
        elif failed is not None:
            failed(str(payload))

    def _was_cancelled(self) -> None:
        cancelled = self._cancelled
        self._retire()
        if cancelled is not None:
            cancelled()


class Step(QWidget):
    """A page of the window. Subclasses override what applies to them."""

    def leave(self) -> None:
        """The window moved to another step."""

    def busy(self) -> bool:
        return False

    def stop_for_close(self) -> None:
        pass


# --------------------------------------------------------------------------- the clips, shared by AI Moments, Select and Create


class Session(QObject):
    """One analysed recording: its moments, their cuts (edited in AI Moments) and which ones become reels
    (checked in Select). AI Moments, Select and Create all read and change this one object."""

    loaded = Signal()           # a new analysis
    cut_changed = Signal(int)   # a moment's [start, end) changed
    picks_changed = Signal()    # the set of moments selected for reels changed

    def __init__(self) -> None:
        super().__init__()
        self.analysis: Analysis | None = None
        self.ranges: list[tuple[float, float]] = []
        self.picked: set[int] = set()

    def load(self, analysis: Analysis) -> None:
        self.analysis = analysis
        self.ranges = [(m.start, m.end) for m in analysis.moments]
        self.picked = set()
        saved = library.load_clips(analysis.path)
        for index, moment in enumerate(analysis.moments):
            kept = saved.get(f"{moment.peak:.1f}")
            if kept:
                try:
                    self.ranges[index] = (float(kept["start"]), float(kept["end"]))
                    if kept.get("picked"):
                        self.picked.add(index)
                except (KeyError, TypeError, ValueError):
                    pass
        self.loaded.emit()
        if self.picked:
            self.picks_changed.emit()

    def _keep(self) -> None:
        """Write the changed cuts and the selection; moments not in this analysis keep theirs."""
        if self.analysis is None:
            return
        saved = library.load_clips(self.analysis.path)
        for index, moment in enumerate(self.analysis.moments):
            key = f"{moment.peak:.1f}"
            start, end = self.ranges[index]
            if index in self.picked or (start, end) != (moment.start, moment.end):
                saved[key] = {"start": start, "end": end, "picked": index in self.picked}
            else:
                saved.pop(key, None)
        library.save_clips(self.analysis.path, saved)

    def set_range(self, index: int, start: float, end: float) -> None:
        if self.ranges[index] != (start, end):
            self.ranges[index] = (start, end)
            self._keep()
            self.cut_changed.emit(index)

    def set_picked(self, indices, on: bool) -> None:
        before = set(self.picked)
        self.picked = (self.picked | set(indices)) if on else (self.picked - set(indices))
        if self.picked != before:
            self._keep()
            self.picks_changed.emit()

    def kept(self, start: float, end: float) -> float:
        """Seconds of the short: the cut minus the menus inside it."""
        menus = self.analysis.menus if self.analysis is not None else []
        return sum(b - a for a, b in subtract(start, end, menus)) if menus else end - start

    def clips(self) -> list[tuple[float, float, float, str, dict]]:
        """The selected moments in recording order, as Create renders them."""
        moments = self.analysis.moments if self.analysis is not None else []
        return [(*self.ranges[i], moments[i].peak, moments[i].label, moments[i].ai or {})
                for i in sorted(self.picked, key=lambda i: self.ranges[i][0])]

    def title(self, index: int) -> str:
        moment = self.analysis.moments[index]
        return (moment.ai or {}).get("title") or moment.label

    def summary(self) -> tuple[str, str]:
        """(one short line, the details for its tooltip)."""
        a = self.analysis
        if a is None:
            return "", ""
        seen = a.vision or {}
        short = [a.path.name, clock(a.duration), f"{len(a.moments)} clips"]
        if seen.get("menus_cut"):
            short.append(f"{clock(seen['menu_seconds'])} menus cut")
        details = [f"{seen['frames']:,} frames seen ({seen['fps']:g}/s, {seen['provider']})" if seen else "sound only"]
        if seen.get("menu_seconds"):
            details.append(f"{clock(seen['menu_seconds'])} of menus and maps " +
                           ("cut out (dark grey)" if seen.get("menus_cut") else "left out of the score"))
        if a.voice:
            details.append(f"voice: {a.voice['detail']}")
        if a.review:
            r = a.review
            details.append(f"AI reviewed {r['reviewed']} of {r['planned']}" + (" (stopped early)" if r["skipped"] else ""))
        return " · ".join(short), "\n".join(details)


def _loop_position(position: float, start: float, end: float, menus) -> float | None:
    """Where a looping clip preview should jump from `position`, or None to keep playing:
    back to the start at the end, over the menus cut from the clip."""
    if position >= end or position < start - LOOP_SLACK_S:
        return start
    for a, b in menus:
        if a <= position < b:
            return start if b >= end else b
    return None


# --------------------------------------------------------------------------- 1. analyze


class AnalyzeTab(Step):
    """Analyze: choose the recording and the game, find the clips. Ends by handing over the Analysis."""

    finished = Signal(object)  # Analysis
    running = Signal(bool)     # an analysis started / ended
    remove_requested = Signal(object)   # a recording's folder in cache/videos

    def __init__(self, prefs: Prefs) -> None:
        super().__init__()
        self.prefs = prefs
        self.source: Path | None = None
        self.setAcceptDrops(True)
        self.runner = JobRunner(self)
        self.runner.message.connect(self._message)
        self.runner.progress.connect(self._progress)

        outer = QVBoxLayout(self)
        outer.addStretch(1)
        box = theme.Card()
        box.setMaximumWidth(960)
        inner = box.body
        inner.setContentsMargins(24, 12, 24, 12)       # tight: preview, progress and log must fit the smallest window
        inner.setSpacing(6)
        inner.addWidget(theme.page_header("Analyze a recording"))

        self.drop = QPushButton("Drop a video here, or click to choose")
        self.drop.setMinimumHeight(80)
        self.drop.setIcon(theme.icon("fa6s.file-video", theme.MUTED))
        self.drop.setStyleSheet("QPushButton { background: transparent; border: 2px dashed palette(mid);"
                                " border-radius: 8px; }"
                                f"QPushButton:hover, QPushButton:focus {{ border-color: {theme.ACCENT}; }}")
        self.drop.setToolTip("Any recording: MP4, MKV, MOV… Your voice is found by itself, on its own audio track "
                             "or mixed with the game.")
        self.drop.clicked.connect(self._browse)
        inner.addWidget(self.drop)
        self.recent_box = QWidget()
        recent_row = QHBoxLayout(self.recent_box)
        recent_row.setContentsMargins(0, 0, 0, 0)
        recent_row.addWidget(QLabel("Recent"))
        self.recent_combo = QComboBox()
        self.recent_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.recent_combo.setPlaceholderText("Open a recording used before…")
        self.recent_combo.activated.connect(self._open_recent)
        recent_row.addWidget(self.recent_combo, 1)
        self.remove_button = QPushButton("Remove…")
        self.remove_button.setToolTip("Delete this recording's analysis, cuts and reels (the recording stays)")
        self.remove_button.clicked.connect(self._remove_recent)
        recent_row.addWidget(self.remove_button)
        inner.addWidget(self.recent_box)
        self.file_label = _elastic(QLabel())
        font = self.file_label.font()
        font.setBold(True)
        self.file_label.setFont(font)
        inner.addWidget(self.file_label)

        # The chosen recording, to watch before analysing it.
        self.preview = QVideoWidget()
        self.preview.setMinimumSize(320, 180)
        inner.addWidget(self.preview, 1)
        self.play_box = QWidget()
        play_row = QHBoxLayout(self.play_box)
        play_row.setContentsMargins(0, 0, 0, 0)
        self.preview_play = QPushButton("▶")
        self.preview_play.setFixedSize(52, 32)
        font = self.preview_play.font()
        font.setPointSize(font.pointSize() + 4)
        self.preview_play.setFont(font)
        self.preview_play.setToolTip("Play / pause")
        self.preview_play.clicked.connect(self._toggle_preview)
        play_row.addWidget(self.preview_play)
        self.position = QSlider(Qt.Orientation.Horizontal)
        self.position.setRange(0, 0)
        self.position.sliderMoved.connect(lambda ms: self.player.setPosition(ms))
        play_row.addWidget(self.position, 1)
        self.position_label = QLabel("00:00")
        self.position_label.setMinimumWidth(90)
        play_row.addWidget(self.position_label)
        inner.addWidget(self.play_box)
        self.player = QMediaPlayer(self)
        self.player_audio = default_audio_output(self)
        self.player.setAudioOutput(self.player_audio)
        self.player.setVideoOutput(self.preview)
        self.player.durationChanged.connect(lambda ms: (self.position.setRange(0, ms),
                                                        self._preview_moved(self.player.position())))
        self.player.positionChanged.connect(self._preview_moved)
        self.player.playbackStateChanged.connect(
            lambda _s: self.preview_play.setText("❚❚" if self._preview_playing() else "▶"))

        row = QHBoxLayout()
        row.addWidget(QLabel("Game"))
        self.game_combo = QComboBox()
        for game in games.all_games():
            self.game_combo.addItem(game.name, game.id)
        self.game_combo.setCurrentIndex(max(0, self.game_combo.findData(self.prefs.get("app/game"))))
        self.game_combo.currentIndexChanged.connect(self._game_changed)
        row.addWidget(self.game_combo)
        row.addSpacing(12)
        self.language_combo = QComboBox()      # shown in Settings (no parent until the dialog takes it)
        for code, name in LANGUAGE_CHOICES:
            self.language_combo.addItem(name, code)
        self.language_combo.setCurrentIndex(max(0, self.language_combo.findData(self.prefs.get("app/language"))))
        self.language_combo.setToolTip("The language of the AI's titles and descriptions, and of the reaction words "
                                       "it listens for. Auto-Detect: the language you speak in the recording.")
        self.language_combo.currentIndexChanged.connect(
            lambda _i: self.prefs.set("app/language", self.language_combo.currentData()))
        self.min_ai = QDoubleSpinBox()
        self.min_ai.setRange(5.0, 10.0)
        self.min_ai.setSingleStep(0.5)
        self.min_ai.setDecimals(1)
        self.min_ai.setValue(min(10.0, max(5.0, round(float(self.prefs.get("app/min_ai")) * 2) / 2)))
        self.min_ai.setToolTip("The AI reviews every candidate (0-10); only moments it scores at least this are "
                               "kept. Moments you marked by saying \"clipar agora\" always stay.")
        self.min_ai.valueChanged.connect(lambda v: self.prefs.set("app/min_ai", round(v * 2) / 2))
        self.options_label = theme.muted(QLabel())
        self.options_label.setToolTip("Change them in Settings")
        self.language_combo.currentIndexChanged.connect(self._show_options)
        self.min_ai.valueChanged.connect(self._show_options)
        row.addWidget(self.options_label)
        row.addStretch(1)
        self.find_button = _primary("Find clips")
        self.find_button.setToolTip("Listens to the whole recording, looks at it 10 times a second, reads the text on "
                                    "screen, then a local AI reviews the best moments. The first time it downloads "
                                    "its models (~5 GB). A recording analysed before opens almost at once.")
        self.find_button.clicked.connect(self._start)
        row.addWidget(self.find_button)
        inner.addLayout(row)
        self._game_changed()

        self.bar = QProgressBar()
        self.bar.setTextVisible(True)
        inner.addWidget(self.bar)
        self.status = _elastic(QLabel())
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(300)
        self.log.setFixedHeight(88)
        inner.addWidget(self.log)
        buttons = QHBoxLayout()          # the status line, with the buttons that act on the running analysis
        buttons.addWidget(self.status, 1)
        self.enough_button = QPushButton("Use what we have")
        self.enough_button.setToolTip("Stop the AI review now: reviewed clips keep the AI's judgement, the rest the "
                                      "detectors' score.")
        self.enough_button.clicked.connect(self._enough)
        buttons.addWidget(self.enough_button)
        self.stop_button = QPushButton("Stop")
        self.stop_button.clicked.connect(self._stop)
        buttons.addWidget(self.stop_button)
        inner.addLayout(buttons)

        centre = QHBoxLayout()
        centre.addStretch(1)
        centre.addWidget(box, 3)
        centre.addStretch(1)
        outer.addLayout(centre)
        outer.addStretch(2)
        self.reset()

    def _show_options(self, *_ignored) -> None:
        self.options_label.setText(f"{self.language_combo.currentText()} · AI score ≥ {self.min_ai.value():g}")

    def refresh_recent(self) -> None:
        chosen = self.recent_combo.currentData()
        self.recent_combo.clear()
        for folder, data in library.recordings():
            self.recent_combo.addItem(data.get("name") or folder.name, str(folder))
            self.recent_combo.setItemData(self.recent_combo.count() - 1, data["source"], Qt.ItemDataRole.ToolTipRole)
        self.recent_combo.setCurrentIndex(self.recent_combo.findData(chosen) if chosen else -1)
        self.recent_box.setVisible(self.recent_combo.count() > 0)
        self.remove_button.setEnabled(self.recent_combo.currentIndex() >= 0)

    def _open_recent(self, index: int) -> None:
        folder = Path(self.recent_combo.itemData(index))
        data = library.info(folder)
        source = Path(data.get("source", ""))
        self.remove_button.setEnabled(True)
        if not source.is_file():
            self.status.setText(f"{source.name} is not at {source.parent} any more: drop it here from where it is.")
            return
        self.game_combo.setCurrentIndex(max(0, self.game_combo.findData(data.get("game"))))
        self.use(source)

    def _remove_recent(self) -> None:
        if self.recent_combo.currentData():
            self.remove_requested.emit(Path(self.recent_combo.currentData()))

    def reset(self) -> None:
        self.source = None
        self.refresh_recent()
        self._show_options()
        self.player.stop()
        self.player.setSource(QUrl())
        self.preview.setVisible(False)
        self.play_box.setVisible(False)
        self.drop.setText("Drop a video here, or click to choose")
        self.drop.setMinimumHeight(80)
        self.file_label.setText("")
        self.log.clear()
        self.bar.setValue(0)
        self.status.setText("")
        self._running(False)

    def _running(self, on: bool) -> None:
        self.drop.setEnabled(not on)
        self.game_combo.setEnabled(not on)
        self.recent_box.setEnabled(not on)
        self.language_combo.setEnabled(not on)
        self.min_ai.setEnabled(not on)
        self.find_button.setEnabled(not on and self.source is not None)
        for widget in (self.bar, self.log, self.stop_button):
            widget.setVisible(on or bool(self.log.toPlainText()))
        self.stop_button.setVisible(on)
        self.stop_button.setEnabled(on)
        self.enough_button.setVisible(False)
        self.enough_button.setEnabled(True)
        self.running.emit(on)

    def game(self) -> str:
        return self.game_combo.currentData() or games.default_id()

    def _game_changed(self, *_ignored) -> None:
        game = games.get(self.game())
        self.prefs.set("app/game", game.id)
        self.game_combo.setToolTip("Menus, maps and pause screens are cut out automatically." if game.menus else
                                   "Menus are not cut for this game yet; they only lower the score.")

    def _browse(self) -> None:
        suffixes = " ".join(f"*{s}" for s in sorted(pipeline.VIDEO_SUFFIXES))
        start = str(self.source.parent) if self.source else str(self.prefs.get("app/source_dir"))
        chosen, _ = QFileDialog.getOpenFileName(self, "Choose a recording", start, f"Videos ({suffixes})")
        if chosen:
            self.use(Path(chosen))

    def use(self, path: Path) -> None:
        if path.suffix.lower() not in pipeline.VIDEO_SUFFIXES or not path.is_file():
            QMessageBox.warning(self, APP_NAME, f"Not a video Gameplay AutoCut can read:\n{path}")
            return
        try:
            info = video_io.probe(path)
            tracks = track_count(path)
        except Exception as error:  # noqa: BLE001 -- shown to the user, not fatal
            QMessageBox.warning(self, APP_NAME, f"Could not read {path.name}:\n{error}")
            return
        if tracks == 0:
            QMessageBox.warning(self, APP_NAME, f"{path.name} has no audio: clips are found by their sound.")
            return
        self.source = path
        self.prefs.set("app/source_dir", str(path.parent))
        audio = "1 audio track" if tracks == 1 else f"{tracks} audio tracks"
        self.file_label.setText(f"{path.name}  ·  {clock(info.duration)}")
        self.file_label.setToolTip(f"{path}\n{info.width}×{info.height} · {info.fps:.0f} fps · {audio}")
        self.find_button.setEnabled(not self.runner.busy())
        self.drop.setText("Choose another video…  (or drop one here)")
        self.drop.setMinimumHeight(36)
        self.preview.setVisible(True)
        self.play_box.setVisible(True)
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        self.player.pause()   # shows the first frame

    def _preview_playing(self) -> bool:
        return self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def _toggle_preview(self) -> None:
        if self._preview_playing():
            self.player.pause()
        else:
            self.player.play()

    def _preview_moved(self, ms: int) -> None:
        if not self.position.isSliderDown():
            self.position.setValue(ms)
        self.position_label.setText(f"{clock(ms / 1000)} / {clock(self.player.duration() / 1000)}")

    def language(self) -> str:
        return self.language_combo.currentData() or "auto"

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls() and not self.runner.busy():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        urls = [u for u in event.mimeData().urls() if u.isLocalFile()]
        if urls:
            self.use(Path(urls[0].toLocalFile()))

    def _start(self) -> None:
        if self.source is None or self.runner.busy():
            return
        source, game, language, min_ai = self.source, self.game(), self.language(), self.min_ai.value()
        self.player.pause()
        self.log.clear()
        self.status.setText("Starting…")
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self._running(True)
        cancel = video_io.Canceller()
        self.skip = threading.Event()
        skip = self.skip

        def job(log, progress):
            span = pipeline.Span(progress)
            analysis = find_moments(source, game=game, language=language, min_ai=min_ai, log=log, review_skip=skip,
                                    progress=span.slice(0, 0.95).counting(), cancel=cancel)
            thumbs = span.slice(0.95, 1)
            if analysis.moments:
                log("   🖼️  Thumbnails…")
            for index, moment in enumerate(analysis.moments, start=1):
                thumb = analysis.cache / "thumbs" / f"{int(moment.peak)}.jpg"
                if not thumb.is_file():
                    video_io.thumbnail(source, thumb, moment.peak, THUMB.width(), cancel)
                thumbs.at(index / len(analysis.moments))
            return analysis

        self.runner.start(job, cancel, self._done, self._failed, self._cancelled)

    def _message(self, line: str) -> None:
        if line.strip():
            self.log.appendPlainText(line.rstrip())
            self.status.setText(line.strip().splitlines()[-1])
            if "AI review" in line and "stopped" not in line:
                self.enough_button.setVisible(True)
            if "Thumbnails" in line:
                self.enough_button.setVisible(False)

    def _enough(self) -> None:
        self.enough_button.setEnabled(False)
        self.status.setText("Finishing the review in progress…")
        self.skip.set()

    def _progress(self, done: int, total: int) -> None:
        if total > 0:
            self.bar.setRange(0, total)
            self.bar.setValue(done)

    def _done(self, analysis: Analysis) -> None:
        self._running(False)
        if not analysis.moments:
            self.status.setText(f"No clips with AI score ≥ {self.min_ai.value():g}.")
            self.status.setToolTip("Nothing stood out in this recording. AI Moments, Select and Create still show the previous one."
                                   if self.window() is not None else "")
            return
        self.status.setText(f"Done: {len(analysis.moments)} clips.")
        self.finished.emit(analysis)

    def _failed(self, error: str) -> None:
        self._running(False)
        self.status.setText("The analysis failed.")
        QMessageBox.critical(self, APP_NAME, f"The analysis failed:\n{error}")

    def _cancelled(self) -> None:
        self._running(False)
        self.status.setText("Stopped.")

    def _stop(self) -> None:
        self.stop_button.setEnabled(False)
        self.status.setText("Stopping…")
        self.runner.stop()

    def busy(self) -> bool:
        return self.runner.busy()

    def leave(self) -> None:
        self.player.pause()

    def stop_for_close(self) -> None:
        self.player.stop()
        self.runner.stop_for_close()


# --------------------------------------------------------------------------- 2. clips


LANGUAGE_CHOICES = (("auto", "Auto-Detect"), ("en", "English"), ("it", "Italian"), ("pt", "Portuguese"))
EDIT_STEP_S = 0.5        # one press of Start/End ±
MIN_CLIP_S = 1.0         # a cut never gets shorter than this
REVERSE_TICK_MS = 100    # "2× back": the player cannot play backwards, so it jumps back 0.2 s every 0.1 s
LOOP_SLACK_S = 0.5       # how far outside the clip the playhead may be and still count as "in the clip"
LIST_THUMB = QSize(112, 63)
CHECKBOX_STYLE = ("QTableView::indicator { width: 16px; height: 16px; border-radius: 3px; }"
                  "QTableView::indicator:unchecked { border: 2px solid #9a9db0; background: palette(base); }"
                  "QTableView::indicator:checked { border: 2px solid #8e6a00; background: #f1c21b; }")
PICKED_BG = QColor(241, 194, 27, 90)   # selected for a reel: a yellow wash, in the list and the table


class ClipsTab(Step):
    """AI Moments: watch the clips and fix their cuts.

    A selected clip loops (skipping the menus cut from it). Right-click it on the timeline or in the
    list, "Edit cut": the edit row unlocks -- Start/End ±0.5 s, "here" at the playhead, or drag its
    edges -- and playback runs freely until the cut is saved or cancelled. Ctrl + wheel anywhere on the
    page zooms the timeline. Edits last for this session.
    """

    def __init__(self, prefs: Prefs, session: Session) -> None:
        super().__init__()
        self.prefs = prefs
        self.session = session
        self.current: int | None = None
        self.editing: int | None = None
        self.edit_from: tuple[float, float] | None = None
        self.looping = True
        self.frame_s = 1 / 30
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        header = theme.page_header("AI Moments")
        self.summary = _elastic(header.subtitle_label)      # filled when a recording is loaded
        self.summary.setWordWrap(False)
        self.summary.setVisible(True)
        layout.addWidget(header)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.cards = QListWidget()
        self.cards.setItemDelegate(KeepBackground(self.cards))
        self.cards.setIconSize(LIST_THUMB)
        self.cards.setSpacing(2)
        self.cards.setMinimumWidth(260)
        self.cards.setToolTip("Right-click a clip to edit its cut. Yellow: selected for a reel (Select).")
        self.cards.currentItemChanged.connect(self._card_changed)
        self.cards.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.cards.customContextMenuRequested.connect(self._card_menu)
        splitter.addWidget(self.cards)

        player_box = QWidget()
        player = QVBoxLayout(player_box)
        player.setContentsMargins(0, 0, 0, 0)
        self.video = QVideoWidget()
        self.video.setMinimumSize(400, 225)
        player.addWidget(self.video, stretch=1)
        self.why_label = _elastic(QLabel())
        self.why_label.setWordWrap(True)
        self.why_label.setTextFormat(Qt.TextFormat.RichText)
        player.addWidget(self.why_label)
        splitter.addWidget(player_box)
        splitter.setSizes([330, 750])
        layout.addWidget(splitter, stretch=1)

        self.timeline = TimelineView()
        self.timeline.seek.connect(self._seek)
        self.timeline.picked.connect(self.open_clip)
        self.timeline.edit_requested.connect(self._start_edit)
        self.timeline.edges_dragged.connect(self._edges_dragged)
        self.timeline.save_requested.connect(self._save_edit)
        self.timeline.cancel_requested.connect(self._cancel_edit)
        layout.addWidget(self.timeline)

        controls = QHBoxLayout()
        self.time_label = QLabel("00:00.0")
        self.time_label.setMinimumWidth(80)
        controls.addWidget(self.time_label)
        controls.addStretch(1)
        self.reverse_button = QPushButton("◀◀ 2×")
        self.reverse_button.setCheckable(True)
        self.reverse_button.setToolTip("Rewind at 2×, no sound (J)")
        self.reverse_button.clicked.connect(self._reverse2)
        frame_back = QPushButton("◀|")
        frame_back.setToolTip("One frame back (,)")
        frame_back.clicked.connect(lambda: self._frame(-1))
        self.play_button = QPushButton("▶")
        self.play_button.setToolTip("Play / pause (Space or K)")
        frame_next = QPushButton("|▶")
        frame_next.setToolTip("One frame forward (.)")
        frame_next.clicked.connect(lambda: self._frame(1))
        self.play_button.clicked.connect(self._toggle_play)
        self.forward_button = QPushButton("2× ▶▶")
        self.forward_button.setCheckable(True)
        self.forward_button.setToolTip("Play at 2× (L)")
        self.forward_button.clicked.connect(self._forward2)
        for button in (self.reverse_button, frame_back, self.play_button, frame_next, self.forward_button):
            button.setMinimumSize(64, 34)
            font = button.font()
            font.setPointSize(font.pointSize() + 4)
            button.setFont(font)
            controls.addWidget(button)
        controls.addStretch(1)
        zoom_out = QPushButton("−")
        zoom_out.setToolTip("Zoom out (Ctrl + wheel anywhere here)")
        zoom_out.clicked.connect(lambda: self.timeline.zoom_by(1.5))
        zoom_in = QPushButton("+")
        zoom_in.setToolTip("Zoom in (Ctrl + wheel anywhere here)")
        zoom_in.clicked.connect(lambda: self.timeline.zoom_by(1 / 1.5))
        self.whole_button = QPushButton("Whole")
        self.whole_button.setToolTip("Show the whole recording. Drag the time ruler, or Shift + wheel, to move along.")
        self.whole_button.clicked.connect(self.timeline.fit)
        self.timeline.zoomed.connect(lambda: self.whole_button.setEnabled(not self.timeline.view.whole))
        for button in (zoom_out, zoom_in):
            button.setFixedWidth(34)
            controls.addWidget(button)
        controls.addWidget(self.whole_button)
        layout.addLayout(controls)

        # One line that has to fit the narrowest window: tight spacing and padding.
        edit_row = QHBoxLayout()
        edit_row.setSpacing(4)
        self.edit_box = QWidget()
        self.edit_box.setStyleSheet("QPushButton { padding: 5px 6px; }")
        edits = QHBoxLayout(self.edit_box)
        edits.setContentsMargins(0, 0, 0, 0)
        edits.setSpacing(4)
        for text, tip, action in (("Start −", f"Start {EDIT_STEP_S:g} s earlier", lambda: self._nudge("start", -EDIT_STEP_S)),
                                  ("Start +", f"Start {EDIT_STEP_S:g} s later", lambda: self._nudge("start", EDIT_STEP_S)),
                                  ("Start here", "Start at the playhead", lambda: self._here("start"))):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(action)
            edits.addWidget(button)
        self.range_label = QLabel()
        self.range_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.range_label.setMinimumWidth(170)
        edits.addWidget(self.range_label)
        for text, tip, action in (("End here", "End at the playhead", lambda: self._here("end")),
                                  ("End −", f"End {EDIT_STEP_S:g} s earlier", lambda: self._nudge("end", -EDIT_STEP_S)),
                                  ("End +", f"End {EDIT_STEP_S:g} s later", lambda: self._nudge("end", EDIT_STEP_S))):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(action)
            edits.addWidget(button)
        self.edit_box.setEnabled(False)
        self.edit_box.setToolTip("Right-click a clip and choose \"Edit cut\". You can also drag its edges.")
        edit_row.addWidget(self.edit_box)
        edit_row.addStretch(1)
        # Saving is its own step: on the far right, in colour, with a word on whether there is anything to save.
        self.edit_state = QLabel()
        self.edit_state.setMinimumWidth(90)
        self.edit_state.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        edit_row.addWidget(self.edit_state)
        self.save_button = QPushButton("✔  Save cut")
        self.save_button.setToolTip("Keep the new cut (also: right-click the timeline → Save cut)")
        self.save_button.clicked.connect(self._save_edit)
        theme.set_role(self.save_button, "success")
        self.cancel_edit_button = QPushButton("✖  Cancel")
        self.cancel_edit_button.setToolTip("Back to the cut as it was (also: right-click the timeline → Cancel edit)")
        self.cancel_edit_button.clicked.connect(self._cancel_edit)
        theme.set_role(self.cancel_edit_button, "danger")
        for button in (self.save_button, self.cancel_edit_button):
            button.setStyleSheet("QPushButton { padding: 4px 8px; }")
            button.setMinimumHeight(32)
            button.setEnabled(False)
            edit_row.addWidget(button)
        layout.addLayout(edit_row)

        self.player = QMediaPlayer(self)
        self.audio = default_audio_output(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.player.playbackStateChanged.connect(lambda _s: self._show_play_state())
        self.loop_timer = QTimer(self)
        self.loop_timer.setInterval(40)
        self.loop_timer.timeout.connect(self._tick)
        self.reverse_timer = QTimer(self)
        self.reverse_timer.setInterval(REVERSE_TICK_MS)
        self.reverse_timer.timeout.connect(self._reverse_tick)

        for keys, action in (("Space", self._space), ("K", self._toggle_play),
                             ("J", lambda: self.reverse_button.click()), ("L", lambda: self.forward_button.click()),
                             (",", lambda: self._frame(-1)), (".", lambda: self._frame(1))):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)

        session.loaded.connect(self._load)
        session.cut_changed.connect(self._cut_changed)
        session.picks_changed.connect(self._picks_changed)

    # -- shared state ---------------------------------------------------------------------------

    @property
    def analysis(self) -> Analysis | None:
        return self.session.analysis

    @property
    def ranges(self) -> list[tuple[float, float]]:
        return self.session.ranges

    def showEvent(self, event) -> None:
        if self.analysis is not None:
            self.loop_timer.start()
        QApplication.instance().installEventFilter(self)   # Ctrl + wheel anywhere on this page
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        QApplication.instance().removeEventFilter(self)
        super().hideEvent(event)

    def eventFilter(self, watched, event) -> bool:
        """Ctrl + wheel anywhere over this page zooms the timeline -- the video included, which Qt shows in a
        native window of its own, so the pointer position decides, not which object got the event."""
        if (event.type() != QEvent.Type.Wheel or not event.modifiers() & Qt.KeyboardModifier.ControlModifier
                or not self.isVisible() or QApplication.activeModalWidget() is not None):
            return False
        if not self.rect().contains(self.mapFromGlobal(QCursor.pos())):
            return False
        steps = event.angleDelta().y() / 120
        if steps:
            over = self.timeline.mapFromGlobal(QCursor.pos())
            anchor = self.timeline._t(over.x()) if self.timeline.rect().contains(over) else None
            self.timeline.zoom_by(0.8 ** steps, anchor)
        return True

    def _space(self) -> None:
        self._toggle_play()

    # -- the recording --------------------------------------------------------------------------

    def _load(self) -> None:
        analysis = self.analysis
        self._stop_motion()
        self.current = None
        self.editing, self.edit_from = None, None
        self._show_editing(False)
        self.looping = True
        try:
            fps = video_io.probe(analysis.path).fps
        except Exception:  # noqa: BLE001 -- only the frame step needs it
            fps = 30.0
        self.frame_s = 1 / fps if fps > 0 else 1 / 30
        self.player.setSource(QUrl.fromLocalFile(str(analysis.path)))
        self.cards.blockSignals(True)
        self.cards.clear()
        order = sorted(range(len(analysis.moments)), key=lambda i: -analysis.moments[i].score)
        for index in order:
            moment = analysis.moments[index]
            thumb = analysis.cache / "thumbs" / f"{int(moment.peak)}.jpg"
            item = QListWidgetItem(QIcon(QPixmap(str(thumb))), "")
            item.setData(Qt.ItemDataRole.UserRole, index)
            item.setToolTip(moment.explanation or ", ".join(moment.reasons))
            self.cards.addItem(item)
            self._label(item)
        self.cards.blockSignals(False)
        short, details = self.session.summary()
        self.summary.setText(short)
        self.summary.setToolTip(details)
        mixed = (analysis.voice or {}).get("mode") != "track"
        speech = [(w.start, w.end) for w in analysis.player_words] if mixed else []
        menus = analysis.menus or self._zero_shot_menus(analysis)
        self.timeline.set_recording(analysis.duration, analysis.curve, menus, analysis.waveform, speech)
        self.whole_button.setEnabled(False)
        self.range_label.setText("")
        self.why_label.setText("")
        self.time_label.setText("00:00.0")
        self._refresh_timeline()
        if self.isVisible():
            self.loop_timer.start()

    @staticmethod
    def _zero_shot_menus(analysis: Analysis) -> list[tuple[int, int]]:
        """Games without a menu detector: the seconds the zero-shot score is sure about, to draw them."""
        menu = analysis.signals.get("menu") or []
        spans, start = [], None
        for second, value in enumerate(list(menu) + [0.0]):
            if value >= 0.5 and start is None:
                start = second
            elif value < 0.5 and start is not None:
                spans.append((start, second))
                start = None
        return spans

    def _label(self, item: QListWidgetItem) -> None:
        index = item.data(Qt.ItemDataRole.UserRole)
        moment = self.analysis.moments[index]
        start, end = self.ranges[index]
        ai = moment.ai or {}
        score = f"AI {ai['score']}/10" if ai.get("score") is not None else f"score {moment.score}"
        title = _plain(self.session.title(index))
        title = title if len(title) <= 38 else title[:37].rstrip() + "…"
        star = "★ " if index in self.session.picked else ""
        item.setText(f"{star}{title}\n{score} · {clock(start)} · {self.session.kept(start, end):.0f}s")
        item.setBackground(PICKED_BG if index in self.session.picked else QColor(0, 0, 0, 0))

    def _card(self, index: int) -> QListWidgetItem | None:
        for row in range(self.cards.count()):
            item = self.cards.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == index:
                return item
        return None

    def _cut_changed(self, index: int) -> None:
        item = self._card(index)
        if item is not None:
            self._label(item)
        if index == self.current:
            self._update_range()
        if index == self.editing:
            self._show_edit_state()
        self._refresh_timeline()

    def _picks_changed(self) -> None:
        for row in range(self.cards.count()):
            self._label(self.cards.item(row))
        self._refresh_timeline()

    def _refresh_timeline(self) -> None:
        if self.analysis is None:
            return
        moments = [(i, start, end, i in self.session.picked) for i, (start, end) in enumerate(self.ranges)]
        self.timeline.set_moments(moments, self.current, self.editing)

    # -- picking a clip -------------------------------------------------------------------------

    def _card_changed(self, item: QListWidgetItem | None, previous: QListWidgetItem | None) -> None:
        if item is None or self.analysis is None:
            return
        index = item.data(Qt.ItemDataRole.UserRole)
        if self.editing is not None and index != self.editing and not self.finish_edit():
            # Put the edited clip back once the click is done: the view selects the clicked item after
            # this signal, so restoring it here would be undone.
            def restore() -> None:
                self.cards.blockSignals(True)
                self.cards.setCurrentItem(previous)
                self.cards.blockSignals(False)
            QTimer.singleShot(0, restore)
            return
        self._select(index)

    def open_clip(self, index: int) -> None:
        """Show and play this clip (from the timeline, or a double-click in Select)."""
        item = self._card(index)
        if item is None:
            return
        if self.cards.currentItem() is item and self.current == index:
            self._select(index)
            return
        self.cards.setCurrentItem(item)
        if self.current == index:
            self.cards.scrollToItem(item)

    def _select(self, index: int) -> None:
        self._stop_motion()
        self.current = index
        self.looping = self.editing is None
        start, end = self.ranges[index]
        self.timeline.show_span(start, end, context=max(3.0, 0.15 * (end - start)))
        self._update_range()
        self._seek(start)
        self.player.play()
        self.loop_timer.start()
        self._show_play_state()
        self._refresh_timeline()

    def _update_range(self) -> None:
        if self.current is None:
            return
        start, end = self.ranges[self.current]
        kept = self.session.kept(start, end)
        cut = (end - start) - kept
        self.range_label.setText(f"{precise(start)} → {precise(end)} · {kept:.1f}s")
        self.range_label.setToolTip(f"{cut:.0f} s of menu cut out" if cut >= 0.5 else "")
        moment = self.analysis.moments[self.current]
        ai = moment.ai or {}
        title = ai.get("title") or moment.label
        head = f"<b>{ICONS.get(moment.label, '')} {title}</b>" + (f" · AI {ai['score']}/10" if ai.get("score") is not None
                                                                   else f" · score {moment.score}")
        if moment.marked is not None:
            head = "📌 " + head
        if self.editing == self.current:
            head = "✂️ " + head
        self.why_label.setText(head)
        self.why_label.setToolTip("\n".join(x for x in (ai.get("description"), moment.explanation,
                                                        f'You said "clipar agora" at {clock(moment.marked)}'
                                                        if moment.marked is not None else None) if x))
        item = self._card(self.current)
        if item is not None:
            self._label(item)

    # -- playback -------------------------------------------------------------------------------

    def _position(self) -> float:
        return self.player.position() / 1000

    def _seek(self, seconds: float) -> None:
        seconds = min(max(0.0, seconds), self.analysis.duration if self.analysis else seconds)
        self.player.setPosition(int(seconds * 1000))
        self.timeline.set_playhead(seconds)
        self.time_label.setText(precise(seconds))
        if self.current is not None and self.editing is None:
            start, end = self.ranges[self.current]
            # Inside the clip it loops; moved outside it, playback goes on freely until a clip is picked.
            self.looping = start - LOOP_SLACK_S <= seconds <= end

    def _playing(self) -> bool:
        return self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def _stop_motion(self) -> None:
        """Back to normal: no rewinding, normal speed."""
        self.reverse_timer.stop()
        self.reverse_button.setChecked(False)
        self.forward_button.setChecked(False)
        if self.player.playbackRate() != 1.0:
            self.player.setPlaybackRate(1.0)

    def _show_play_state(self) -> None:
        self.play_button.setText("❚❚" if self._playing() and self.player.playbackRate() == 1.0 else "▶")
        if not self._playing() and self.forward_button.isChecked():
            self.forward_button.setChecked(False)

    def _toggle_play(self) -> None:
        """Play / pause at normal speed. While rewinding or at 2×, it goes back to normal play."""
        if self.analysis is None:
            return
        normal = self._playing() and self.player.playbackRate() == 1.0 and not self.reverse_timer.isActive()
        self._stop_motion()
        if normal:
            self.player.pause()
        else:
            self.player.play()
        self._show_play_state()

    def _forward2(self) -> None:
        if self.analysis is None:
            return
        on = self.forward_button.isChecked()
        self._stop_motion()
        if on:
            self.forward_button.setChecked(True)
            self.player.setPlaybackRate(2.0)
            self.player.play()
        else:
            self.player.pause()
        self._show_play_state()

    def _reverse2(self) -> None:
        if self.analysis is None:
            return
        on = self.reverse_button.isChecked()
        self._stop_motion()
        self.player.pause()
        if on:
            self.reverse_button.setChecked(True)
            self.reverse_timer.start()
        self._show_play_state()

    def _reverse_tick(self) -> None:
        if self.analysis is None:
            return
        position = self._position() - 2 * REVERSE_TICK_MS / 1000
        if self.current is not None and self.looping and self.editing is None:
            start, end = self.ranges[self.current]
            if position < start:
                position = end - 0.05             # rewinding loops too
            for a, b in self.analysis.menus:     # and skips the menus cut from the clip
                if a <= position < b:
                    position = max(start, a - 0.05)
        elif position <= 0:
            position = 0.0
            self._stop_motion()
        self.player.setPosition(int(position * 1000))
        self.timeline.set_playhead(position, follow=self.editing is None)
        self.time_label.setText(precise(position))

    def _frame(self, frames: int) -> None:
        if self.analysis is None:
            return
        self._stop_motion()
        self.player.pause()
        self._seek(self._position() + frames * self.frame_s)
        self._show_play_state()

    def _tick(self) -> None:
        if self.analysis is None or self.reverse_timer.isActive():
            return
        position = self._position()
        playing = self._playing()
        # While a cut is edited the view stays on it: the edges are what is being worked on.
        self.timeline.set_playhead(position, follow=playing and self.editing is None)
        self.time_label.setText(precise(position))
        if not playing or self.current is None or not self.looping or self.editing is not None:
            return
        jump = _loop_position(position, *self.ranges[self.current], self.analysis.menus)
        if jump is not None:
            self.player.setPosition(int(jump * 1000))

    # -- editing a cut --------------------------------------------------------------------------

    def _card_menu(self, point) -> None:
        item = self.cards.itemAt(point)
        if item is None:
            return
        index = item.data(Qt.ItemDataRole.UserRole)
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        edit = menu.addAction("Edit cut")
        edit.triggered.connect(lambda: self._start_edit(index))
        if self.editing is not None:
            edit.setEnabled(False)
            edit.setToolTip("Save or cancel the cut being edited first")
        menu.exec(self.cards.viewport().mapToGlobal(point))

    def _start_edit(self, index: int) -> None:
        if self.analysis is None or self.editing is not None:
            return   # one cut at a time; and again on the same one would lose its original bounds
        if self.current != index:
            self.open_clip(index)
        self.editing = index
        self.edit_from = self.ranges[index]
        self.looping = False
        self._show_editing(True)
        start, end = self.ranges[index]
        self.timeline.show_span(start, end, context=max(5.0, 0.3 * (end - start)))
        if not start - LOOP_SLACK_S <= self._position() <= end:
            self._seek(start)
        self._update_range()
        self._refresh_timeline()

    def _show_editing(self, on: bool) -> None:
        """The edit row, Save and Cancel follow whether a cut is being edited."""
        self.edit_box.setEnabled(on)
        self.save_button.setEnabled(on)
        self.cancel_edit_button.setEnabled(on)
        self._show_edit_state()

    def _show_edit_state(self) -> None:
        if self.editing is None:
            self.edit_state.setText("")
        elif self.ranges[self.editing] != self.edit_from:
            self.edit_state.setText(f"<b style='color:{theme.DANGER_HOVER}'>● Not saved</b>")
        else:
            self.edit_state.setText(f"<span style='color:{theme.MUTED}'>No changes yet</span>")

    def _set_range(self, start: float, end: float, edge: str) -> None:
        if self.editing is None:
            return
        start, end = max(0.0, start), min(self.analysis.duration, end)
        if edge == "start":
            start = min(start, end - MIN_CLIP_S)
        else:
            end = max(end, start + MIN_CLIP_S)
        self.session.set_range(self.editing, round(start, 2), round(end, 2))

    def _nudge(self, edge: str, delta: float) -> None:
        if self.editing is None:
            return
        start, end = self.ranges[self.editing]
        if edge == "start":
            self._set_range(start + delta, end, "start")
        else:
            self._set_range(start, end + delta, "end")

    def _here(self, edge: str) -> None:
        if self.editing is None:
            return
        start, end = self.ranges[self.editing]
        if edge == "start":
            self._set_range(self._position(), end, "start")
        else:
            self._set_range(start, self._position(), "end")

    def _edges_dragged(self, start: float, end: float) -> None:
        if self.editing is None:
            return
        old_start, _old_end = self.ranges[self.editing]
        self._set_range(start, end, "start" if start != old_start else "end")

    def _close_edit(self) -> None:
        self.editing, self.edit_from = None, None
        self._show_editing(False)
        self.looping = True
        self._update_range()
        self._refresh_timeline()

    def _save_edit(self) -> None:
        if self.editing is not None:
            self._close_edit()

    def _cancel_edit(self) -> None:
        if self.editing is not None and self.edit_from is not None:
            self.session.set_range(self.editing, *self.edit_from)
            self._close_edit()

    def finish_edit(self) -> bool:
        """Before leaving a cut that is being edited: save, discard, or stay. False = stay."""
        if self.editing is None:
            return True
        if self.ranges[self.editing] == self.edit_from:
            self._close_edit()
            return True
        answer = QMessageBox.question(
            self, APP_NAME, "Save the changes to this cut?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save)
        if answer == QMessageBox.StandardButton.Save:
            self._save_edit()
        elif answer == QMessageBox.StandardButton.Discard:
            self._cancel_edit()
        else:
            return False
        return True

    def leave(self) -> None:
        self._stop_motion()
        self.loop_timer.stop()
        self.player.pause()

    def stop_for_close(self) -> None:
        self._stop_motion()
        self.loop_timer.stop()
        self.player.stop()


# --------------------------------------------------------------------------- 3. select


class KeepBackground(QStyledItemDelegate):
    """The current row or item keeps its own background (the yellow of a clip selected for a reel):
    the selection is drawn over it as a light blue tint with blue edges, never instead of it."""

    TINT = QColor(69, 137, 255, 55)
    EDGE = QColor(69, 137, 255)

    def paint(self, painter, option, index) -> None:
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        plain = QStyleOptionViewItem(option)
        plain.state &= ~QStyle.StateFlag.State_Selected
        super().paint(painter, plain, index)
        if selected:
            rect = option.rect
            painter.fillRect(rect, self.TINT)
            painter.fillRect(rect.left(), rect.top(), rect.width(), 2, self.EDGE)
            painter.fillRect(rect.left(), rect.bottom() - 1, rect.width(), 2, self.EDGE)


class _Sortable(QTableWidgetItem):
    """A cell that sorts by a number (or text) of its own, not by what it shows."""

    def __init__(self, text: str, key) -> None:
        super().__init__(text)
        self.key = key

    def __lt__(self, other) -> bool:
        if isinstance(other, _Sortable):
            try:
                return self.key < other.key
            except TypeError:
                return str(self.key) < str(other.key)
        return super().__lt__(other)


class SelectTab(Step):
    """Select: every clip in a table; check the ones that become reels. Click a row to preview it,
    double-click to open it in AI Moments."""

    open_clip = Signal(int)

    COLUMNS = ("", "", "Score", "AI", "Title", "Description", "Reason", "Type", "Detected", "Start", "Length",
               "Menu")
    TIPS = ("Make a reel of this clip", "", "Final ranking score, 0-100 (detectors + AI)", "The AI review, 0-10",
            "", "", "Why the AI scored it so", "", "What the detectors heard and saw", "",
            "Length of the reel (menus cut out)", "Seconds of menu cut out of it")
    CHECK, THUMB_COL, SCORE, AI, TITLE, DESCRIPTION, REASON, TYPE, DETECTED, START, LENGTH, MENU = range(12)

    def __init__(self, prefs: Prefs, session: Session) -> None:
        super().__init__()
        self.prefs = prefs
        self.session = session
        self.previewing: int | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(theme.page_header("Select"))

        top = QHBoxLayout()
        top.addWidget(QLabel("Show AI ≥"))
        self.min_score = QDoubleSpinBox()
        self.min_score.setRange(5.0, 10.0)
        self.min_score.setSingleStep(0.5)
        self.min_score.setDecimals(1)
        self.min_score.setToolTip("Show only clips the AI scored at least this (checked clips always show). "
                                  "What the analysis keeps is set in Settings.")
        self.min_score.valueChanged.connect(self._filter)
        top.addWidget(self.min_score)
        top.addWidget(QLabel("Type"))
        self.type_combo = QComboBox()
        self.type_combo.setMinimumWidth(150)
        self.type_combo.setToolTip("Show one kind of clip only")
        self.type_combo.currentIndexChanged.connect(lambda _i: self._filter())
        top.addWidget(self.type_combo)
        top.addStretch(1)
        check_shown = QPushButton("Check shown")
        check_shown.clicked.connect(lambda: self._check_shown(True))
        uncheck = QPushButton("Uncheck all")
        uncheck.clicked.connect(lambda: self.session.set_picked(range(len(self.session.ranges)), False))
        top.addWidget(check_shown)
        top.addWidget(uncheck)
        self.count_label = QLabel()
        self.count_label.setMinimumWidth(90)
        top.addWidget(self.count_label)
        layout.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        for column, tip in enumerate(self.TIPS):
            if tip:
                self.table.horizontalHeaderItem(column).setToolTip(tip)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setIconSize(LIST_THUMB)
        # No highlight painted under the current row: it would turn a selected clip's yellow into violet
        # (KeepBackground draws the current row itself).
        self.table.setStyleSheet(CHECKBOX_STYLE + "QTableView { selection-background-color: transparent; }")
        self.table.setItemDelegate(KeepBackground(self.table))
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(LIST_THUMB.height() + 8)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        header = self.table.horizontalHeader()
        for column in range(len(self.COLUMNS)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (self.TITLE, self.DESCRIPTION, self.REASON, self.DETECTED):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        # Long texts get a narrow column; hover a cell (or widen the column) for the whole of it.
        header.resizeSection(self.TITLE, 160)
        header.resizeSection(self.DESCRIPTION, 150)
        header.resizeSection(self.REASON, 130)
        header.resizeSection(self.DETECTED, 130)
        self.table.itemChanged.connect(self._item_changed)
        self.table.currentCellChanged.connect(lambda row, _c, _pr, _pc: self._preview_row(row))
        self.table.cellDoubleClicked.connect(lambda row, _c: self._open_row(row))
        splitter.addWidget(self.table)

        side = theme.Card()
        side_layout = side.body
        self.video = QVideoWidget()
        self.video.setMinimumSize(280, 158)
        side_layout.addWidget(self.video, 1)
        self.preview_label = _elastic(QLabel())
        self.preview_label.setWordWrap(True)
        side_layout.addWidget(self.preview_label)
        open_button = QPushButton("Open in AI Moments")
        open_button.setToolTip("Watch it on the timeline and edit its cut (or double-click the row)")
        open_button.clicked.connect(lambda: self._open_row(self.table.currentRow()))
        side_layout.addWidget(open_button)
        splitter.addWidget(side)
        splitter.setSizes([960, 300])
        layout.addWidget(splitter, 1)

        self.player = QMediaPlayer(self)
        self.audio = default_audio_output(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.video)
        self.loop_timer = QTimer(self)
        self.loop_timer.setInterval(60)
        self.loop_timer.timeout.connect(self._loop)

        session.loaded.connect(self._load)
        session.cut_changed.connect(self._cut_changed)
        session.picks_changed.connect(self._picks_changed)

    # -- building the table ---------------------------------------------------------------------

    def _row_of(self, index: int) -> int | None:
        for row in range(self.table.rowCount()):
            if self.table.item(row, self.CHECK).data(Qt.ItemDataRole.UserRole) == index:
                return row
        return None

    def _index_of(self, row: int) -> int | None:
        item = self.table.item(row, self.CHECK) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _load(self) -> None:
        analysis = self.session.analysis
        self.player.stop()
        self.previewing = None
        self.player.setSource(QUrl.fromLocalFile(str(analysis.path)))
        self.preview_label.setText("")
        self.table.blockSignals(True)
        header = self.table.horizontalHeader()
        sort = ((header.sortIndicatorSection(), header.sortIndicatorOrder()) if self.table.rowCount()
                else (self.SCORE, Qt.SortOrder.DescendingOrder))
        self.table.setCurrentCell(-1, -1)
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(analysis.moments))
        for row, moment in enumerate(analysis.moments):
            ai = moment.ai or {}
            check = _Sortable("", 0)
            check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            check.setCheckState(Qt.CheckState.Unchecked)
            check.setData(Qt.ItemDataRole.UserRole, row)
            thumb = _Sortable("", moment.peak)
            thumb.setIcon(QIcon(QPixmap(str(analysis.cache / "thumbs" / f"{int(moment.peak)}.jpg"))))
            label = moment.label + (f" · {moment.label2}" if moment.label2 else "")
            cells = {
                self.CHECK: check, self.THUMB_COL: thumb,
                self.SCORE: _Sortable(str(moment.score), moment.score),
                self.AI: _Sortable(str(ai["score"]) if ai.get("score") is not None else "–",
                                   ai.get("score") if ai.get("score") is not None else -1),
                self.TITLE: _Sortable(ai.get("title") or "", ai.get("title") or ""),
                self.DESCRIPTION: _Sortable(ai.get("description") or "", ai.get("description") or ""),
                self.REASON: _Sortable(ai.get("why") or "", ai.get("why") or ""),
                self.TYPE: _Sortable(f"{ICONS.get(moment.label, '')} {label}", label),
                self.DETECTED: _Sortable(moment.explanation or ", ".join(moment.reasons), moment.explanation),
            }
            if moment.marked is not None:
                cells[self.TITLE].setText("📌 " + cells[self.TITLE].text())
                cells[self.TITLE].setToolTip(f'You said "clipar agora" at {clock(moment.marked)}')
            for column, cell in cells.items():
                if column not in (self.CHECK,):
                    cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                if column in (self.TITLE, self.DESCRIPTION, self.REASON, self.DETECTED) and cell.text():
                    cell.setToolTip(cell.toolTip() or cell.text())
                self.table.setItem(row, column, cell)
            self._fill_cut(row, row)
        self.table.setSortingEnabled(True)
        self.table.sortItems(*sort)
        self.table.blockSignals(False)
        self._fill_types()
        self.min_score.blockSignals(True)
        self.min_score.setValue(analysis.min_ai if analysis.min_ai is not None else 5.0)
        self.min_score.blockSignals(False)
        self._filter()
        self._picks_changed()

    def _fill_cut(self, row: int, index: int) -> None:
        start, end = self.session.ranges[index]
        kept = self.session.kept(start, end)
        cut = (end - start) - kept
        for column, cell in ((self.START, _Sortable(clock(start), start)),
                             (self.LENGTH, _Sortable(f"{kept:.0f}s", kept)),
                             (self.MENU, _Sortable(f"{cut:.0f}s" if cut >= 0.5 else "", cut))):
            cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.table.setItem(row, column, cell)

    def _fill_types(self) -> None:
        counts: dict[str, int] = {}
        for moment in self.session.analysis.moments:
            counts[moment.label] = counts.get(moment.label, 0) + 1
        self.type_combo.blockSignals(True)
        self.type_combo.clear()
        self.type_combo.addItem(f"All ({len(self.session.analysis.moments)})", None)
        for label in sorted(counts, key=lambda k: (k == UNLABELLED, -counts[k])):
            self.type_combo.addItem(f"{ICONS.get(label, '')} {label} ({counts[label]})", label)
        self.type_combo.blockSignals(False)

    # -- filters, checks, highlight -------------------------------------------------------------

    def _shown(self, index: int) -> bool:
        moment = self.session.analysis.moments[index]
        kind = self.type_combo.currentData()
        ai = (moment.ai or {}).get("score")
        good = moment.marked is not None or (float(ai) >= self.min_score.value() if ai is not None
                                             else self.session.analysis.min_ai is None)
        return good and (kind is None or moment.label == kind)

    def _filter(self, *_ignored) -> None:
        if self.session.analysis is None:
            return
        for row in range(self.table.rowCount()):
            index = self._index_of(row)
            # A checked clip never hides: it is going to be a reel.
            self.table.setRowHidden(row, not (self._shown(index) or index in self.session.picked))
        row = self._row_of(self.previewing) if self.previewing is not None else None
        if row is not None and not self.table.isRowHidden(row):   # hiding rows drops the selection
            self.table.blockSignals(True)
            self.table.selectRow(row)
            self.table.blockSignals(False)

    def _check_shown(self, on: bool) -> None:
        if self.session.analysis is not None:
            shown = [i for i in range(len(self.session.ranges)) if self._shown(i)]
            self.session.set_picked(shown, on)

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == self.CHECK:
            self.session.set_picked([item.data(Qt.ItemDataRole.UserRole)],
                                    item.checkState() == Qt.CheckState.Checked)

    def _picks_changed(self) -> None:
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            index = self._index_of(row)
            on = index in self.session.picked
            check = self.table.item(row, self.CHECK)
            check.key = 1 if on else 0          # sorting by this column groups the selected clips
            check.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
            for column in range(self.table.columnCount()):
                cell = self.table.item(row, column)
                if cell is not None:
                    cell.setBackground(PICKED_BG if on else QColor(0, 0, 0, 0))
        self.table.blockSignals(False)
        count = len(self.session.picked)
        self.count_label.setText(f"{count} selected" if count else "none selected")
        self._filter()

    def _cut_changed(self, index: int) -> None:
        row = self._row_of(index)
        if row is None:
            return
        self.table.blockSignals(True)
        sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)
        self._fill_cut(row, index)
        self.table.setSortingEnabled(sorting)
        self.table.blockSignals(False)
        self._picks_changed()

    # -- preview --------------------------------------------------------------------------------

    def _preview_row(self, row: int) -> None:
        index = self._index_of(row)
        if index is None or self.session.analysis is None:
            return
        self.previewing = index
        start, _end = self.session.ranges[index]
        self.preview_label.setText(f"<b>{self.session.title(index)}</b>")
        self.player.setPosition(int(start * 1000))
        self.player.play()
        self.loop_timer.start()

    def _loop(self) -> None:
        if self.previewing is None or self.session.analysis is None:
            return
        position = self.player.position() / 1000
        jump = _loop_position(position, *self.session.ranges[self.previewing], self.session.analysis.menus)
        if jump is not None:
            self.player.setPosition(int(jump * 1000))

    def _open_row(self, row: int) -> None:
        index = self._index_of(row)
        if index is not None:
            self.open_clip.emit(index)

    def leave(self) -> None:
        self.loop_timer.stop()
        self.player.pause()

    def stop_for_close(self) -> None:
        self.loop_timer.stop()
        self.player.stop()


# --------------------------------------------------------------------------- 4. make shorts


class ShortsStep(Step):
    """Create: watch each reel as it will come out, set framing and options, render; then watch the files."""

    restart = Signal()
    mode_changed = Signal(str)   # "ready" | "rendering" | "done"
    generated = Signal()         # "Generate" made all its reels (not "Render this reel", cancel or failure)

    def __init__(self, prefs: Prefs) -> None:
        super().__init__()
        self.prefs = prefs
        self.mode = "ready"
        self.analysis: Analysis | None = None
        self.clips: list[tuple[float, float, float, str, dict]] = []
        self.rendered: dict[tuple[float, float], Path] = {}   # a cut -> its reel, rendered in this session
        self.fps = 30.0
        self._drag_span: tuple[float, float] | None = None       # the teaser when the bar drag began
        self._rendering: list[int] = []                         # rows the running render makes
        self._every = False                                    # it was started by "Generate"
        self._finished: tuple | None = None                    # what the last finished render was made of and wrote
        self._how: dict[tuple, dict] = {}                      # how each of them is made (history.made)
        self.render_count = 0                                   # renders finished in this session (Upload shows the latest)
        self.render_runner = JobRunner(self)
        self.render_runner.message.connect(self._message)
        self.render_runner.progress.connect(self._progress)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        left = QVBoxLayout()
        self.player = ReelPlayer(self)
        self.player.install_shortcuts(self)
        left.addWidget(self.player, 1)
        view_row = QHBoxLayout()
        view_row.addStretch(1)
        self.preview_button = QPushButton("Preview")
        self.preview_button.setToolTip("The reel as it will be rendered, from the recording, with the framing, "
                                       "teaser and menu jumps of now")
        self.file_button = QPushButton("Rendered reel")
        self.file_button.setToolTip("The MP4 that was rendered, as it is")
        for button in (self.preview_button, self.file_button):
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setMinimumWidth(120)
            button.clicked.connect(lambda: self._show_row(self.clip_list.currentRow()))
            view_row.addWidget(button)
        self.preview_button.setChecked(True)
        view_row.addStretch(1)
        left.addLayout(view_row)
        layout.addLayout(left, 2)

        right = QVBoxLayout()
        header = theme.page_header("Create")
        self.summary = _elastic(header.subtitle_label)      # filled by prepare()
        self.summary.setVisible(True)
        right.addWidget(header)
        self.clip_list = QListWidget()
        self.clip_list.setToolTip('Click a reel to watch it. Rendered ones (✅) can be watched as the file: '
                                  '"Rendered reel" under the player.')
        self.clip_list.currentRowChanged.connect(self._row_changed)
        right.addWidget(self.clip_list, 1)
        self.panel = ReelsPanel(prefs)
        self.panel.framing_changed.connect(self._framing_changed)
        self.panel.template_changed.connect(self._template_changed)
        self.panel.element_selected.connect(self._show_overlay)
        self.panel.reel_changed.connect(self._reel_changed)
        self.panel.pick_requested.connect(lambda: self.panel.pick_at(self.player.file_position()))
        self.player.bar.teaser_drag_begin.connect(self._drag_begin)
        self.player.bar.teaser_dragged.connect(self._dragged)
        self.player.bar.teaser_drag_end.connect(self._drag_end)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.panel)
        right.addWidget(scroll, 4)
        output = theme.Card()                       # where it goes, how far it is, and the buttons: always in sight
        output.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)    # spare height: the settings'
        self.dest_label = theme.muted(_elastic(QLabel()))
        self.dest_label.setWordWrap(True)
        output.body.addWidget(self.dest_label)
        self.bar = QProgressBar()
        self.bar.setMinimumHeight(20)
        output.body.addWidget(self.bar)
        self.status = _elastic(QLabel())
        output.body.addWidget(self.status)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.open_button = QPushButton("Open folder")
        self.open_button.setMinimumHeight(34)
        self.open_button.clicked.connect(self._open_dest)
        buttons.addWidget(self.open_button)
        self.new_button = QPushButton("New video")
        self.new_button.setToolTip("Analyze another recording")
        self.new_button.setMinimumHeight(34)
        self.new_button.clicked.connect(self.restart.emit)
        buttons.addWidget(self.new_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setMinimumHeight(34)
        self.cancel_button.clicked.connect(self._cancel)
        buttons.addWidget(self.cancel_button)
        self.one_button = QPushButton("Render this reel")
        self.one_button.setToolTip("Render only the reel picked in the list, with the settings of now")
        self.one_button.setMinimumHeight(34)
        self.one_button.clicked.connect(lambda: self._generate([self.clip_list.currentRow()]))
        buttons.addWidget(self.one_button)
        self.go_button = _primary("Generate")
        self.go_button.setMinimumWidth(140)         # four buttons share this row once the reels are made
        self.go_button.setToolTip("Render the selected clips as 1080×1920 reels")
        self.go_button.clicked.connect(lambda: self._generate(list(range(len(self.clips))), every=True))
        buttons.addWidget(self.go_button)
        output.body.addLayout(buttons)
        right.addWidget(output)
        layout.addLayout(right, 3)

    def prepare(self, analysis: Analysis, clips: list[tuple[float, float, float, str, dict]]) -> None:
        if self.analysis is None or self.analysis.path != analysis.path:
            self.rendered = {}
            try:
                self.fps = video_io.probe(analysis.path).fps or 30.0
            except Exception:  # noqa: BLE001 -- only the frame step needs it
                self.fps = 30.0
        previous = self.clip_list.currentRow()
        # Coming back to a finished render (Generate moves on to Upload): while it is still of these clips and its
        # files are there, the status, the full bar and the "done" buttons stay.
        done = (self.mode == "done" and self._finished is not None
                and self._finished[:2] == (analysis.path, clips) and all(p.is_file() for p in self._finished[2]))
        self.analysis, self.clips = analysis, clips
        self._restore_rendered()
        self._show_dest()

        total = sum(self._kept(c[0], c[1]) for c in clips)
        self.summary.setText(f"{len(clips)} reel{'s' if len(clips) != 1 else ''} · {total:.0f}s")
        self.summary.setToolTip(f"From {analysis.path.name} · 1080×1920 MP4")
        self.clip_list.blockSignals(True)
        self.clip_list.clear()
        for row in range(len(clips)):
            self.clip_list.addItem("")
            self._label_row(row)
        if clips:
            self.clip_list.setCurrentRow(min(max(previous, 0), len(clips) - 1))
        self.clip_list.blockSignals(False)
        if not done:
            self.bar.setRange(0, 100)
            self.bar.setValue(0)
            self.status.setText("")
        self.go_button.setText(f"Generate {len(clips)} reel{'s' if len(clips) != 1 else ''}")
        self._set_mode("done" if done else "ready")
        self.panel.cuts = [(c[0], c[1]) for c in clips]
        self.panel.set_recording(analysis.path)
        if clips:
            self._show_row(self.clip_list.currentRow(), play=False)
        else:
            self.panel.set_reel(None)
            self.player.clear("No reels selected (Select)")

    def _restore_rendered(self) -> None:
        """Reels made in an earlier session, from the recording's _shorts.json."""
        path = youtube.manifest_path(self._dest(), self.analysis.path)
        if not path.is_file():
            return
        try:
            manifest = youtube.Manifest.load(path)
        except (OSError, ValueError, TypeError, AttributeError):
            return
        for start, end, *_rest in self.clips:
            for short in manifest.shorts:
                if (short.start is not None and short.end is not None and abs(short.start - start) < 0.011
                        and abs(short.end - end) < 0.011 and manifest.file(short).is_file()):
                    self.rendered.setdefault((start, end), manifest.file(short))

    def _kept(self, start: float, end: float) -> float:
        menus = self.analysis.menus if self.analysis is not None else None
        return sum(b - a for a, b in subtract(start, end, menus)) if menus else end - start

    def _label_row(self, row: int) -> None:
        start, end, _peak, label, ai = self.clips[row]
        what = ai.get("title") or label
        done = (start, end) in self.rendered
        item = self.clip_list.item(row)
        item.setText(f"{'✅ ' if done else ''}{row + 1}.  {ICONS.get(label, '')} {what[:48]}   {clock(start)}  ·  "
                     f"{self._kept(start, end):.0f}s")
        name = pipeline.moment_name(self.analysis.path, start)
        item.setToolTip(f"{clock(start)} → {clock(end)}  →  {name}" + ("  (rendered)" if done else ""))

    def _item(self, row: int) -> dict:
        start, end, peak, _label, ai = self.clips[row]
        return {"start": start, "end": end, "peak": peak, "best_at": (ai or {}).get("best_at"),
                "menus": self.analysis.menus, "title": (ai or {}).get("title") or ""}

    def _set_mode(self, mode: str) -> None:
        """ready -> rendering -> done. Each mode shows only the buttons that make sense in it."""
        self.mode = mode
        idle = mode != "rendering"      # after a render everything can be changed and generated again
        self.go_button.setVisible(idle)
        self.one_button.setVisible(idle)
        self.cancel_button.setVisible(not idle)
        self.cancel_button.setEnabled(not idle)
        self.open_button.setVisible(mode == "done")
        self.new_button.setVisible(mode == "done")
        for widget in (self.panel,):
            widget.setEnabled(idle)
        self._update_view_buttons()
        self.mode_changed.emit(mode)

    # -- the player

    def _cut(self, row: int) -> tuple[float, float] | None:
        return (self.clips[row][0], self.clips[row][1]) if 0 <= row < len(self.clips) else None

    def _update_view_buttons(self) -> None:
        cut = self._cut(self.clip_list.currentRow())
        has_file = cut is not None and cut in self.rendered and self.rendered[cut].is_file()
        busy = self.mode == "rendering"
        self.file_button.setEnabled(has_file and not busy)
        self.one_button.setEnabled(cut is not None and not busy)
        if self.file_button.isChecked() and not self.file_button.isEnabled():
            self.preview_button.setChecked(True)

    def _row_changed(self, row: int) -> None:
        self._show_row(row)

    def _show_row(self, row: int, play: bool = True) -> None:
        cut = self._cut(row)
        if self.analysis is None or cut is None:
            return
        self.panel.set_reel(self._item(row))
        self._update_view_buttons()
        if self.file_button.isChecked():
            self.player.show_file(self.rendered[cut], self.fps, play=play)
            return
        try:
            settings = Framing.from_prefs(self.prefs)
        except Exception as error:  # noqa: BLE001
            self.player.clear(f"Framing not valid:\n{error}")
            return
        mode = self.prefs.get("framing/mode")
        span = self.panel.teaser_span()
        item = self._item(row)
        reel = Reel(pipeline.reel_pieces(item, span), span is not None)
        self.player.show_preview(self.analysis.path, reel, settings, mode, self.fps, play=play)
        self._show_overlay()

    def _show_overlay(self) -> None:
        if self.analysis is not None and self.panel.item is not None:
            self.player.set_template(self.panel.template, self.panel.title_text(),
                                     self.analysis.player_words, self.analysis.subtitles,
                                     editing=self.panel.current_kind() == "caption")

    def _template_changed(self) -> None:
        if self.file_button.isChecked():         # like framing: seen on the preview, not on a finished file
            self.preview_button.setChecked(True)
            self._show_row(self.clip_list.currentRow(), play=self.player.playing())
        self._show_overlay()

    def _reel_changed(self) -> None:
        """The teaser was added, removed or moved: the preview plays the new pieces, from the teaser."""
        if self.file_button.isChecked():
            return
        self._show_row(self.clip_list.currentRow(), play=self.player.playing())
        if self.panel.teaser_span() is not None:
            self.player.seek(0.0)

    def _drag_begin(self) -> None:
        self._drag_span = self.panel.teaser_span()

    def _dragged(self, kind: str, delta: float) -> None:
        item = self.panel.item
        if self._drag_span is not None and item is not None:
            self.panel.set_span(dragged_span(kind, self._drag_span, delta, (item["start"], item["end"])), final=False)
            if self.player.bar.reel is not None:       # the bar follows at once; the player reloads on release
                self.player.bar.reel.pieces[0] = self.panel.teaser_span()
                self.player.bar.update()

    def _drag_end(self) -> None:
        span = self.panel.teaser_span()
        if span is not None and span != self._drag_span:
            self.panel.set_span(span)

    def _framing_changed(self) -> None:
        if self.file_button.isChecked():         # framing is seen on the preview, not on a finished file
            self.preview_button.setChecked(True)
            self._show_row(self.clip_list.currentRow(), play=self.player.playing())
        try:
            settings = Framing.from_prefs(self.prefs)
        except Exception:  # noqa: BLE001 -- the panel's own limits keep this rare; the render reports it
            return
        self.player.set_framing(settings, self.prefs.get("framing/mode"))

    def leave(self) -> None:
        self.player.pause()

    # -- render

    def _show_dest(self) -> None:
        self.dest_label.setText(f"Saving to {self._dest()}" if self.analysis is not None else "")
        self.dest_label.setToolTip(self.dest_label.text())

    def _dest(self) -> Path:
        """The reels of the recording open: in its own folder of cache/."""
        return library.reels_dir(self.analysis.path)

    def _generate(self, rows: list[int], every: bool = False) -> None:
        rows = [r for r in rows if 0 <= r < len(self.clips)]
        if self.analysis is None or not rows:
            return
        source, dest = self.analysis.path, self._dest()
        items = [self._item(r) for r in rows]
        words, subtitles = self.analysis.player_words, self.analysis.subtitles
        mode, edits = self.prefs.get("framing/mode"), self.panel.edits
        voice_info = self.analysis.voice or {}
        voice_track = voice_info.get("track") if voice_info.get("mode") == "track" else None
        library.remember(source, self.analysis.game)
        try:
            settings = Framing.from_prefs(self.prefs)
        except Exception as error:  # noqa: BLE001
            QMessageBox.warning(self, APP_NAME, f"The framing is not valid:\n{error}")
            return
        if self.file_button.isChecked():
            # Windows keeps a playing file locked: let go of it before it is written again.
            self.preview_button.setChecked(True)
            self._show_row(self.clip_list.currentRow(), play=False)
        cancel = video_io.Canceller()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self._rendering, self._every = rows, every
        from . import history          # noted now: the settings may change before the render ends

        self._how = {self._cut(r): history.made(self._item(r), self.clips[r][3], self.clips[r][4] or {},
                                                edits.get(reel_elements.key(*self._cut(r))), mode, settings.zoom)
                     for r in rows}
        self._set_mode("rendering")

        def job(log, progress):
            return pipeline.make_shorts(source, items, dest, settings=settings, mode=mode, edits=edits,
                                        words=words, subtitles=subtitles,
                                        voice_track=voice_track, log=log, progress=progress, cancel=cancel)

        self.render_runner.start(job, cancel, self._rendered, self._render_failed, self._render_cancelled)

    def _message(self, line: str) -> None:
        if line.strip():
            self.status.setText(line.strip().splitlines()[-1])

    def _progress(self, done: int, total: int) -> None:
        if total > 0:
            self.bar.setRange(0, total)
            self.bar.setValue(done)

    def _rendered(self, written: list[Path]) -> None:
        for row, path in zip(self._rendering, written):
            self.rendered[self._cut(row)] = path
            self._label_row(row)
        done = {self._cut(r) for r in self._rendering[:len(written)]}
        self._write_titles(self.panel.edits, {cut: how for cut, how in self._how.items() if cut in done})
        learned = self._record_picks(self._rendering[:len(written)])
        self.bar.setValue(self.bar.maximum())
        self.status.setText(f"✅ {len(written)} reel{'s' if len(written) != 1 else ''} saved")
        self.status.setToolTip(str(self._dest()) + (f"\nAdded to the evaluation set as {learned}" if learned else ""))
        self.render_count += 1
        self._finished = (self.analysis.path, list(self.clips), list(written)) if self.analysis is not None else None
        self._set_mode("done")
        # The player stays on the Preview, with the teaser, framing and overlays the reel was set up with:
        # the finished file is one click away ("Rendered reel") and is what Upload plays.
        if self._every:
            self.generated.emit()          # last: the window moves to Upload, which reads what was written above

    def _record_picks(self, rows: list[int]) -> str | None:
        """The reels just made become labels in the evaluation set: what the AI should have ranked first."""
        if self.analysis is None or not rows:
            return None
        from .evaluation import picks

        voice = self.analysis.voice or {}
        clips = [{"start": self.clips[r][0], "end": self.clips[r][1], "label": self.clips[r][3],
                  "title": (self.clips[r][4] or {}).get("title", "")} for r in rows]
        try:
            return picks.record(self.analysis.path, self.analysis.game, self.analysis.duration, clips,
                                voice_track=voice.get("track") if voice.get("mode") == "track" else None)
        except Exception:  # noqa: BLE001 -- a labelling problem must never spoil a finished render
            return None

    def _write_titles(self, edits: dict | None = None, how: dict | None = None) -> None:
        """Titles and descriptions beside the shorts, ready to paste when posting: every reel rendered."""
        edits = edits or {}
        made = [(self.rendered[c[:2]], c[4] or {}, upload_title(c, edits) if (c[4] or {}).get("title") or _typed_title(c, edits) else "")
                for c in self.clips if c[:2] in self.rendered]
        if self.analysis is None or not made:
            return
        lines = []
        for path, ai, title in made:
            lines.append(path.name)
            if title:
                lines.append(f"  Title: {title}")
            description = start_description(getattr(self, "prefs", None), self.analysis.game)
            if description:
                lines.append(f"  Description: {description}")
            lines.append("")
        target = made[0][0].parent / f"{self.analysis.path.stem}_titles.txt"
        try:
            target.write_text("\n".join(lines), encoding="utf-8")
        except OSError:
            pass
        # The same, as the manifest Upload posts from.
        from . import youtube

        rendered = [(self.rendered[c[:2]], c[0], c[1], upload_title(c, edits), start_description(getattr(self, "prefs", None), self.analysis.game))
                    for c in self.clips if c[:2] in self.rendered]
        typed = {self.rendered[c[:2]].name for c in self.clips if c[:2] in self.rendered and _typed_title(c, edits)}
        try:   # in the folder of the latest render: the one manifest() hands Upload
            youtube.record_render(made[-1][0].parent, self.analysis.path, self.analysis.game, rendered, retitled=typed,
                                  how={self.rendered[cut].name: made for cut, made in (how or {}).items()})
        except OSError:
            pass

    def last_rendered(self) -> Path | None:
        """The reel Upload opens on: the one picked in the list if it was rendered, else the latest rendered."""
        cut = self._cut(self.clip_list.currentRow())
        if cut is not None and cut in self.rendered:
            return self.rendered[cut]
        return list(self.rendered.values())[-1] if self.rendered else None

    def manifest(self) -> Path | None:
        """The _shorts.json of the recording rendered in this session, for Upload to open."""
        from . import youtube

        if self.analysis is None or not self.rendered:
            return None
        path = youtube.manifest_path(list(self.rendered.values())[-1].parent, self.analysis.path)
        return path if path.is_file() else None

    def _render_failed(self, error: str) -> None:
        QMessageBox.critical(self, APP_NAME, f"The shorts could not be made:\n{error}")
        self.status.setText("Failed.")
        self._set_mode("ready")

    def _render_cancelled(self) -> None:
        self.status.setText("Cancelled.")
        self.status.setToolTip("Reels finished before the cancel are kept.")
        self.bar.setValue(0)
        self._set_mode("ready")

    def _cancel(self) -> None:
        self.cancel_button.setEnabled(False)
        self.status.setText("Stopping…")
        self.render_runner.stop()

    def _open_dest(self) -> None:
        if self.analysis is not None and self._dest().is_dir():
            dest = self._dest()
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(dest)))

    def busy(self) -> bool:
        return self.render_runner.busy()

    def stop_for_close(self) -> None:
        self.render_runner.stop_for_close()
        self.player.clear()


ShortsTab = ShortsStep

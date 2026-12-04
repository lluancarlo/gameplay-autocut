"""The four tabs of the window: analyze -> clips -> select -> make reels.

Tab 1 finds the clips; tabs 2-4 share one Session (the clips, their cuts, which
ones become reels) and unlock once a recording is analysed (see gui.MainWindow). Long work -- the analysis, the renders, the preview frame --
runs on a Worker thread through JobRunner, so the window never freezes.
"""

from __future__ import annotations

import dataclasses
import threading
from pathlib import Path

from PySide6.QtCore import QRectF, QEvent, QObject, QSettings, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QCursor, QDesktopServices, QIcon, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QHeaderView, QSizePolicy, QSlider, QSpinBox, QSplitter, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import games, pipeline, shorts, video_io
from .captions import overlay_of
from .gui import APP_NAME, Worker, ZoomBar, default_output, default_source, same, settings_file
from .moments import Analysis, clock, find_moments
from .moments.audio import track_count
from .moments.labels import ICONS, UNLABELLED
from .moments.timeline import subtract
from .reel_player import Reel, ReelPlayer
from .timeline_view import TimelineView
from .timeline_view import clock as _clock

THUMB = QSize(240, 135)


def precise(seconds: float) -> str:
    return _clock(seconds, tenths=True)


def _title(text: str) -> QLabel:
    label = QLabel(text)
    font = label.font()
    font.setPointSize(font.pointSize() + 6)
    font.setBold(True)
    label.setFont(font)
    return label


def _primary(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setMinimumHeight(38)
    button.setMinimumWidth(180)
    font = button.font()
    font.setBold(True)
    button.setFont(font)
    button.setStyleSheet(
        "QPushButton { background: #24a148; color: white; border-radius: 4px; padding: 4px 16px; }"
        "QPushButton:disabled { background: #8d8d8d; color: #e0e0e0; }"
        "QPushButton:hover:!disabled { background: #198038; }")
    return button


def _flag(value) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes")


def _plain(text: str) -> str:
    """Without emoji: on a card, Qt measures the line without the emoji font and elides what follows."""
    return " ".join("".join(c for c in text if ord(c) < 0x2600 and c not in "️‍").split())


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

    GROUPS = ("app", "framing", "youtube", "shorts", "short", "moments")  # the last two are older builds' groups

    def __init__(self) -> None:
        self.settings = QSettings(str(settings_file()), QSettings.Format.IniFormat)
        self.values: dict[str, object] = {}
        self.defaults: dict[str, object] = {}
        framing = Framing.defaults()
        self.register("app/source_dir", str(default_source()), legacy="moments/source_dir")
        self.register("app/dest", str(default_output()))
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
        self.register("shorts/teaser", False, _flag)
        # captions / title / none; an older build's Captions checkbox (shorts/captions) is read as the first or last
        self.register("shorts/overlay", "captions", lambda v: overlay_of(v, _flag(v)), legacy="shorts/captions")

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


def rect_text(rect) -> str:
    return "" if rect is None else ",".join(f"{v:.4f}" for v in rect)


def parse_rect(text) -> tuple[float, float, float, float] | None:
    try:
        x, y, w, h = (float(v) for v in str(text).split(","))
    except ValueError:
        return None
    return (x, y, w, h) if w > 0 and h > 0 else None


def game_webcam(game_id: str | None):
    try:
        return getattr(games.get(game_id), "webcam", None)
    except Exception:  # noqa: BLE001
        return None


class RectSelector(QLabel):
    """One preview frame with a rectangle the user drags (inside) or resizes (bottom-right handle)."""

    changed = Signal()

    def __init__(self, pixmap: QPixmap, rect=None) -> None:
        super().__init__()
        self.setPixmap(pixmap.scaledToWidth(360, Qt.TransformationMode.SmoothTransformation))
        self.setFixedSize(self.pixmap().size())
        self.rect_n = rect or (0.7, 0.0, 0.3, 0.3)       # normalized x, y, w, h
        self._drag = None

    def _px(self) -> QRectF:
        x, y, w, h = self.rect_n
        return QRectF(x * self.width(), y * self.height(), w * self.width(), h * self.height())

    def set_rect(self, rect) -> None:
        self.rect_n = rect
        self.update()
        self.changed.emit()

    def _set_px(self, r: QRectF) -> None:
        w, h = max(r.width(), 12.0), max(r.height(), 12.0)
        x = min(max(r.x(), 0.0), self.width() - w)
        y = min(max(r.y(), 0.0), self.height() - h)
        self.set_rect((x / self.width(), y / self.height(), w / self.width(), h / self.height()))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setPen(QPen(QColor("#ffcc00"), 2))
        r = self._px()
        painter.drawRect(r)
        painter.fillRect(QRectF(r.right() - 8, r.bottom() - 8, 8, 8), QColor("#ffcc00"))

    def mousePressEvent(self, event) -> None:
        pos, r = event.position(), self._px()
        if QRectF(r.right() - 14, r.bottom() - 14, 14, 14).contains(pos):
            self._drag = ("size", pos, r)
        elif r.contains(pos):
            self._drag = ("move", pos, r)

    def mouseMoveEvent(self, event) -> None:
        if self._drag is None:
            return
        kind, start, r = self._drag
        d = event.position() - start
        if kind == "move":
            self._set_px(QRectF(r.x() + d.x(), r.y() + d.y(), r.width(), r.height()))
        else:
            self._set_px(QRectF(r.x(), r.y(), r.width() + d.x(), r.height() + d.y()))

    def mouseReleaseEvent(self, event) -> None:
        self._drag = None


def grab_frame(path) -> QPixmap | None:
    """One frame from the middle of the video, or None."""
    try:
        import cv2
        cap = cv2.VideoCapture(str(path))
        cap.set(cv2.CAP_PROP_POS_FRAMES, cap.get(cv2.CAP_PROP_FRAME_COUNT) / 2)
        ok, frame = cap.read()
        cap.release()
        if not ok:
            return None
        h, w = frame.shape[:2]
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        return QPixmap.fromImage(QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy())
    except Exception:  # noqa: BLE001
        return None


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


# --------------------------------------------------------------------------- the clips, shared by tabs 2-4


class Session(QObject):
    """One analysed recording: its moments, their cuts (edited in tab 2) and which ones become reels
    (checked in tab 3). Tabs 2, 3 and 4 all read and change this one object."""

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
        self.loaded.emit()

    def set_range(self, index: int, start: float, end: float) -> None:
        if self.ranges[index] != (start, end):
            self.ranges[index] = (start, end)
            self.cut_changed.emit(index)

    def set_picked(self, indices, on: bool) -> None:
        before = set(self.picked)
        self.picked = (self.picked | set(indices)) if on else (self.picked - set(indices))
        if self.picked != before:
            self.picks_changed.emit()

    def kept(self, start: float, end: float) -> float:
        """Seconds of the short: the cut minus the menus inside it."""
        menus = self.analysis.menus if self.analysis is not None else []
        return sum(b - a for a, b in subtract(start, end, menus)) if menus else end - start

    def clips(self) -> list[tuple[float, float, float, str, dict]]:
        """The selected moments in recording order, as tab 4 renders them."""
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
    """Tab 1: choose the recording and the game, find the clips. Ends by handing over the Analysis."""

    finished = Signal(object)  # Analysis
    running = Signal(bool)     # an analysis started / ended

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
        box = QFrame()
        box.setFrameShape(QFrame.Shape.StyledPanel)
        box.setMaximumWidth(960)
        inner = QVBoxLayout(box)
        inner.setContentsMargins(28, 24, 28, 24)
        inner.setSpacing(10)
        inner.addWidget(_title("Analyze a recording"))

        self.drop = QPushButton("Drop a video here, or click to choose")
        self.drop.setMinimumHeight(80)
        self.drop.setStyleSheet("QPushButton { border: 2px dashed palette(mid); border-radius: 8px; }")
        self.drop.setToolTip("Any recording: MP4, MKV, MOV… Your voice is found by itself, on its own audio track "
                             "or mixed with the game.")
        self.drop.clicked.connect(self._browse)
        inner.addWidget(self.drop)
        self.file_label = _elastic(QLabel())
        font = self.file_label.font()
        font.setBold(True)
        self.file_label.setFont(font)
        inner.addWidget(self.file_label)

        # The chosen recording, to watch before analysing it.
        self.preview = QVideoWidget()
        self.preview.setMinimumSize(480, 270)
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
        self.player_audio = QAudioOutput(self)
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
        self.language_combo = QComboBox()      # shown in File > Settings (no parent until the dialog takes it)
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
        self.options_label = QLabel()
        self.options_label.setStyleSheet("color: #6f6f6f;")
        self.options_label.setToolTip("Change them in File → Settings")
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
        inner.addWidget(self.status)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(300)
        self.log.setFixedHeight(120)
        inner.addWidget(self.log)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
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

    def reset(self) -> None:
        self.source = None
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
            self.status.setToolTip("Nothing stood out in this recording. Tabs 2-4 still show the previous one."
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
                  "QTableView::indicator:unchecked { border: 2px solid #6f6f6f; background: palette(base); }"
                  "QTableView::indicator:checked { border: 2px solid #8e6a00; background: #f1c21b; }")
PICKED_BG = QColor(241, 194, 27, 90)   # selected for a reel: a yellow wash, in the list and the table


class ClipsTab(Step):
    """Tab 2: watch the clips and fix their cuts.

    A selected clip loops (skipping the menus cut from it). Right-click it on the timeline or in the
    list, "Edit cut": the edit row unlocks -- Start/End ±0.5 s, "here" at the playhead, or drag its
    edges -- and playback runs freely until the cut is saved or cancelled. Ctrl + wheel anywhere in the
    tab zooms the timeline. Edits last for this session.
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

        self.summary = _elastic(QLabel())
        layout.addWidget(self.summary)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.cards = QListWidget()
        self.cards.setItemDelegate(KeepBackground(self.cards))
        self.cards.setIconSize(LIST_THUMB)
        self.cards.setSpacing(2)
        self.cards.setMinimumWidth(260)
        self.cards.setToolTip("Right-click a clip to edit its cut. Yellow: selected for a reel (tab 3).")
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

        edit_row = QHBoxLayout()
        edit_row.addStretch(1)
        self.edit_box = QWidget()
        edits = QHBoxLayout(self.edit_box)
        edits.setContentsMargins(0, 0, 0, 0)
        for text, tip, action in (("Start −", f"Start {EDIT_STEP_S:g} s earlier", lambda: self._nudge("start", -EDIT_STEP_S)),
                                  ("Start +", f"Start {EDIT_STEP_S:g} s later", lambda: self._nudge("start", EDIT_STEP_S)),
                                  ("Start here", "Start at the playhead", lambda: self._here("start"))):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(action)
            edits.addWidget(button)
        self.range_label = QLabel()
        self.range_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.range_label.setMinimumWidth(230)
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
        self.edit_state.setMinimumWidth(130)
        self.edit_state.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        edit_row.addWidget(self.edit_state)
        self.save_button = QPushButton("✔  Save cut")
        self.save_button.setToolTip("Keep the new cut (also: right-click the timeline → Save cut)")
        self.save_button.clicked.connect(self._save_edit)
        self.save_button.setStyleSheet(
            "QPushButton { background: #24a148; color: white; font-weight: bold; border-radius: 4px;"
            " padding: 4px 16px; } QPushButton:hover { background: #198038; }"
            " QPushButton:disabled { background: #c6c6c6; color: #f4f4f4; }")
        self.cancel_edit_button = QPushButton("✖  Cancel")
        self.cancel_edit_button.setToolTip("Back to the cut as it was (also: right-click the timeline → Cancel edit)")
        self.cancel_edit_button.clicked.connect(self._cancel_edit)
        self.cancel_edit_button.setStyleSheet(
            "QPushButton { background: #da1e28; color: white; font-weight: bold; border-radius: 4px;"
            " padding: 4px 16px; } QPushButton:hover { background: #a2191f; }"
            " QPushButton:disabled { background: #c6c6c6; color: #f4f4f4; }")
        for button in (self.save_button, self.cancel_edit_button):
            button.setMinimumHeight(32)
            button.setEnabled(False)
            edit_row.addWidget(button)
        layout.addLayout(edit_row)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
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
        QApplication.instance().installEventFilter(self)   # Ctrl + wheel anywhere in this tab
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        QApplication.instance().removeEventFilter(self)
        super().hideEvent(event)

    def eventFilter(self, watched, event) -> bool:
        """Ctrl + wheel anywhere over this tab zooms the timeline -- the video included, which Qt shows in a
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
        """Show and play this clip (from the timeline, or a double-click in tab 3)."""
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
            self.edit_state.setText("<b style='color:#da1e28'>● Not saved</b>")
        else:
            self.edit_state.setText("<span style='color:#6f6f6f'>No changes yet</span>")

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
    """Tab 3: every clip in a table; check the ones that become reels. Click a row to preview it,
    double-click to open it in tab 2."""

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

        top = QHBoxLayout()
        top.addWidget(QLabel("Show AI ≥"))
        self.min_score = QDoubleSpinBox()
        self.min_score.setRange(5.0, 10.0)
        self.min_score.setSingleStep(0.5)
        self.min_score.setDecimals(1)
        self.min_score.setToolTip("Show only clips the AI scored at least this (checked clips always show). "
                                  "What the analysis keeps is set in File → Settings.")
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
        self.table.setStyleSheet(CHECKBOX_STYLE)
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

        side = QWidget()
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(0, 0, 0, 0)
        self.video = QVideoWidget()
        self.video.setMinimumSize(320, 180)
        side_layout.addWidget(self.video, 1)
        self.preview_label = _elastic(QLabel())
        self.preview_label.setWordWrap(True)
        side_layout.addWidget(self.preview_label)
        open_button = QPushButton("Open in Clips")
        open_button.setToolTip("Watch it on the timeline and edit its cut (or double-click the row)")
        open_button.clicked.connect(lambda: self._open_row(self.table.currentRow()))
        side_layout.addWidget(open_button)
        splitter.addWidget(side)
        splitter.setSizes([960, 300])
        layout.addWidget(splitter, 1)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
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


class FramingDialog(QDialog):
    """Zoom, position, background and blur. Every change re-renders the preview beside it."""

    changed = Signal()

    def __init__(self, parent: QWidget, prefs: Prefs, source=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Adjust framing")
        self.prefs = prefs
        self._before = {k: prefs.get(k) for k in ("framing/zoom", "framing/offset_y", "framing/opacity", "framing/blur",
                                                  "framing/mode", "framing/cam_rect", "framing/game_rect")}
        form = QFormLayout(self)
        self.mode = QComboBox()
        self.mode.addItem("Blurred bars", "bars")
        self.mode.addItem("Webcam + gameplay", "webcam")
        self.mode.setItemData(0, "The whole picture, centred, with blurred bars above and below",
                              Qt.ItemDataRole.ToolTipRole)
        self.mode.setItemData(1, "Webcam on top, gameplay below; drag the yellow box over the webcam",
                              Qt.ItemDataRole.ToolTipRole)
        self.mode.setToolTip("The preview follows every change")
        self.mode.setCurrentIndex(max(0, self.mode.findData(prefs.get("framing/mode"))))
        self.mode.currentIndexChanged.connect(self._apply)
        form.addRow("Mode", self.mode)
        self.zoom = ZoomBar(low=0.05, high=2.0, value=prefs.get("framing/zoom"), step=0.05)
        self.zoom.setToolTip("1.0 fills the portrait frame and crops the sides; 0.5 leaves a blurred bar above and below.")
        form.addRow("Zoom", self.zoom)
        self.offset = QSpinBox()
        self.offset.setRange(-1920, 1920)
        self.offset.setSingleStep(10)
        self.offset.setSuffix(" px")
        self.offset.setValue(prefs.get("framing/offset_y"))
        self.offset.setToolTip("Move the clip up (negative) or down (positive).")
        form.addRow("Vertical position", self.offset)
        self.opacity = QDoubleSpinBox()
        self.opacity.setRange(0.0, 1.0)
        self.opacity.setSingleStep(0.05)
        self.opacity.setValue(prefs.get("framing/opacity"))
        self.opacity.setToolTip("Brightness of the blurred fill above and below, 0 (black) to 1.")
        form.addRow("Background", self.opacity)
        self.blur = QDoubleSpinBox()
        self.blur.setRange(0.0, 64.0)
        self.blur.setSingleStep(1.0)
        self.blur.setDecimals(1)
        self.blur.setValue(prefs.get("framing/blur"))
        form.addRow("Blur", self.blur)
        for widget in (self.zoom, self.offset, self.opacity, self.blur):
            widget.valueChanged.connect(self._apply)
        self.selector = None
        frame = grab_frame(source) if source else None
        if frame is not None:
            start = parse_rect(prefs.get("framing/cam_rect")) or game_webcam(prefs.get("app/game"))
            self.selector = RectSelector(frame, start)
            self.selector.changed.connect(self._apply)
            self.reset_cam = QPushButton("Reset to game default")
            self.reset_cam.clicked.connect(self._reset_cam)
            form.addRow("Webcam", self.selector)
            form.addRow("", self.reset_cam)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        defaults = buttons.addButton("Defaults", QDialogButtonBox.ButtonRole.ResetRole)
        defaults.clicked.connect(self._defaults)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.setMinimumWidth(420)

    def _apply(self, *_ignored) -> None:
        self.prefs.set("framing/mode", self.mode.currentData())
        mode = self.mode.currentData()
        for widget in (self.zoom, self.offset):
            widget.setEnabled(mode == "bars")
        for widget in (self.opacity, self.blur):
            widget.setEnabled(mode in ("bars", "webcam"))
        if self.selector is not None:
            self.selector.setEnabled(mode == "webcam")
            self.reset_cam.setEnabled(mode == "webcam")
            if mode == "webcam":
                self.prefs.set("framing/cam_rect", rect_text(self.selector.rect_n))
        self.prefs.set("framing/zoom", self.zoom.value())
        self.prefs.set("framing/offset_y", self.offset.value())
        self.prefs.set("framing/opacity", round(self.opacity.value(), 2))
        self.prefs.set("framing/blur", round(self.blur.value(), 1))
        self.changed.emit()

    def _reset_cam(self) -> None:
        self.prefs.set("framing/cam_rect", "")
        self.selector.set_rect(game_webcam(self.prefs.get("app/game")) or (0.7, 0.0, 0.3, 0.3))
        self.prefs.set("framing/cam_rect", "")

    def _defaults(self) -> None:
        self.prefs.set("framing/cam_rect", "")
        self.prefs.set("framing/game_rect", "")
        if self.selector is not None:
            self.selector.rect_n = game_webcam(self.prefs.get("app/game")) or (0.7, 0.0, 0.3, 0.3)
        d = Framing.defaults()
        for widget, value in ((self.zoom, d.zoom), (self.offset, d.offset_y), (self.opacity, d.opacity),
                              (self.blur, d.blur_sigma)):
            widget.blockSignals(True)
            widget.setValue(value)
            widget.blockSignals(False)
        self.mode.setCurrentIndex(0)
        self._apply()

    def reject(self) -> None:
        for key, value in self._before.items():
            self.prefs.set(key, value)
        self.changed.emit()
        super().reject()


class ShortsStep(Step):
    """Tab 4: watch each reel as it will come out, set framing and options, render; then watch the files."""

    restart = Signal()
    mode_changed = Signal(str)   # "ready" | "rendering" | "done"

    def __init__(self, prefs: Prefs) -> None:
        super().__init__()
        self.prefs = prefs
        self.mode = "ready"
        self.analysis: Analysis | None = None
        self.clips: list[tuple[float, float, float, str, dict]] = []
        self.rendered: dict[tuple[float, float], Path] = {}   # a cut -> its reel, rendered in this session
        self.fps = 30.0
        self._rendering: list[int] = []                         # rows the running render makes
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
        layout.addLayout(left, 1)

        right = QVBoxLayout()
        right.addWidget(_title("Make reels"))
        self.summary = _elastic(QLabel())
        right.addWidget(self.summary)
        self.clip_list = QListWidget()
        self.clip_list.setToolTip('Click a reel to watch it. Rendered ones (✅) can be watched as the file: '
                                  '"Rendered reel" under the player.')
        self.clip_list.currentRowChanged.connect(self._row_changed)
        right.addWidget(self.clip_list, 1)
        options = QHBoxLayout()
        self.adjust_button = QPushButton("Framing…")
        self.adjust_button.setToolTip("Zoom, position, background and blur")
        self.adjust_button.clicked.connect(self._adjust)
        options.addWidget(self.adjust_button)
        self.teaser_box = QCheckBox("Teaser")
        self.teaser_box.setToolTip("Open with 1.5 s of the best moment (yellow on the player's bar), then the clip "
                                   "from its start: the first 2-3 seconds decide whether people keep watching.")
        self.teaser_box.setChecked(bool(prefs.get("shorts/teaser")))
        self.teaser_box.toggled.connect(self._teaser_toggled)
        options.addWidget(self.teaser_box)
        options.addWidget(QLabel("Text on video"))
        self.overlay_combo = QComboBox()
        self.overlay_combo.setToolTip("Captions: your voice big at the bottom, the word being said in yellow, the "
                                      "game's dialogue at the top. Title: the reel's title in the top band, the "
                                      "one that is uploaded. Shown in the preview too.")
        for value, text in (("captions", "Captions"), ("title", "Title"), ("none", "None")):
            self.overlay_combo.addItem(text, value)
        self.overlay_combo.setCurrentIndex(max(0, self.overlay_combo.findData(prefs.get("shorts/overlay"))))
        self.overlay_combo.currentIndexChanged.connect(self._overlay_changed)
        options.addWidget(self.overlay_combo)
        options.addStretch(1)
        right.addLayout(options)
        self.framing_label = _elastic(QLabel())
        right.addWidget(self.framing_label)
        # the folder is chosen in File > Settings; these two live there (no parent until the dialog takes them)
        self.dest_edit = QLineEdit(str(prefs.get("app/dest")))
        self.dest_edit.editingFinished.connect(lambda: prefs.set("app/dest", self.dest_edit.text().strip()))
        self.browse_button = QPushButton("Browse…")
        self.browse_button.clicked.connect(self._browse_dest)
        self.dest_label = _elastic(QLabel())
        self.dest_label.setToolTip("Change it in File → Settings")
        self.dest_edit.textChanged.connect(self._show_dest)
        self._show_dest()
        right.addWidget(self.dest_label)
        self.bar = QProgressBar()
        self.bar.setMinimumHeight(20)
        right.addWidget(self.bar)
        self.status = _elastic(QLabel())
        right.addWidget(self.status)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.open_button = QPushButton("Open folder")
        self.open_button.setMinimumHeight(34)
        self.open_button.clicked.connect(self._open_dest)
        buttons.addWidget(self.open_button)
        self.new_button = QPushButton("New video")
        self.new_button.setToolTip("Analyze another recording (tab 1)")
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
        self.go_button.setToolTip("Render the selected clips as 1080×1920 reels")
        self.go_button.clicked.connect(lambda: self._generate(list(range(len(self.clips)))))
        buttons.addWidget(self.go_button)
        right.addLayout(buttons)
        layout.addLayout(right, 1)

    def prepare(self, analysis: Analysis, clips: list[tuple[float, float, float, str, dict]]) -> None:
        if self.analysis is None or self.analysis.path != analysis.path:
            self.rendered = {}
            try:
                self.fps = video_io.probe(analysis.path).fps or 30.0
            except Exception:  # noqa: BLE001 -- only the frame step needs it
                self.fps = 30.0
        previous = self.clip_list.currentRow()
        self.analysis, self.clips = analysis, clips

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
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.status.setText("")
        self.go_button.setText(f"Generate {len(clips)} reel{'s' if len(clips) != 1 else ''}")
        self._set_mode("ready")
        self._show_framing()
        if clips:
            self._show_row(self.clip_list.currentRow(), play=False)
        else:
            self.player.clear("No reels selected (tab 3)")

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
                "menus": self.analysis.menus, "title": (ai or {}).get("title") or _label}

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
        for widget in (self.adjust_button, self.teaser_box, self.overlay_combo, self.dest_edit, self.browse_button):
            widget.setEnabled(idle)
        self._update_view_buttons()
        self.mode_changed.emit(mode)

    def _show_framing(self) -> None:
        self.framing_label.setText(
            f"Framing: zoom {self.prefs.get('framing/zoom'):g} · position {self.prefs.get('framing/offset_y')} px · "
            f"background {self.prefs.get('framing/opacity'):.0%} · blur {self.prefs.get('framing/blur'):g}")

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
        teaser = self.teaser_box.isChecked()
        reel = Reel(pipeline.reel_pieces(self._item(row), teaser), teaser)
        self.player.show_preview(self.analysis.path, reel, settings, mode, self.fps, play=play)
        self._show_overlay(row)

    def _show_overlay(self, row: int) -> None:
        if self.analysis is None or not 0 <= row < len(self.clips):
            return
        self.player.set_overlay(self.overlay_combo.currentData(), self._item(row)["title"],
                                self.analysis.player_words, self.analysis.subtitles)

    def _overlay_changed(self, _index: int) -> None:
        self.prefs.set("shorts/overlay", self.overlay_combo.currentData())
        self._show_overlay(self.clip_list.currentRow())

    def _teaser_toggled(self, on: bool) -> None:
        self.prefs.set("shorts/teaser", on)
        if not self.file_button.isChecked():
            self._show_row(self.clip_list.currentRow(), play=self.player.playing())

    def _adjust(self) -> None:
        if self.file_button.isChecked():         # framing is seen on the preview, not on a finished file
            self.preview_button.setChecked(True)
            self._show_row(self.clip_list.currentRow(), play=self.player.playing())
        dialog = FramingDialog(self, self.prefs, self.analysis.path if self.analysis else None)
        dialog.changed.connect(self._framing_changed)
        dialog.exec()
        self._framing_changed()

    def _framing_changed(self) -> None:
        self._show_framing()
        try:
            settings = Framing.from_prefs(self.prefs)
        except Exception:  # noqa: BLE001 -- the dialog's own limits keep this rare; the render reports it
            return
        mode = self.prefs.get("framing/mode")
        self.player.set_framing(settings, mode)

    def leave(self) -> None:
        self.player.pause()

    # -- render

    def _show_dest(self, *_ignored) -> None:
        self.dest_label.setText(f"Saving to {self._dest()}")

    def _browse_dest(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Save shorts to", self.dest_edit.text().strip())
        if chosen:
            self.dest_edit.setText(str(Path(chosen)))
            self.prefs.set("app/dest", str(Path(chosen)))

    def _dest(self) -> Path:
        return Path(self.dest_edit.text().strip() or str(default_output()))

    def _generate(self, rows: list[int]) -> None:
        rows = [r for r in rows if 0 <= r < len(self.clips)]
        if self.analysis is None or not rows:
            return
        source, dest = self.analysis.path, self._dest()
        items = [self._item(r) for r in rows]
        words, subtitles = self.analysis.player_words, self.analysis.subtitles
        mode, teaser, burn = self.prefs.get("framing/mode"), self.teaser_box.isChecked(), self.overlay_combo.currentData()
        voice_info = self.analysis.voice or {}
        voice_track = voice_info.get("track") if voice_info.get("mode") == "track" else None
        self.prefs.set("app/dest", str(dest))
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
        self._rendering = rows
        self._set_mode("rendering")

        def job(log, progress):
            return pipeline.make_shorts(source, items, dest, settings=settings, mode=mode, teaser=teaser,
                                        overlay=burn, words=words, subtitles=subtitles,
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
        self._write_titles()
        learned = self._record_picks(self._rendering[:len(written)])
        self.bar.setValue(self.bar.maximum())
        self.status.setText(f"✅ {len(written)} reel{'s' if len(written) != 1 else ''} saved")
        self.status.setToolTip(str(self._dest()) + (f"\nAdded to the evaluation set as {learned}" if learned else ""))
        self._set_mode("done")
        current = self.clip_list.currentRow()
        if current in self._rendering and self.file_button.isEnabled():
            self.file_button.setChecked(True)          # straight to the file just made
            self._show_row(current)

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

    def _write_titles(self) -> None:
        """Titles and descriptions beside the shorts, ready to paste when posting: every reel rendered."""
        made = [(self.rendered[c[:2]], c[4] or {}) for c in self.clips if c[:2] in self.rendered]
        if self.analysis is None or not made:
            return
        lines = []
        for path, ai in made:
            lines.append(path.name)
            if ai.get("title"):
                lines.append(f"  Title: {ai['title']}")
            if ai.get("description"):
                lines.append(f"  Description: {ai['description']}")
            lines.append("")
        target = made[0][0].parent / f"{self.analysis.path.stem}_titles.txt"
        try:
            target.write_text("\n".join(lines), encoding="utf-8")
        except OSError:
            pass
        # The same, as the manifest tab 5 uploads from.
        from . import youtube

        rendered = [(self.rendered[c[:2]], c[0], c[1], (c[4] or {}).get("title") or c[3],
                     (c[4] or {}).get("description", "")) for c in self.clips if c[:2] in self.rendered]
        try:   # in the folder of the latest render: the one manifest() hands tab 5
            youtube.record_render(made[-1][0].parent, self.analysis.path, self.analysis.game, rendered)
        except OSError:
            pass

    def manifest(self) -> Path | None:
        """The _shorts.json of the recording rendered in this session, for tab 5 to open."""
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
        dest = self._dest()
        if dest.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(dest)))

    def busy(self) -> bool:
        return self.render_runner.busy()

    def stop_for_close(self) -> None:
        self.render_runner.stop_for_close()
        self.player.clear()


ShortsTab = ShortsStep

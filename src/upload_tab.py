"""Tab 5: post the rendered shorts to YouTube, scheduled one a day (the work itself is in youtube.py).

Open a recording's `_shorts.json` (tab 4 writes it beside the reels), check the titles,
descriptions and dates, press Upload. Every short that goes up is written back to the manifest
straight away, so a cancel, a lost connection or the daily quota never posts one twice. The tab
works on its own: it needs no analysed recording, only the folder of shorts.
"""

from __future__ import annotations

import dataclasses
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QDate, QDateTime, QEvent, QObject, Qt, QTime, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QDateEdit, QDateTimeEdit, QFileDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QTableWidget,
    QTableWidgetItem, QTimeEdit, QVBoxLayout, QWidget,
)

from . import video_io, youtube
from .gui import APP_NAME
from .reel_player import ReelPlayer
from .steps import JobRunner, Prefs, Step, _elastic, _flag, _primary, _title

FIRST, FILE, TITLE, WHEN, STATUS = range(5)
DAY_FORMAT = "ddd dd MMM yyyy"
UNSCHEDULED = QDateTime(QDate(2000, 1, 1), QTime(0, 0))   # the date box's "no date" value


class _OpenOnToday(QObject):
    """A short with no date shows its calendar on this month, not on the box's "no date" January 2000."""

    def __init__(self, edit: QDateTimeEdit) -> None:
        super().__init__(edit)
        self.edit = edit

    def eventFilter(self, calendar, event) -> bool:
        if event.type() == QEvent.Type.Show and self.edit.dateTime() == UNSCHEDULED:
            today = QDate.currentDate()
            calendar.setCurrentPage(today.year(), today.month())
        return False


def _when_text(short: youtube.Short) -> str:
    when = short.when()
    return when.strftime("%a %d %b  %H:%M") if when else "—"


class UploadTab(Step):
    """Tab 5: a manifest's shorts, their titles and dates, and the upload."""

    uploaded = Signal(int, object)      # (row, YouTube's video resource), sent from the worker thread
    settings_requested = Signal()       # the account lives in File > Settings
    account_changed = Signal(str)       # the account line, for the Settings dialog

    def __init__(self, prefs: Prefs) -> None:
        super().__init__()
        self.prefs = prefs
        self.defaults = youtube.Defaults.load()
        self._file_defaults = self.defaults
        prefs.register("youtube/upper", self.defaults.title_uppercase, _flag)
        self.game: str = str(prefs.get("app/game") or "")   # "" = none chosen: the post template is empty
        self.apply_defaults(refresh=False)
        prefs.register("youtube/manifest", "")
        prefs.register("youtube/time", self.defaults.publish_time.strftime("%H:%M"))
        prefs.register("youtube/last_day", "")          # the latest day a short was scheduled for, any batch
        self.manifest: youtube.Manifest | None = None
        self.channel: str | None = None
        self._checked_account = False
        self._uploading: list[int] = []
        self._error_kind: type | None = None
        self._filling = False
        self._offered: Path | None = None          # the render manifest tab 4 last handed over
        self._fps: dict[Path, float] = {}
        self._sign_in_cancel: video_io.Canceller | None = None
        self.runner = JobRunner(self)
        self.runner.message.connect(self._message)
        self.runner.progress.connect(self._progress)
        self.account_runner = JobRunner(self)
        self.uploaded.connect(self._one_uploaded)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self._save)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.player = ReelPlayer(self)
        self.player.install_shortcuts(self.player)      # not the tab: Space must type in the title box
        self.player.clear("Open a _shorts.json to see its shorts")
        layout.addWidget(self.player, 1)

        right = QVBoxLayout()
        right.addWidget(_title("Upload to YouTube"))

        account = QHBoxLayout()
        self.account_label = _elastic(QLabel())
        account.addWidget(self.account_label, 1)
        self.client_button = QPushButton("Client file…")      # these three are shown in File > Settings
        self.client_button.setToolTip("The client_secret.json downloaded from Google Cloud (a Desktop app client)")
        self.client_button.clicked.connect(self._choose_client)
        self.connect_button = QPushButton("Connect")
        self.connect_button.setToolTip("Sign in to Google in the browser and allow uploads to your channel")
        self.connect_button.clicked.connect(self._connect)
        self.signout_button = QPushButton("Sign out")
        self.signout_button.clicked.connect(self._sign_out)
        settings_button = QPushButton("Settings…")
        settings_button.setToolTip("Account, tags, title prefix and footer: File → Settings")
        settings_button.clicked.connect(self.settings_requested.emit)
        account.addWidget(settings_button)
        right.addLayout(account)

        open_row = QHBoxLayout()
        self.manifest_edit = QLineEdit()
        self.manifest_edit.setReadOnly(True)
        self.manifest_edit.setPlaceholderText("A recording's _shorts.json, beside its reels")
        open_row.addWidget(self.manifest_edit, 1)
        self.open_button = QPushButton("Open…")
        self.open_button.clicked.connect(self._browse_manifest)
        open_row.addWidget(self.open_button)
        right.addLayout(open_row)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["", "Video", "Title", "Goes public", "Status"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for column, mode in ((FIRST, QHeaderView.ResizeMode.ResizeToContents),
                             (FILE, QHeaderView.ResizeMode.Interactive),
                             (TITLE, QHeaderView.ResizeMode.Stretch),
                             (WHEN, QHeaderView.ResizeMode.ResizeToContents),
                             (STATUS, QHeaderView.ResizeMode.ResizeToContents)):
            header.setSectionResizeMode(column, mode)
        self.table.setColumnWidth(FILE, 140)
        self.table.setToolTip("Tick the shorts to upload. Click one to watch it and edit it below.")
        self.table.currentCellChanged.connect(lambda row, *_: self._row_changed(row))
        self.table.itemChanged.connect(self._item_changed)
        right.addWidget(self.table, 1)

        # -- the short picked in the table
        self.editor = QWidget()
        form = QFormLayout(self.editor)
        form.setContentsMargins(0, 0, 0, 0)
        title_row = QHBoxLayout()
        self.title_edit = QLineEdit()
        self.title_edit.textEdited.connect(self._title_edited)
        title_row.addWidget(self.title_edit, 1)
        self.title_count = QLabel()
        self.title_count.setMinimumWidth(52)
        title_row.addWidget(self.title_count)
        form.addRow("Title", title_row)
        self.posted_label = _elastic(QLabel())
        self.posted_label.setStyleSheet("color: #6f6f6f;")
        self.posted_label.setToolTip("The title as it is posted: the prefix, your title and as many hashtags "
                                     "from Tags as fit in 100 characters (config/youtube.json)")
        form.addRow("Posted as", self.posted_label)
        self.description_edit = QPlainTextEdit()
        self.description_edit.setFixedHeight(72)
        self.description_edit.textChanged.connect(self._description_edited)
        form.addRow("Description", self.description_edit)
        self.footer_label = _elastic(QLabel())
        self.footer_label.setToolTip("Added under every description (File → Settings)")
        self.footer_label.setStyleSheet("color: #6f6f6f;")
        form.addRow("", self.footer_label)
        self._show_footer()
        when_row = QHBoxLayout()
        self.when_edit = QDateTimeEdit()
        self.when_edit.setCalendarPopup(True)
        self.when_edit.setDisplayFormat(DAY_FORMAT + "  HH:mm")
        self.when_edit.setMinimumDateTime(UNSCHEDULED)
        self.when_edit.setSpecialValueText("Not scheduled: press Schedule, or pick a date")
        self.when_edit.dateTimeChanged.connect(self._when_edited)
        self._calendar_opener = _OpenOnToday(self.when_edit)
        self.when_edit.calendarWidget().installEventFilter(self._calendar_opener)
        when_row.addWidget(self.when_edit)
        when_row.addStretch(1)
        self.locate_button = QPushButton("Locate video…")
        self.locate_button.setToolTip("The file was renamed or moved after the render: point to it")
        self.locate_button.clicked.connect(self._locate)
        when_row.addWidget(self.locate_button)
        self.studio_button = QPushButton("Open in Studio")
        self.studio_button.setToolTip(f"Set the game title ({self.defaults.game_title or 'in Gaming'}) there: "
                                      "YouTube's API cannot")
        self.studio_button.clicked.connect(self._open_studio)
        when_row.addWidget(self.studio_button)
        form.addRow("Goes public", when_row)
        right.addWidget(self.editor)

        # -- the schedule, for every ticked short not yet uploaded
        plan = QHBoxLayout()
        plan.addWidget(QLabel("One a day from"))
        self.first_edit = QDateEdit()
        self.first_edit.setCalendarPopup(True)
        self.first_edit.setDisplayFormat(DAY_FORMAT)
        self.first_edit.setDate(QDate.currentDate())        # not the widget's own January 2000, even before a list opens
        plan.addWidget(self.first_edit)
        plan.addWidget(QLabel("at"))
        self.time_edit = QTimeEdit()
        self.time_edit.setDisplayFormat("HH:mm")
        at = youtube.parse_time(prefs.get("youtube/time")) or self.defaults.publish_time
        self.time_edit.setTime(QTime(at.hour, at.minute))
        self.time_edit.timeChanged.connect(lambda t: prefs.set("youtube/time", t.toString("HH:mm")))
        plan.addWidget(self.time_edit)
        self.schedule_button = QPushButton("Schedule")
        self.schedule_button.setToolTip("Give the ticked shorts not uploaded yet one day each, in list order")
        self.schedule_button.clicked.connect(self._schedule)
        plan.addWidget(self.schedule_button)
        plan.addStretch(1)
        right.addLayout(plan)

        # the same for every short; shown in File > Settings
        self.tags_edit = QLineEdit(self._template("tags"))
        self.tags_edit.setToolTip("Comma-separated; 500 characters in all")
        self.tags_edit.textChanged.connect(self._tags_edited)
        self.prefix_edit = QLineEdit(self._template("prefix"))
        self.prefix_edit.setToolTip("Put first in every title, e.g. [GTAVI]. Empty for none.")
        self.prefix_edit.textChanged.connect(lambda t: self._template_edited("prefix", t))
        self.footer_edit = QLineEdit(self._template("footer"))
        self.footer_edit.setToolTip("Added under every description, e.g. #GTA6 #GTAVI #Shorts. Empty for none.")
        self.footer_edit.textChanged.connect(lambda t: self._template_edited("footer", t))
        for edit in (self.tags_edit, self.prefix_edit, self.footer_edit):
            edit.setEnabled(bool(self.game))

        self.bar = QProgressBar()
        self.bar.setMinimumHeight(20)
        right.addWidget(self.bar)
        self.status = _elastic(QLabel())
        right.addWidget(self.status)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.folder_button = QPushButton("Open folder")
        self.folder_button.setMinimumHeight(34)
        self.folder_button.clicked.connect(self._open_folder)
        buttons.addWidget(self.folder_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setMinimumHeight(34)
        self.cancel_button.clicked.connect(self._cancel)
        buttons.addWidget(self.cancel_button)
        self.go_button = _primary("Upload")
        self.go_button.clicked.connect(self._upload)
        buttons.addWidget(self.go_button)
        right.addLayout(buttons)
        layout.addLayout(right, 1)

        self._show_account()
        self._set_uploading(False)
        last = str(prefs.get("youtube/manifest"))
        if last and Path(last).is_file():
            self.open_manifest(Path(last))
        else:
            self._fill()

    # -- the account

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._checked_account:
            self._checked_account = True
            self._check_account()

    def _check_account(self) -> None:
        """Who is signed in, asked once in the background (a refresh is a network call)."""
        if not youtube.TOKEN_FILE.is_file() or self.account_runner.busy():
            self._show_account()
            return
        def job(_log, _progress):
            return youtube.channel_name(youtube.credentials())

        self.account_runner.start(job, video_io.Canceller(), self._account_ok, self._account_failed)
        self._show_account()
        self.account_label.setText("Checking the YouTube sign-in…")

    def _account_ok(self, name: str) -> None:
        self.channel = name
        self._sign_in_cancel = None
        self._show_account()

    def _account_failed(self, error: str) -> None:
        self.channel = None
        self._sign_in_cancel = None
        self._show_account(error)

    def _account_cancelled(self) -> None:
        self._sign_in_cancel = None
        self._show_account("Sign-in cancelled")

    def apply_defaults(self, refresh: bool = True) -> None:
        """The title prefix, capitals and description footer from File > Settings (over config/youtube.json)."""
        clean = lambda text: re.sub(r"[<>]", "", str(text or "")).strip()
        self.defaults = dataclasses.replace(
            self._file_defaults, title_prefix=clean(self._template("prefix")),
            title_uppercase=bool(self.prefs.get("youtube/upper")),
            description_footer=clean(self._template("footer")))
        if refresh:
            self._show_footer()
            for row in range(self.table.rowCount()):
                self._show_short(row)
            self._count_title()
            self._refresh_go()

    # -- the post template (tags, title prefix, description footer): one set per game, "" without a game

    def _template(self, field: str) -> str:
        if not self.game:
            return ""
        key = f"youtube/{self.game}/{field}"
        if key not in self.prefs.values:
            # the first build had one global set: it becomes the gta6 set
            self.prefs.register(key, youtube.template_defaults(self.game)[field],
                                legacy=f"youtube/{field}" if self.game == "gta6" else None)
        return str(self.prefs.get(key))

    def _template_edited(self, field: str, text: str) -> None:
        if self.game:
            self._template(field)         # (registers the slot)
            self.prefs.set(f"youtube/{self.game}/{field}", text)
        self.apply_defaults()

    def set_game(self, game: str | None) -> None:
        """The game chosen in tab 1 changed: show that game's tags, prefix and footer."""
        self.game = str(game or "")
        for edit, field in ((self.tags_edit, "tags"), (self.prefix_edit, "prefix"), (self.footer_edit, "footer")):
            edit.setEnabled(bool(self.game))
            edit.setText(self._template(field))
        self.apply_defaults()

    def refresh_account(self) -> None:
        self._show_account()

    def _show_footer(self) -> None:
        footer = self.defaults.description_footer
        self.footer_label.setText(f"+ {footer}" if footer else "")
        self.footer_label.setVisible(bool(footer))

    def _show_account(self, problem: str = "") -> None:
        if not youtube.has_client():
            text = "⚠ Choose the client_secret.json from your Google Cloud project (File → Settings)"
        elif self.channel:
            text = f"✅ Connected as {self.channel}"
        elif problem:
            text = f"⚠ {problem}"
        else:
            text = "Not connected to YouTube (File → Settings)"
        self.account_label.setText(text)
        self.account_label.setToolTip(problem or text)
        self.account_changed.emit(text)
        busy = self.runner.busy() or self.account_runner.busy()
        self.client_button.setEnabled(not busy)
        if self._sign_in_cancel is not None:        # waiting on the browser: the button stops it
            self.connect_button.setText("Cancel sign-in")
            self.connect_button.setEnabled(True)
        else:
            self.connect_button.setEnabled(youtube.has_client() and not busy)
            self.connect_button.setText("Reconnect" if self.channel or youtube.TOKEN_FILE.is_file() else "Connect")
        self.signout_button.setEnabled(youtube.TOKEN_FILE.is_file() and not busy)

    def _choose_client(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "Client file from Google Cloud", str(Path.home() / "Downloads"),
                                                "Client secret (*.json)")
        if not chosen:
            return
        try:
            youtube.install_client(Path(chosen))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, APP_NAME, str(error))
            return
        self.channel = None
        self._show_account()
        self._connect()

    def _connect(self) -> None:
        if self._sign_in_cancel is not None:
            self._sign_in_cancel.cancel()
            self.connect_button.setEnabled(False)
            return
        if self.account_runner.busy() or self.runner.busy():
            return
        cancel = video_io.Canceller()

        def job(_log, _progress):
            return youtube.channel_name(youtube.connect(lambda: cancel.cancelled))

        self.account_runner.start(job, cancel, self._account_ok, self._account_failed, self._account_cancelled)
        self._sign_in_cancel = cancel
        self._show_account()
        self.account_label.setText("Finish the sign-in in your browser (5 minutes)…")

    def _sign_out(self) -> None:
        youtube.disconnect()
        self.channel = None
        self._show_account()

    # -- the manifest

    def enter(self, rendered: Path | None) -> None:
        """The window came to this tab: show the reels just rendered, or re-read the list for new ones."""
        if self.runner.busy():
            return
        if rendered is not None and rendered != self._offered:
            self._offered = rendered                  # a new render: show it, once
            if self.manifest is None or rendered != self.manifest.path:
                self.open_manifest(rendered)
                return
        self._save_now()                              # picks up shorts tab 4 added to the open file

    def _browse_manifest(self) -> None:
        start = self.manifest.folder if self.manifest else Path(str(self.prefs.get("app/dest")))
        chosen, _ = QFileDialog.getOpenFileName(
            self, "Shorts to upload", str(start),
            f"Shorts list (*{youtube.MANIFEST_SUFFIX} *{youtube.TITLES_SUFFIX});;All files (*)")
        if chosen:
            self.open_manifest(Path(chosen))

    def open_manifest(self, path: Path) -> None:
        self._save_now()                              # first: it may be the file about to be read
        try:
            manifest = youtube.Manifest.load(path)
        except (OSError, ValueError, TypeError, AttributeError) as error:
            QMessageBox.warning(self, APP_NAME, f"Could not read {path.name}:\n{error}")
            return
        self.manifest = manifest
        self.manifest_edit.setText(str(manifest.path))
        self.prefs.set("youtube/manifest", str(manifest.path))
        self.player.clear("Pick a short")
        self._fill()
        self.first_edit.setDate(self._first_free_day())
        if self.table.rowCount():
            self.table.setCurrentCell(0, TITLE)

    def _first_free_day(self) -> QDate:
        """Today, or the day after the last short scheduled (this list or any batch before it)."""
        day = date.today()
        last = [s.when().date() for s in (self.manifest.shorts if self.manifest else []) if s.uploaded and s.when()]
        try:
            remembered = str(self.prefs.get("youtube/last_day"))
            if remembered:
                last.append(date.fromisoformat(remembered))
        except ValueError:
            pass
        if last:
            day = max(day, max(last) + timedelta(days=1))
        return QDate(day.year, day.month, day.day)

    def _fill(self, keep: dict[str, bool] | None = None) -> None:
        """The table from the manifest. `keep`: tick states by short, from before a reload."""
        self._filling = True
        keep = keep or {}
        shorts = self.manifest.shorts if self.manifest else []
        self.table.setRowCount(len(shorts))
        for row, short in enumerate(shorts):
            tick = QTableWidgetItem()
            tick.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            ticked = keep.get(short.key, True) and not short.uploaded
            tick.setCheckState(Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)
            self.table.setItem(row, FIRST, tick)
            for column in (FILE, TITLE, WHEN, STATUS):
                self.table.setItem(row, column, QTableWidgetItem())
            self._show_short(row)
        self._filling = False
        self.editor.setEnabled(bool(shorts))
        self._refresh_go()

    def _short(self, row: int) -> youtube.Short | None:
        if self.manifest is None or not 0 <= row < len(self.manifest.shorts):
            return None
        return self.manifest.shorts[row]

    def _show_short(self, row: int) -> None:
        short = self._short(row)
        if short is None:
            return
        filling, self._filling = self._filling, True
        file = self.manifest.file(short)
        self.table.item(row, FILE).setText(Path(short.file).name)
        self.table.item(row, FILE).setToolTip(str(file))
        self.table.item(row, TITLE).setText(short.title)
        self.table.item(row, TITLE).setToolTip(short.title)
        self.table.item(row, WHEN).setText(_when_text(short))
        status = self.table.item(row, STATUS)
        tick = self.table.item(row, FIRST)
        if short.uploaded:
            status.setText("✅ Scheduled")
            status.setToolTip(f"{youtube.studio_url(short.video_id)}\nDouble-check the game title in Studio.")
            tick.setFlags(tick.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            tick.setCheckState(Qt.CheckState.Unchecked)
        else:
            found = self._problems(short)
            status.setText("⚠ " + found[0] if found else "Ready")
            status.setToolTip("\n".join(found))
        self._filling = filling

    def _row_changed(self, row: int) -> None:
        short = self._short(row)
        self._filling = True
        self.title_edit.setText(short.title if short else "")
        self.description_edit.setPlainText(short.description if short else "")
        when = short.when() if short else None
        if when is None:
            self.when_edit.setDateTime(UNSCHEDULED)
        else:
            self.when_edit.setDateTime(QDateTime(QDate(when.year, when.month, when.day),
                                                 QTime(when.hour, when.minute)))
        self._filling = False
        self._count_title()
        locked = short is None or short.uploaded or self.runner.busy()
        for widget in (self.title_edit, self.description_edit, self.when_edit):
            widget.setReadOnly(locked)
        self.locate_button.setEnabled(short is not None and not short.uploaded and not self.runner.busy())
        self.studio_button.setEnabled(bool(short and short.uploaded))
        if short is None:
            return
        file = self.manifest.file(short)
        if file.is_file():
            if file not in self._fps:
                try:
                    self._fps[file] = video_io.probe(file).fps or 30.0
                except Exception:  # noqa: BLE001 -- only the frame step needs it
                    self._fps[file] = 30.0
            self.player.show_file(file, self._fps[file], play=False)
        else:
            self.player.clear(f"{file.name}\nnot found: renamed or moved?\nLocate video…")

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if not self._filling and item.column() == FIRST:
            self._refresh_go()

    def _problems(self, short: youtube.Short) -> list[str]:
        d = self.defaults
        return youtube.problems(short, self.manifest.file(short), self._tags(),
                                prefix=d.title_prefix, upper=d.title_uppercase)

    def _count_title(self) -> None:
        """The counter is the title with its prefix (what must fit); the line under it is what is posted."""
        d, title = self.defaults, self.title_edit.text()
        n = youtube.title_length(youtube.full_title(title, d.title_prefix, [], d.title_uppercase)) if title.strip() else 0
        self.title_count.setText(f"{n}/{youtube.TITLE_MAX}")
        self.title_count.setStyleSheet("color: #da1e28;" if n > youtube.TITLE_MAX else "")
        self.posted_label.setText(youtube.full_title(title, d.title_prefix, self._tags(), d.title_uppercase)
                                  if title.strip() else "")

    def _title_edited(self, text: str) -> None:
        self._count_title()
        self._edit(lambda s: setattr(s, "title", text))

    def _description_edited(self) -> None:
        if not self._filling:
            self._edit(lambda s: setattr(s, "description", self.description_edit.toPlainText()))

    def _when_edited(self, value: QDateTime) -> None:
        if not self._filling:
            text = None if value == UNSCHEDULED else value.toString("yyyy-MM-ddTHH:mm")
            self._edit(lambda s: setattr(s, "publish_at", text))

    def _edit(self, change) -> None:
        row = self.table.currentRow()
        short = self._short(row)
        if self._filling or short is None or short.uploaded:
            return
        change(short)
        self._show_short(row)
        self._refresh_go()
        self._save_timer.start()

    def _tags(self) -> list[str]:
        return youtube.split_tags(self.tags_edit.text())

    def _tags_edited(self, text: str) -> None:
        if self.game:
            self._template("tags")
            self.prefs.set(f"youtube/{self.game}/tags", text)
        length = youtube.tags_length(self._tags())
        self.tags_edit.setStyleSheet("color: #da1e28;" if length > youtube.TAGS_MAX else "")
        self.tags_edit.setToolTip(f"Comma-separated · {length}/{youtube.TAGS_MAX} characters")
        for row in range(self.table.rowCount()):
            self._show_short(row)
        self._count_title()
        self._refresh_go()

    def _schedule(self) -> None:
        if self.manifest is None:
            return
        rows = [r for r in self._ticked() if not self.manifest.shorts[r].uploaded]
        first = self.first_edit.date().toPython()
        at = self.time_edit.time().toPython()
        for row, when in zip(rows, youtube.schedule(len(rows), first, at)):
            self.manifest.shorts[row].publish_at = when.strftime("%Y-%m-%dT%H:%M")
            self._show_short(row)
        self._row_changed(self.table.currentRow())
        self._refresh_go()
        self._save_now()
        if rows:
            self.status.setText(f"{len(rows)} short{'s' if len(rows) != 1 else ''} scheduled, "
                                f"{first:%a %d %b} to {(first + timedelta(days=len(rows) - 1)):%a %d %b} "
                                f"at {at:%H:%M}")

    def _locate(self) -> None:
        short = self._short(self.table.currentRow())
        if short is None or self.manifest is None:
            return
        chosen, _ = QFileDialog.getOpenFileName(self, f"Where is {Path(short.file).name}?", str(self.manifest.folder),
                                                "Videos (*.mp4 *.mov *.m4v);;All files (*)")
        if chosen:
            self.manifest.relink(short, Path(chosen))
            row = self.table.currentRow()
            self._show_short(row)
            self._row_changed(row)
            self._refresh_go()
            self._save_now()

    def _save(self) -> bool:
        """Write the list (merged with the file on disk); False, with the reason shown, when it fails."""
        if self.manifest is None:
            return True
        try:
            added = self.manifest.save()
        except OSError as error:
            self.status.setText(f"⚠ Could not save {self.manifest.path.name}: {error}")
            return False
        if added and not self.runner.busy():      # tab 4 rendered more since this list was read
            keep = {self.manifest.shorts[r].key: self.table.item(r, FIRST).checkState() == Qt.CheckState.Checked
                    for r in range(self.table.rowCount())}
            row = self.table.currentRow()
            self._fill(keep)
            if 0 <= row < self.table.rowCount():
                self.table.setCurrentCell(row, TITLE)
        return True

    def _save_now(self) -> bool:
        if self._save_timer.isActive():
            self._save_timer.stop()
        return self._save()

    def _open_studio(self) -> None:
        short = self._short(self.table.currentRow())
        if short and short.video_id:
            QDesktopServices.openUrl(QUrl(youtube.studio_url(short.video_id)))

    def _open_folder(self) -> None:
        folder = self.manifest.folder if self.manifest else Path(str(self.prefs.get("app/dest")))
        if folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # -- upload

    def _ticked(self) -> list[int]:
        return [r for r in range(self.table.rowCount())
                if self.table.item(r, FIRST).checkState() == Qt.CheckState.Checked]

    def _to_upload(self) -> list[int]:
        return [r for r in self._ticked() if not self.manifest.shorts[r].uploaded] if self.manifest else []

    def _refresh_go(self) -> None:
        n = len(self._to_upload())
        self.go_button.setText(f"Upload {n} short{'s' if n != 1 else ''}" if n else "Upload")
        self.go_button.setEnabled(n > 0 and not self.runner.busy())
        self.schedule_button.setEnabled(n > 0 and not self.runner.busy())

    def _defaults_now(self) -> youtube.Defaults:
        d = self.defaults
        return dataclasses.replace(d, tags=self._tags(), publish_time=self.time_edit.time().toPython())

    def _upload(self) -> None:
        rows = self._to_upload()
        if self.manifest is None or not rows:
            return
        self._save_now()
        tags, defaults = self._tags(), self._defaults_now()
        blocked = []
        for row in rows:
            short = self.manifest.shorts[row]
            found = self._problems(short)
            if found:
                blocked.append(f"{row + 1}. {short.title or short.file}: {', '.join(found)}")
        if blocked:
            QMessageBox.warning(self, APP_NAME, "Fix these first:\n\n" + "\n".join(blocked))
            return
        days = sorted({self.manifest.shorts[r].when().date() for r in rows})
        if len(days) < len(rows):
            answer = QMessageBox.question(
                self, APP_NAME, "Some of these shorts go public on the same day. Upload anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return

        items = [(row, self.manifest.file(self.manifest.shorts[row]),
                  youtube.body(self.manifest.shorts[row], defaults, tags), self.manifest.shorts[row].title)
                 for row in rows]
        sizes = [path.stat().st_size for _row, path, _body, _title in items]
        total_kb = max(sum(sizes) // 1024, 1)
        cancel = video_io.Canceller()
        self._uploading, self._error_kind = rows, None
        self.bar.setRange(0, total_kb)
        self.bar.setValue(0)

        def job(log, progress):
            try:
                creds = youtube.credentials()
                sent_before = 0
                for n, ((row, path, resource, title), size) in enumerate(zip(items, sizes), 1):
                    log(f"Uploading {n}/{len(items)}: {title}")
                    result = youtube.upload(
                        creds, path, resource,
                        lambda sent, _total, base=sent_before: progress((base + sent) // 1024, total_kb),
                        lambda: cancel.cancelled, log)
                    self.uploaded.emit(row, result)
                    sent_before += size
                return len(items)
            except (youtube.NotConnected, youtube.QuotaExceeded) as error:
                self._error_kind = type(error)
                raise

        self.runner.start(job, cancel, self._all_uploaded, self._upload_failed, self._upload_cancelled)
        self._set_uploading(True)                   # after start: busy() is what locks the editor

    def _one_uploaded(self, row: int, video: dict) -> None:
        short = self._short(row)
        if short is None:
            return
        short.video_id = video.get("id")
        short.uploaded_at = datetime.now().isoformat(timespec="seconds")
        short.published_at = (video.get("status") or {}).get("publishAt") or youtube.utc(short.when())
        if not self._save_now():
            # Posted but not written down: stop before more go up, and say which one it was.
            self.runner.stop()
            QMessageBox.critical(self, APP_NAME, f"“{short.title}” is on YouTube (id {short.video_id}) but "
                                 f"{self.manifest.path.name} could not be saved, so the upload was stopped.\n\n"
                                 "Close whatever holds the file and press Upload again only after checking "
                                 "Studio, or it may be posted twice.")
        day = short.when().date().isoformat()
        if day > str(self.prefs.get("youtube/last_day") or ""):
            self.prefs.set("youtube/last_day", day)
        self._show_short(row)
        if row == self.table.currentRow():
            self._row_changed(row)

    def _all_uploaded(self, count: int) -> None:
        self.bar.setValue(self.bar.maximum())
        game = f" Set the game title ({self.defaults.game_title}) in Studio." if self.defaults.game_title else ""
        self.status.setText(f"✅ {count} short{'s' if count != 1 else ''} uploaded and scheduled.{game}")
        self.status.setToolTip("Each one goes public on its date. Open in Studio (select it in the list) "
                               "to set the game title.")
        self._set_uploading(False)
        self.first_edit.setDate(self._first_free_day())

    def _upload_failed(self, error: str) -> None:
        done = sum(1 for r in self._uploading if self.manifest and self.manifest.shorts[r].uploaded)
        self._set_uploading(False)
        if self._error_kind is youtube.NotConnected:
            self.channel = None
            self._show_account(error)
        self.status.setText(f"⚠ Stopped after {done} of {len(self._uploading)}: {error}")
        self.status.setToolTip(error)
        if self._error_kind is not youtube.QuotaExceeded:
            QMessageBox.warning(self, APP_NAME, f"The upload stopped:\n{error}\n\n"
                                f"{done} short{'s' if done != 1 else ''} went up and are kept; "
                                "press Upload again for the rest.")

    def _upload_cancelled(self) -> None:
        done = sum(1 for r in self._uploading if self.manifest and self.manifest.shorts[r].uploaded)
        self.status.setText(f"Cancelled. {done} short{'s' if done != 1 else ''} went up before the cancel.")
        self.bar.setValue(0)
        self._set_uploading(False)

    def _cancel(self) -> None:
        self.cancel_button.setEnabled(False)
        self.status.setText("Stopping after this piece…")
        self.runner.stop()

    def _set_uploading(self, on: bool) -> None:
        self.cancel_button.setVisible(on)
        self.cancel_button.setEnabled(on)
        self.go_button.setVisible(not on)
        for widget in (self.open_button, self.first_edit,
                       self.time_edit, self.table, self.schedule_button, self.locate_button):
            widget.setEnabled(not on)
        self.tags_edit.setEnabled(not on and bool(self.game))
        self._show_account()
        self._refresh_go()
        self._row_changed(self.table.currentRow())
        if not on:
            self._save_now()                        # shows anything tab 4 added meanwhile

    def _message(self, line: str) -> None:
        if line.strip():
            self.status.setText(line.strip().splitlines()[-1])

    def _progress(self, done: int, total: int) -> None:
        if total > 0:
            self.bar.setRange(0, total)
            self.bar.setValue(done)

    # -- Step

    def leave(self) -> None:
        self.player.pause()
        self._save_now()

    def busy(self) -> bool:
        return self.runner.busy() or self.account_runner.busy()

    def stop_for_close(self) -> None:
        # Stop, then let the piece on the wire end (seconds: pieces are small) rather than kill the
        # thread mid-request, and record a short that finished meanwhile: its `uploaded` signal is
        # still queued, and dropping it would post that short again next time.
        self.runner.stop()
        self.account_runner.stop()
        self.runner.wait(130_000)
        self.account_runner.wait(5_000)
        QCoreApplication.sendPostedEvents(self)
        self._save_now()
        self.runner.stop_for_close()
        self.account_runner.stop_for_close()
        self.player.clear()

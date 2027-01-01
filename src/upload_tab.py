"""Channel > Upload: post the rendered shorts to YouTube, scheduled one a day (the work itself is in youtube.py).

The page shows the user's one video list: the shorts Create rendered and not posted yet, on top, then
every video of the channel, the latest first (read from YouTube on Refresh, and after sign-in).
Check the titles, descriptions and dates, press Upload. Every short that goes up is written back to
the list straight away, so a cancel, a lost connection or the daily quota never posts one twice.
"""

from __future__ import annotations

import dataclasses
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QDate, Qt, QTime, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QDateEdit, QFileDialog, QFormLayout, QHBoxLayout, QMenu,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QStackedWidget,
    QTableWidget, QTableWidgetItem, QTimeEdit, QVBoxLayout, QWidget,
)

from . import cuts, games, library, theme, thumbnails, video_io, youtube
from .gui import APP_NAME
from .online_video import OnlineVideo
from .reel_player import ReelPlayer
from .cooldown import Cooldown
from .steps import JobRunner, Prefs, Step, _elastic, _primary

FIRST, FILE, TITLE, WHEN, STATUS = range(5)
DAY_FORMAT = "ddd dd MMM yyyy"


def _when_text(short: youtube.Short) -> str:
    when = short.when()
    if when is None:
        return "—"
    return when.strftime("%a %d %b  %H:%M" if when.year == date.today().year else "%d %b %Y  %H:%M")


def _order(short: youtube.Short) -> str:
    """Sorted in reverse: the most recent day on top, whether it is still to upload or already on the
    channel. A short still without a day goes first, a video YouTube gave no date for last."""
    return short.publish_at or short.uploaded_at or ("" if short.uploaded else "9999")


class UploadTab(Step):
    """The Upload page: the video list, a short's titles and dates, and the upload."""

    uploaded = Signal(int, object)      # (row, YouTube's video resource), sent from the worker thread
    account_changed = Signal(str)       # the account line, for the Settings dialog
    edit_requested = Signal(str)        # "Edit" on a reel: its id (cuts.py), to open in Edit

    def __init__(self, prefs: Prefs, cooldown: Cooldown | None = None) -> None:
        super().__init__()
        self.prefs = prefs
        self._file_defaults = youtube.Defaults.load()          # config/youtube.json
        prefs.register("youtube/time", self._file_defaults.publish_time.strftime("%H:%M"))
        self.videos = youtube.VideoList.load()
        self.rows: list[youtube.Short] = []             # what the table shows, row by row
        self.channel: str | None = None
        self._checked_account = False
        self._uploading: list[int] = []
        self._error_kind: type | None = None
        self._filling = False
        self._seen_render = 0                      # Create's render count when this page last looked
        self._shown_row = -1                       # the row whose properties are in the editor
        self._released = False                     # the player was emptied for a render and not refilled yet
        self._fps: dict[Path, float] = {}
        self._sign_in_cancel: video_io.Canceller | None = None
        self._by_game: dict[str, youtube.Defaults] = {}    # each game's "Youtube posts" settings
        self.runner = JobRunner(self)
        self.runner.message.connect(self._message)
        self.runner.progress.connect(self._progress)
        self.account_runner = JobRunner(self)
        self.sync_runner = JobRunner(self)              # reading the channel's videos
        self.cooldown = cooldown or Cooldown(self)
        self.cooldown.changed.connect(self._gate_refresh)
        self.uploaded.connect(self._one_uploaded)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.player = ReelPlayer(self)
        self.player.install_shortcuts(self.player)      # not the page: Space must type in the title box
        self.player.clear("Pick a video")
        self.online = OnlineVideo(self)          # in the player's place for a video with no file here
        self.preview_stack = QStackedWidget()
        self.preview_stack.addWidget(self.player)
        self.preview_stack.addWidget(self.online)
        layout.addWidget(self.preview_stack, 1)

        right = QVBoxLayout()
        header = theme.page_header("Upload to YouTube")
        right.addWidget(header)

        self.account_label = _elastic(QLabel())
        self.account_label.setWordWrap(True)         # the whole sentence, also in a narrow window
        self.client_button = QPushButton("Client file…")      # these three are shown in Settings
        self.client_button.setToolTip("The client_secret.json downloaded from Google Cloud (a Desktop app client)")
        self.client_button.clicked.connect(self._choose_client)
        self.connect_button = QPushButton("Connect")
        self.connect_button.setToolTip("Sign in to Google in the browser and allow uploads to your channel")
        self.connect_button.clicked.connect(self._connect)
        self.signout_button = QPushButton("Sign out")
        self.signout_button.clicked.connect(self._sign_out)
        self.refresh_button = _primary("Refresh")
        self.refresh_button.setToolTip("Read your channel's videos from YouTube")
        self.refresh_button.clicked.connect(self._refresh_clicked)
        header.row.addWidget(self.refresh_button)
        right.addWidget(self.account_label)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["", "Video", "Title", "Day / hour", "Status"])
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
        self.table.setColumnWidth(FILE, 110)      # leaves the title some room in a narrow window
        self.table.setToolTip("Tick the shorts to upload. Click one to watch it and edit it below. "
                              "Videos with no status are not uploaded yet.")
        self.table.currentCellChanged.connect(self._cell_changed)
        self.table.itemChanged.connect(self._item_changed)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        right.addWidget(self.table, 1)

        # -- the short picked in the table: its properties, kept or dropped together with Save / Discard
        self.editor = theme.Card()
        box = self.editor.body
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        title_row = QHBoxLayout()
        self.title_edit = QLineEdit()
        self.title_edit.textEdited.connect(self._props_edited)
        title_row.addWidget(self.title_edit, 1)
        self.title_count = QLabel()
        self.title_count.setMinimumWidth(52)
        title_row.addWidget(self.title_count)
        form.addRow("Title", title_row)
        self.posted_label = theme.muted(_elastic(QLabel()))
        self.posted_label.setToolTip("The title as it is posted: the game's title pattern, with as many "
                                     "hashtags as fit in 100 characters (Settings > Youtube posts)")
        form.addRow("Posted as", self.posted_label)
        self.description_edit = QPlainTextEdit()
        self.description_edit.setFixedHeight(72)
        self.description_edit.textChanged.connect(self._props_edited)
        form.addRow("Description", self.description_edit)
        when_row = QHBoxLayout()
        self.day_edit = QDateEdit()
        self.day_edit.setCalendarPopup(True)
        self.day_edit.setDisplayFormat(DAY_FORMAT)
        self.day_edit.setDate(QDate.currentDate())
        self.day_edit.setToolTip("The day this short is published")
        self.day_edit.dateChanged.connect(self._props_edited)
        when_row.addWidget(self.day_edit)
        when_row.addWidget(QLabel("at"))
        self.hour_edit = QTimeEdit()
        self.hour_edit.setDisplayFormat("HH:mm")
        self.hour_edit.setToolTip("The hour this short is published (your local time)")
        self.hour_edit.timeChanged.connect(self._props_edited)
        when_row.addWidget(self.hour_edit)
        when_row.addStretch(1)
        form.addRow("Day / hour", when_row)
        box.addLayout(form)
        # one row under the form: what is done to the file on the left, to the edits on the right
        actions = QHBoxLayout()
        self.locate_button = QPushButton("Locate video…")
        self.locate_button.setToolTip("The file was renamed or moved after the render: point to it")
        self.locate_button.clicked.connect(self._locate)
        actions.addWidget(self.locate_button)
        self.studio_button = QPushButton("Open in Studio")
        self.studio_button.clicked.connect(self._open_studio)
        actions.addWidget(self.studio_button)
        actions.addStretch(1)
        self.save_button = QPushButton("Save")
        theme.set_role(self.save_button, "success")
        self.save_button.setToolTip("Keep the changes to this short's title, description, day and hour")
        self.save_button.clicked.connect(self._save_props)
        actions.addWidget(self.save_button)
        self.discard_button = QPushButton("Discard")
        theme.set_role(self.discard_button, "danger")
        self.discard_button.setToolTip("Put back what was last saved")
        self.discard_button.clicked.connect(self._discard_props)
        actions.addWidget(self.discard_button)
        box.addLayout(actions)
        right.addWidget(self.editor)

        self.bar = QProgressBar()
        self.bar.setMinimumHeight(20)
        right.addWidget(self.bar)
        self.status = _elastic(QLabel())
        right.addWidget(self.status)

        buttons = QHBoxLayout()
        self.remove_button = QPushButton("Remove from list")      # here: the editor's row is full
        self.remove_button.setMinimumHeight(34)
        self.remove_button.setToolTip("Do not upload this one. Its video file is kept.")
        self.remove_button.clicked.connect(self._remove)
        buttons.addWidget(self.remove_button)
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
        self._assign_days()
        self._fill()
        self._set_uploading(False)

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
        self.sync()

    def _account_failed(self, error: str) -> None:
        self.channel = None
        self._sign_in_cancel = None
        self._show_account(error)

    def _account_cancelled(self) -> None:
        self._sign_in_cancel = None
        self._show_account("Sign-in cancelled")

    def defaults_for(self, short: youtube.Short | None) -> youtube.Defaults:
        """The "Youtube posts" settings (over config/youtube.json) of the short's game; without one,
        of the game picked in Analyze."""
        game = games.get((short.game if short else "") or str(self.prefs.get("app/game"))).id
        found = self._by_game.get(game)
        if found is None:
            clean = lambda text: re.sub(r"[<>]", "", text).strip()
            post = self.prefs.post_settings(game)
            found = self._by_game[game] = dataclasses.replace(
                self._file_defaults, tags=youtube.split_tags(post["tags"]), title_prefix=clean(post["prefix"]),
                title_uppercase=post["upper"], title_pattern=clean(post["pattern"]) or youtube.DEFAULT_PATTERN)
        return found

    def apply_defaults(self) -> None:
        """The post settings changed: show every short by the new ones."""
        self._by_game = {}
        for row in range(self.table.rowCount()):
            self._show_short(row)
        self._count_title()
        self._refresh_go()

    def refresh_account(self) -> None:
        self._show_account()

    def _show_account(self, problem: str = "") -> None:
        if not youtube.has_client():
            text = "⚠ Choose the client_secret.json from your Google Cloud project (Settings)"
        elif self.channel:
            text = f"✅ Connected as {self.channel}"
        elif problem:
            text = f"⚠ {problem}"
        else:
            text = "Not connected to YouTube (Settings)"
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

    # -- the list

    def release(self) -> None:
        """Let go of the video being previewed (Windows keeps a playing file locked, and Create is about to rewrite it)."""
        self._released = True
        self.player.clear("Rendering…")

    def enter(self, focus: Path | None = None, render_count: int = 0) -> None:
        """The window came to this page: re-read the list for what Create added.

        `focus` is the reel Create was on; after a new render the list opens on it, playing the file that
        will be sent."""
        if self.runner.busy():
            if self._released:                        # rendered during an upload: fill the player again
                self._preview(self._short(self._shown_row))
            return
        fresh = render_count != self._seen_render
        self._seen_render = render_count
        self.reload()
        if fresh and focus is not None:
            self._focus(focus)
        elif self._released:                          # a cancelled or failed render left the player empty
            self._preview(self._short(self._shown_row))

    def reload(self) -> None:
        """Read the list again from disk, keeping the row and what is being edited."""
        self._reread()
        self._assign_days()
        self._refill()

    def _reread(self) -> None:
        old, self.videos = self.videos, youtube.VideoList.load()
        self.videos.keep_uploads(old)

    def _refresh_clicked(self) -> None:
        self.cooldown.start()
        self.sync()

    def _gate_refresh(self) -> None:
        """Closed while the channel is read or written to, and during the pause after a Refresh."""
        busy = self.sync_runner.busy() or self.runner.busy()
        self.refresh_button.setEnabled(not busy and not self.cooldown.remaining())
        self.refresh_button.setText(self.cooldown.label())

    def sync(self) -> None:
        """Bring the list up to date with the channel, in the background."""
        if not youtube.TOKEN_FILE.is_file() or self.sync_runner.busy() or self.runner.busy():
            return
        known = [s.video_id for s in self.videos.shorts if s.video_id]
        cancel = video_io.Canceller()

        def job(_log, _progress):
            return youtube.read_channel(youtube.credentials(), known, lambda: cancel.cancelled)

        self.sync_runner.start(job, cancel, self._synced, self._sync_failed, self._sync_state)
        self.status.setText("Reading your videos from YouTube…")
        self._sync_state()

    def _synced(self, result: tuple[str, list[dict]]) -> None:
        channel_id, items = result
        self._reread()
        if channel_id:
            self.videos.merge_channel(channel_id, items)
            thumbnails.remove(s.video_id for s in self.videos.shorts if s.removed)
            self.status.setText(f"{len(items)} video{'s' if len(items) != 1 else ''} on your channel.")
            self._save()
        else:
            self.status.setText("This Google account has no YouTube channel yet.")
        self._refill()
        self._sync_state()

    def _sync_failed(self, error: str) -> None:
        self.status.setText(f"⚠ Could not read your videos: {error}")
        self.status.setToolTip(error)
        self._sync_state()

    def _sync_state(self) -> None:
        """Upload waits for the read: it must not mark a video posted meanwhile as removed."""
        self._gate_refresh()
        self._refresh_go()

    def _refill(self) -> None:
        """The table again, on the same video, with the unsaved edits of it."""
        shown = self._short(self._shown_row)
        self._fill(shown.key if shown else None, self._draft() if self._dirty() else None)

    def _focus(self, file: Path) -> None:
        """Select the short whose video is `file` and show it (again: a render may have rewritten it)."""
        wanted = Path(file).resolve()
        for row, short in enumerate(self.rows):
            path = self.videos.file(short)
            if path is not None and path.resolve() == wanted:
                if row == self._shown_row:                  # the same short: its file may be new, its draft stays
                    self._preview(short)
                elif self._settle_draft(self._shown_row):
                    self._select(row)
                return

    def _select(self, row: int, keep: tuple[str, str, str] | None = None) -> None:
        """Make `row` the current one and show it, whatever was current before. `keep`: an unsaved draft
        (title, description, "YYYY-MM-DDTHH:MM") to put back into the editor over the stored values."""
        self.table.blockSignals(True)
        self.table.setCurrentCell(row, TITLE)
        self.table.blockSignals(False)
        self._row_changed(row)
        if keep is not None and not (self._short(row) or youtube.Short()).uploaded:
            title, description, when = keep
            self._filling = True
            self.title_edit.setText(title)
            self.description_edit.setPlainText(description)
            at = datetime.strptime(when, "%Y-%m-%dT%H:%M")
            self.day_edit.setDate(QDate(at.year, at.month, at.day))
            self.hour_edit.setTime(QTime(at.hour, at.minute))
            self._filling = False
            self._count_title()
            self._refresh_props()

    def _taken_days(self) -> set[date]:
        return {s.when().date() for s in self.videos.visible() if s.uploaded and not s.removed and s.when()}

    def _clashes(self, rows: list[int]) -> list[str]:
        """One line per day where a short in `rows` would go public with another video, naming them all."""
        def name(short: youtube.Short) -> str:
            return f'"{short.title or Path(short.file).name}"'

        picked: dict[date, list[str]] = {}
        for row in rows:
            picked.setdefault(self.rows[row].when().date(), []).append(name(self.rows[row]))
        live: dict[date, list[str]] = {}
        for short in self.videos.visible():
            if short.uploaded and not short.removed and short.when():
                live.setdefault(short.when().date(), []).append(name(short) + " (already on the channel)")
        lines = []
        for day in sorted(picked):
            names = picked[day] + live.get(day, [])
            if len(names) > 1:
                lines.append(f"{day:%a %d %b}: " + ", ".join(names))
        return lines

    def _first_free_day(self) -> date:
        """Today (tomorrow once the usual hour is too close), or the day after the last video scheduled
        or posted."""
        first = date.today()
        if datetime.combine(first, self._default_hour()) - datetime.now() < youtube.MIN_LEAD:
            first += timedelta(days=1)
        return max([first] + [day + timedelta(days=1) for day in self._taken_days()])

    def _default_hour(self):
        return youtube.parse_time(str(self.prefs.get("youtube/time"))) or self._file_defaults.publish_time

    def _assign_days(self) -> None:
        """A short with no day yet gets the next free one, at the usual hour (change it in the editor)."""
        waiting = [s for s in self.videos.visible() if not s.uploaded]
        pending = [s for s in waiting if s.when() is None]
        if not pending:
            return
        taken = self._taken_days() | {s.when().date() for s in waiting if s.when()}
        day, at = self._first_free_day(), self._default_hour()
        for short in sorted(pending, key=lambda s: (s.file.rsplit("/", 1)[0], s.start or 0.0)):
            while day in taken:
                day += timedelta(days=1)
            short.publish_at = datetime.combine(day, at).strftime("%Y-%m-%dT%H:%M")
            taken.add(day)
        self._save()

    def _fill(self, key: str | None = None, draft: tuple[str, str, str] | None = None) -> None:
        """The table from the list, on the video `key` (with its unsaved `draft`), else on the top one."""
        self._filling = True
        self._shown_row = -1
        self.rows = sorted(self.videos.visible(), key=_order, reverse=True)
        self.table.setRowCount(len(self.rows))
        for row, short in enumerate(self.rows):
            tick = QTableWidgetItem()
            flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            if not short.uploaded:
                flags |= Qt.ItemFlag.ItemIsUserCheckable
                tick.setCheckState(Qt.CheckState.Unchecked if short.skip else Qt.CheckState.Checked)
            tick.setFlags(flags)
            self.table.setItem(row, FIRST, tick)
            for column in (FILE, TITLE, WHEN, STATUS):
                self.table.setItem(row, column, QTableWidgetItem())
            self._show_short(row)
        self._filling = False
        self.editor.setEnabled(bool(self.rows))
        self._refresh_go()
        row = next((r for r, s in enumerate(self.rows) if s.key == key), None)
        if row is not None:
            self._select(row, draft)
        elif self.rows:
            self._select(0)
        else:
            self._row_changed(-1)

    def _short(self, row: int) -> youtube.Short | None:
        return self.rows[row] if 0 <= row < len(self.rows) else None

    def edit_state(self, short: youtube.Short | None) -> tuple[str | None, str]:
        """(the reel id Edit opens, or None when it cannot; why not)."""
        if short is None:
            return None, ""
        if short.uploaded:
            return None, "Already uploaded to YouTube: it can no longer be edited"
        file = self.videos.file(short)
        reel = cuts.for_file(file) if file is not None else None
        if reel is None:
            return None, "Made by an older version: open its recording in Creation to bring it into Edit"
        if not reel.has_cut():
            return None, "Its cut is not made: generate it in Creation › 3 Select"
        return reel.id, ""

    def _menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        short = self._short(row)
        if short is None:
            return
        reel_id, why = self.edit_state(short)
        menu = QMenu(self)
        action = menu.addAction("Edit", lambda: self._edit(row, reel_id))
        action.setEnabled(reel_id is not None and not self.runner.busy())
        if why:
            action.setText(f"Edit  ({why})")
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _edit(self, row: int, reel_id: str | None) -> None:
        if reel_id is not None and self._settle_draft(row):
            self.player.clear("Opened in Edit")       # its file is about to be rendered again
            self.edit_requested.emit(reel_id)

    def _show_short(self, row: int) -> None:
        short = self._short(row)
        if short is None:
            return
        filling, self._filling = self._filling, True
        file = self.videos.file(short)
        # a reel's finished file is 4_final.mp4 in a folder named after it: that name says which reel
        self.table.item(row, FILE).setText((file.parent.name if file.name == cuts.FINAL else file.name) if file else "—")
        self.table.item(row, FILE).setToolTip(str(file) if file else "Only on YouTube")
        self.table.item(row, TITLE).setText(short.title)
        self.table.item(row, TITLE).setToolTip(short.title)
        self.table.item(row, WHEN).setText(_when_text(short))
        status = self.table.item(row, STATUS)
        if short.uploaded:
            status.setText(short.status())
            status.setToolTip("" if short.removed else youtube.studio_url(short.video_id))
        else:                               # not uploaded: no status, only what stands in the way
            found = self._problems(short)
            status.setText("⚠ " + found[0] if found else "")
            status.setToolTip("\n".join(found))
        self._filling = filling

    def _cell_changed(self, row: int, _column: int, previous: int, _previous_column: int) -> None:
        if self._filling or row == previous:            # (a click on another column of the same row)
            return
        if not self._settle_draft(previous):
            self.table.blockSignals(True)               # Cancel: stay on the short being edited
            self.table.setCurrentCell(previous, TITLE)
            self.table.blockSignals(False)
            return
        self._row_changed(row)

    def _stored_when(self, short: youtube.Short) -> datetime:
        return short.when() or datetime.combine(date.today(), self._default_hour())

    def _row_changed(self, row: int) -> None:
        """Show short `row`: its properties in the editor (nothing unsaved) and its video in the player."""
        short = self._short(row)
        self._shown_row = row if short is not None else -1
        self._filling = True
        self.title_edit.setText(short.title if short else "")
        self.description_edit.setPlainText(short.description if short else "")
        when = self._stored_when(short) if short else datetime.combine(date.today(), self._default_hour())
        self.day_edit.setDate(QDate(when.year, when.month, when.day))
        self.hour_edit.setTime(QTime(when.hour, when.minute))
        self._filling = False
        self._count_title()
        locked = short is None or short.uploaded or self.runner.busy()
        for widget in (self.title_edit, self.description_edit, self.day_edit, self.hour_edit):
            widget.setReadOnly(locked)
        waiting = short is not None and not short.uploaded and not self.runner.busy()
        self.locate_button.setEnabled(waiting)
        self.remove_button.setEnabled(waiting)
        self.studio_button.setEnabled(bool(short and short.uploaded and not short.removed))
        self._refresh_props()
        self._preview(short)

    def _preview(self, short: youtube.Short | None) -> None:
        """Play the short's rendered file as it is: that is what goes to YouTube."""
        self._released = False
        self.preview_stack.setCurrentWidget(self.player)
        if short is None:
            self.player.clear("Pick a video")
            return
        file = self.videos.file(short)
        if file is not None and file.is_file():
            if file not in self._fps:
                try:
                    self._fps[file] = video_io.probe(file).fps or 30.0
                except Exception:  # noqa: BLE001 -- only the frame step needs it
                    self._fps[file] = 30.0
            self.player.show_file(file, self._fps[file], play=False)
        elif short.uploaded and not short.removed:
            self.player.clear()
            self.preview_stack.setCurrentWidget(self.online)
            # a file of this app's own is always a reel, also one deleted since
            self.online.show_video(short.video_id, short.thumbnail,
                                   short.vertical or bool(short.rendered_as or short.file))
        elif short.uploaded:
            self.player.clear("Removed from your channel")
        else:
            self.player.clear(f"{file.name if file else 'The video'}\nnot found: renamed or moved?\nLocate video…")

    # -- the properties: edited freely, kept with Save, dropped with Discard

    def _draft(self) -> tuple[str, str, str]:
        return (self.title_edit.text(), self.description_edit.toPlainText(),
                f"{self.day_edit.date().toString('yyyy-MM-dd')}T{self.hour_edit.time().toString('HH:mm')}")

    def _stored(self, short: youtube.Short) -> tuple[str, str, str]:
        return short.title, short.description, self._stored_when(short).strftime("%Y-%m-%dT%H:%M")

    def _dirty(self) -> bool:
        short = self._short(self._shown_row)
        return short is not None and not short.uploaded and self._draft() != self._stored(short)

    def _refresh_props(self) -> None:
        dirty = self._dirty() and not self.runner.busy()
        self.save_button.setEnabled(dirty)
        self.discard_button.setEnabled(dirty)

    def _props_edited(self, *_ignored) -> None:
        if self._filling:
            return
        self._count_title()
        self._refresh_props()

    def _save_props(self) -> bool:
        short = self._short(self._shown_row)
        if short is None or short.uploaded:
            return True
        short.title, short.description, short.publish_at = self._draft()
        self._show_short(self._shown_row)
        self._refresh_props()
        self._refresh_go()
        if not self._save():
            return False
        self.status.setText("Saved.")
        return True

    def _discard_props(self) -> None:
        self._row_changed(self._shown_row)
        self.status.setText("Changes discarded.")

    def _settle_draft(self, row: int) -> bool:
        """Before the editor leaves short `row` (or an upload starts): offer to keep unsaved changes.
        False when the user cancelled."""
        if row != self._shown_row or not self._dirty():
            return True
        answer = QMessageBox.question(
            self, APP_NAME, "This short has changes that are not saved.",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save)
        if answer == QMessageBox.StandardButton.Cancel:
            return False
        if answer == QMessageBox.StandardButton.Save:
            return self._save_props()
        self._row_changed(self._shown_row)               # Discard: the editor shows what is stored again
        return True

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != FIRST:
            return
        short = self._short(item.row())
        if short is not None and not short.uploaded:
            short.skip = item.checkState() != Qt.CheckState.Checked
            self._save()
        self._refresh_go()

    def _problems(self, short: youtube.Short) -> list[str]:
        d = self.defaults_for(short)
        return youtube.problems(short, self.videos.file(short), d.tags,
                                prefix=d.title_prefix, upper=d.title_uppercase, pattern=d.title_pattern)

    def _count_title(self) -> None:
        """The counter is the title with its prefix (what must fit); the line under it is what is posted."""
        short, title = self._short(self._shown_row), self.title_edit.text()
        d = self.defaults_for(short)
        posted = short is not None and short.uploaded            # already as it is on YouTube
        if posted or not title.strip():
            n = youtube.title_length(title.strip())
        else:
            n = youtube.title_length(youtube.full_title(title, d.title_prefix, [], d.title_uppercase, d.title_pattern))
        self.title_count.setText(f"{n}/{youtube.TITLE_MAX}")
        self.title_count.setStyleSheet(f"color: {theme.DANGER_HOVER};" if n > youtube.TITLE_MAX else "")
        self.posted_label.setText("" if posted or not title.strip() else youtube.full_title(
            title, d.title_prefix, d.tags, d.title_uppercase, d.title_pattern))
        self.studio_button.setToolTip(f"Set the game title ({d.game_title or 'in Gaming'}) there: "
                                      "YouTube's API cannot")

    def _locate(self) -> None:
        row = self.table.currentRow()
        short = self._short(row)
        if short is None:
            return
        file = self.videos.file(short)
        chosen, _ = QFileDialog.getOpenFileName(
            self, f"Where is {file.name if file else 'the video'}?", str(file.parent if file else Path.home()),
            "Videos (*.mp4 *.mov *.m4v);;All files (*)")
        if chosen:
            self.videos.relink(short, Path(chosen))
            self._show_short(row)
            self._row_changed(row)
            self._refresh_go()
            self._save()

    def _remove(self) -> None:
        short = self._short(self._shown_row)
        if short is None or short.uploaded:
            return
        answer = QMessageBox.question(
            self, APP_NAME, f"Remove “{short.title or short.key}” from the list?\nIts video file is kept.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._save(drop=frozenset({short.key}))
        self._shown_row = -1                    # its unsaved edits go with it
        self._fill()

    def _save(self, drop: frozenset[str] = frozenset()) -> bool:
        """Write the list (merged with the file on disk); False, with the reason shown, when it fails."""
        try:
            self.videos.save(drop, keep_cuts=True)
        except OSError as error:
            self.status.setText(f"⚠ Could not save {self.videos.path.name}: {error}")
            return False
        return True

    def _open_studio(self) -> None:
        short = self._short(self.table.currentRow())
        if short and short.video_id:
            QDesktopServices.openUrl(QUrl(youtube.studio_url(short.video_id)))

    def _open_folder(self) -> None:
        short = self._short(self.table.currentRow())
        file = self.videos.file(short) if short else None
        folder = file.parent if file and file.parent.is_dir() else library.videos_dir()
        if folder.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # -- upload

    def _ticked(self) -> list[int]:
        return [r for r in range(self.table.rowCount())
                if self.table.item(r, FIRST).checkState() == Qt.CheckState.Checked]

    def _to_upload(self) -> list[int]:
        return [r for r in self._ticked() if not self.rows[r].uploaded]

    def _refresh_go(self) -> None:
        n = len(self._to_upload())
        self.go_button.setText(f"Upload {n} short{'s' if n != 1 else ''}" if n else "Upload")
        self.go_button.setEnabled(n > 0 and not self.runner.busy() and not self.sync_runner.busy())

    def _upload(self) -> None:
        rows = self._to_upload()
        if not rows or self.sync_runner.busy():
            return
        if not self._settle_draft(self._shown_row):      # what the editor shows is what goes up
            return
        blocked = []
        for row in rows:
            short = self.rows[row]
            found = self._problems(short)
            if found:
                blocked.append(f"{row + 1}. {short.title or short.file}: {', '.join(found)}")
        if blocked:
            QMessageBox.warning(self, APP_NAME, "Fix these first:\n\n" + "\n".join(blocked))
            return
        clashes = self._clashes(rows)
        if clashes:
            answer = QMessageBox.question(
                self, APP_NAME, "These would go public on the same day as another video:\n\n"
                + "\n".join(clashes) + "\n\nUpload anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return

        items = []
        for row in rows:
            short = self.rows[row]
            defaults = self.defaults_for(short)
            items.append((row, self.videos.file(short), youtube.body(short, defaults, defaults.tags), short.title))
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
        title = short.title
        short.video_id = video.get("id")
        short.uploaded_at = datetime.now().isoformat(timespec="seconds")
        short.published_at = (video.get("status") or {}).get("publishAt") or youtube.utc(short.when())
        short.privacy, short.channel = "private", self.videos.channel
        short.title = (video.get("snippet") or {}).get("title") or title
        if not self._save():
            # Posted but not written down: stop before more go up, and say which one it was.
            self.runner.stop()
            QMessageBox.critical(self, APP_NAME, f"“{title}” is on YouTube (id {short.video_id}) but "
                                 f"{self.videos.path.name} could not be saved, so the upload was stopped.\n\n"
                                 "Close whatever holds the file and press Upload again only after checking "
                                 "Studio, or it may be posted twice.")
        self._filling = True                    # no tick any more
        tick = self.table.item(row, FIRST)
        tick.setData(Qt.ItemDataRole.CheckStateRole, None)
        tick.setFlags(tick.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
        self._filling = False
        self._show_short(row)
        if row == self.table.currentRow():
            self._row_changed(row)

    def _all_uploaded(self, count: int) -> None:
        titles = sorted({self.defaults_for(self.rows[r]).game_title for r in self._uploading} - {""})
        game = f" Set the game title ({', '.join(titles)}) in Studio." if titles else ""
        self.bar.setValue(self.bar.maximum())
        self.status.setText(f"✅ {count} short{'s' if count != 1 else ''} uploaded and scheduled.{game}")
        self.status.setToolTip("Each one goes public on its date. Open in Studio (select it in the list) "
                               "to set the game title.")
        self._set_uploading(False)
        self.reload()

    def _upload_failed(self, error: str) -> None:
        done = sum(1 for r in self._uploading if self.rows[r].uploaded)
        self._set_uploading(False)
        self.reload()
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
        done = sum(1 for r in self._uploading if self.rows[r].uploaded)
        self.status.setText(f"Cancelled. {done} short{'s' if done != 1 else ''} went up before the cancel.")
        self.bar.setValue(0)
        self._set_uploading(False)
        self.reload()

    def _cancel(self) -> None:
        self.cancel_button.setEnabled(False)
        self.status.setText("Stopping after this piece…")
        self.runner.stop()

    def _set_uploading(self, on: bool) -> None:
        self.cancel_button.setVisible(on)
        self.cancel_button.setEnabled(on)
        self.go_button.setVisible(not on)
        for widget in (self.table, self.locate_button):
            widget.setEnabled(not on)
        self._gate_refresh()
        self._show_account()
        self._refresh_go()
        self._row_changed(self.table.currentRow())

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

    def busy(self) -> bool:
        return self.runner.busy() or self.account_runner.busy() or self.sync_runner.busy()

    def stop_for_close(self) -> None:
        # Stop, then let the piece on the wire end (seconds: pieces are small) rather than kill the
        # thread mid-request, and record a short that finished meanwhile: its `uploaded` signal is
        # still queued, and dropping it would post that short again next time.
        self.runner.stop()
        self.account_runner.stop()
        self.sync_runner.stop()
        self.runner.wait(130_000)
        self.account_runner.wait(5_000)
        self.sync_runner.wait(35_000)
        QCoreApplication.sendPostedEvents(self)
        self.runner.stop_for_close()
        self.account_runner.stop_for_close()
        self.sync_runner.stop_for_close()
        self.player.clear()

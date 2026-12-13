"""Channel > Report: how the channel's videos are doing (the work itself is in channel.py).

Nothing is read until Refresh is pressed. It needs no recording, only the YouTube sign-in.
"""

from __future__ import annotations

from datetime import date
from html import escape

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from . import ai_coach, channel, coach, history, library, theme, video_io, youtube
from .steps import JobRunner, Prefs, Step, _elastic, _primary

# (heading, what it shows, the text of a number, tooltip); the three to improve are marked ★
COLUMNS = (
    ("Title", lambda v: v.title, str, "Double-click a video to open it in Studio"),
    ("Published", lambda v: v.published, str, ""),
    ("Views", lambda v: v.views, lambda n: f"{n:,}", "Every start or replay"),
    ("★ Stayed", lambda v: v.stayed, lambda n: f"{n:.0f}%",
     "Engaged views ÷ views. A rough stand-in for Studio's “Stayed to watch”, which the API does not give"),
    ("★ Avg viewed", lambda v: v.percent, lambda n: f"{n:.0f}%", "Average percentage viewed (over 100% = replays)"),
    ("★ Likes /1k", lambda v: v.likes_per_1000, lambda n: f"{n:.1f}", "Likes per 1,000 engaged views"),
    ("★ Subs /1k", lambda v: v.subscribers_per_1000, lambda n: f"{n:.2f}",
     "Subscribers gained per 1,000 engaged views"),
    ("Hours", lambda v: v.minutes / 60, lambda n: f"{n:,.1f}", "Watch time"),
    ("Coach", lambda v: "", str, "Compared with your own typical Short"),
)
VIEWS = 2
COACH = len(COLUMNS) - 1
# (heading, value) of the figures above the table
TILES = (
    ("Views", lambda s: f"{s.views:,}"),
    ("★ Stayed (approx.)", lambda s: f"{s.stayed:.0f}%"),
    ("★ Avg viewed", lambda s: f"{s.percent:.0f}%"),
    ("★ Likes /1k", lambda s: f"{s.likes_per_1000:.1f}"),
    ("★ Subs /1k", lambda s: f"{s.subscribers_per_1000:.2f}"),
    ("Watch hours", lambda s: f"{s.minutes / 60:,.1f}"),
    ("Subs gained", lambda s: f"{s.subscribers:,}"),
)


class _Cell(QTableWidgetItem):
    """Sorts by the value, not by its text."""

    def __init__(self, value, text: str) -> None:
        super().__init__(text)
        self.value = value

    def __lt__(self, other) -> bool:
        return self.value < other.value


class ChannelTab(Step):
    settings_requested = Signal()       # the account lives in Settings

    def __init__(self, prefs: Prefs) -> None:
        super().__init__()
        self.prefs = prefs
        prefs.register("youtube/report_days", 28, int)
        self.report: channel.Report | None = None
        self.runner = JobRunner(self)
        self.runner.message.connect(lambda line: self.status.setText(line))

        self.ai_runner = JobRunner(self)            # apart: the numbers show while the AI is still thinking
        self.ai_runner.message.connect(lambda line: self.ai_label.setText(escape(line)))
        self._ai_for: channel.Report | None = None  # the report the running AI job is about

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        header = theme.page_header("Report")
        layout.addWidget(header)
        top = header.row                              # the controls sit beside the title
        self.days_combo = QComboBox()
        for days in (7, 28, 90):
            self.days_combo.addItem(f"Last {days} days", days)
        self.days_combo.setCurrentIndex(max(self.days_combo.findData(prefs.get("youtube/report_days")), 0))
        self.days_combo.currentIndexChanged.connect(self._days_changed)
        top.addWidget(self.days_combo)
        self.shorts_check = QCheckBox("Shorts only")
        self.shorts_check.toggled.connect(lambda _on: self._show())
        top.addWidget(self.shorts_check)
        settings_button = QPushButton("Settings…")
        settings_button.setIcon(theme.icon("fa6s.gear"))
        settings_button.setToolTip("The YouTube account: Settings")
        settings_button.clicked.connect(self.settings_requested.emit)
        top.addWidget(settings_button)
        self.export_button = QPushButton("Export CSV…")
        self.export_button.setIcon(theme.icon("fa6s.file-export"))
        self.export_button.clicked.connect(self._export)
        top.addWidget(self.export_button)
        self.refresh_button = _primary("Refresh")
        self.refresh_button.clicked.connect(self.refresh)
        top.addWidget(self.refresh_button)

        tiles = QHBoxLayout()
        self.figures: list[QLabel] = []
        for heading, _value in TILES:
            frame = theme.Card()
            box = frame.body
            box.setContentsMargins(10, 8, 10, 8)      # seven side by side must fit the narrowest window
            box.setSpacing(2)
            name = theme.muted(_elastic(QLabel(heading)))
            name.setWordWrap(True)
            name.setAlignment(Qt.AlignmentFlag.AlignTop)
            box.addWidget(name, 1)
            figure = QLabel("—")
            font = figure.font()
            font.setPixelSize(20)
            font.setBold(True)
            figure.setFont(font)
            box.addWidget(figure)
            self.figures.append(figure)
            tiles.addWidget(frame, 1)
        layout.addLayout(tiles)

        # -- the coach: what to work on, and the Shorts that show it best and worst
        self.coach_panel = theme.Card()
        self.coach_panel.setStyleSheet(f"QFrame#card {{ border: 1px solid {theme.SUCCESS}; }}")    # green: the advice
        coach_box = self.coach_panel.body
        coach_row = QHBoxLayout()
        coach_box.addLayout(coach_row)
        self.ai_label = QLabel()
        _elastic(self.ai_label)
        self.ai_label.setWordWrap(True)
        self.ai_label.setTextFormat(Qt.TextFormat.RichText)
        self.ai_label.setVisible(False)
        coach_box.addWidget(self.ai_label)
        self.focus_label, self.best_label, self.worst_label = QLabel(), QLabel(), QLabel()
        for label, stretch in ((self.focus_label, 2), (self.best_label, 1), (self.worst_label, 1)):
            _elastic(label)
            label.setWordWrap(True)
            label.setAlignment(Qt.AlignmentFlag.AlignTop)
            label.setTextFormat(Qt.TextFormat.RichText)
            coach_row.addWidget(label, stretch)
        for label in (self.best_label, self.worst_label):
            label.linkActivated.connect(lambda link: QDesktopServices.openUrl(QUrl(link)))
        layout.addWidget(self.coach_panel)

        self.table = QTableWidget(0, len(COLUMNS))
        # two-line headings where it saves width: the titles need the room
        self.table.setHorizontalHeaderLabels([c[0].replace(" /", "\n/").replace(" viewed", "\nviewed") for c in COLUMNS])
        for column, (*_, tip) in enumerate(COLUMNS):
            self.table.horizontalHeaderItem(column).setToolTip(tip)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setSortingEnabled(True)
        self.table.sortItems(VIEWS, Qt.SortOrder.DescendingOrder)
        self.table.cellDoubleClicked.connect(self._open_studio)
        layout.addWidget(self.table, 1)

        self.status = _elastic(QLabel("Press Refresh to read your channel's numbers."))
        layout.addWidget(self.status)
        self._show()
        self._restore()

    def _days_changed(self, _index: int) -> None:
        self.prefs.set("youtube/report_days", self.days_combo.currentData())
        if self.report is not None:
            self.refresh()

    def refresh(self) -> None:
        if self.runner.busy():
            return
        days = self.days_combo.currentData()
        cancel = video_io.Canceller()

        def job(log, _progress):
            return channel.fetch(youtube.credentials(), days, log, lambda: cancel.cancelled)

        self.runner.start(job, cancel, self._fetched, self._failed)
        self._busy(True)

    def _fetched(self, report: channel.Report) -> None:
        channel.save_report(report)
        self.show_report(report)
        self.ask_ai()

    # -- the AI's suggestion, under the rules' focus

    def _restore(self) -> None:
        """The numbers and AI suggestion of last time; nothing is read from YouTube or the model."""
        report = channel.load_report()
        if report is None:
            return
        self.show_report(report)
        suggestion = ai_coach.last()
        if suggestion is not None and coach.advise(report).metric:
            self._ai_for = report
            self._ai_done(suggestion)

    def ask_ai(self) -> None:
        report = self.report
        if report is None or not coach.advise(report).metric:
            self.ai_label.setVisible(False)
            return
        self.ai_label.setVisible(True)
        self.ai_label.setText("The AI will look at your openings…")
        if self.ai_runner.busy():
            self.ai_runner.stop()              # about older numbers: it starts again when it has ended
            return
        cancel, folders = video_io.Canceller(), library.reel_folders()
        self._ai_for = report

        def job(log, _progress):
            return ai_coach.suggest(report, folders, cancel, log)

        self.ai_runner.start(job, cancel, self._ai_done, self._ai_failed, self._ai_cancelled)

    def _ai_done(self, suggestion: ai_coach.Suggestion) -> None:
        if self._ai_for is not self.report:
            self.ask_ai()
            return
        used = "; ".join(suggestion.videos)
        still = (f"<b>The AI saw no action</b> in the opening of {suggestion.still} of {suggestion.seen} Shorts.<br>"
                 if suggestion.still else "")
        self.ai_label.setText(
            f"<b>AI suggestion</b><br>{still}"
            f"<b>What differs:</b> {escape(suggestion.observation)}<br>"
            f"<b>Try next:</b> {escape(suggestion.experiment)}<br>"
            f"<small>Compared {suggestion.compared} Shorts, saw {suggestion.seen} openings"
            + (f" · relied on: {escape(used)}" if used else "") + "</small>")
        self.ai_label.setVisible(True)

    def _ai_failed(self, error: str) -> None:
        if self._ai_for is not self.report:
            self.ask_ai()
            return
        self.ai_label.setText(f"<small>No AI suggestion: {escape(error)}.</small>")

    def _ai_cancelled(self) -> None:
        if self._ai_for is not self.report:
            self.ask_ai()

    def _busy(self, on: bool) -> None:
        for widget in (self.refresh_button, self.days_combo):
            widget.setEnabled(not on)
        self.export_button.setEnabled(not on and bool(self._videos()))

    def show_report(self, report: channel.Report) -> None:
        self.report = report
        self._show()
        self._busy(False)

    def _failed(self, error: str) -> None:
        self.ai_runner.stop()
        self.ai_label.setVisible(False)
        self.report = None              # not the numbers of another period under this one's name
        self._show()
        self._busy(False)
        self.status.setText(f"⚠ {error}")
        self.status.setToolTip(error)

    def _videos(self) -> list[channel.Video]:
        if self.report is None:
            return []
        return [v for v in self.report.videos if v.short or not self.shorts_check.isChecked()]

    def _show(self) -> None:
        videos = self._videos()
        made = history.load()
        advice = coach.advise(self.report, made) if self.report is not None else None
        self._show_coach(advice, made)
        notes = advice.notes if advice else {}
        self.export_button.setEnabled(bool(videos) and not self.runner.busy())
        self.table.setSortingEnabled(False)          # or rows move while they are being filled
        self.table.setRowCount(len(videos))
        for row, video in enumerate(videos):
            for column, (_heading, value, text, _tip) in enumerate(COLUMNS):
                item = _Cell(value(video), text(value(video)))
                if column == COACH:
                    said = ", ".join(notes.get(video.video_id, []))
                    item = _Cell(said, said)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, video.video_id)
                    item.setToolTip(video.title)
                self.table.setItem(row, column, item)
        self.table.setSortingEnabled(True)
        if self.report is None:
            for figure in self.figures:
                figure.setText("—")
            return
        totals = self.report.shorts if self.shorts_check.isChecked() else self.report.totals
        for figure, (_heading, value) in zip(self.figures, TILES):
            figure.setText(value(totals))
        start, end = (f"{d:%d %b}" for d in (self.report.start, self.report.end))
        self.status.setText(f"{start} – {end} · {len(videos)} videos · YouTube's numbers run 2–3 days behind.")
        self.status.setToolTip(self.status.text())

    def _show_coach(self, advice: coach.Advice | None, made: dict) -> None:
        self.coach_panel.setVisible(advice is not None)
        if advice is None:
            return
        also = f"<br><br><b>Also:</b> {escape(advice.also)}" if advice.also else ""
        self.focus_label.setText(f"<b>Focus now: {escape(advice.headline)}</b><br>{escape(advice.detail)}{also}")
        game = f" · {escape(advice.game)}" if advice.game else ""
        for label, heading, videos in ((self.best_label, "Best", advice.best),
                                       (self.worst_label, "Weakest", advice.worst)):
            label.setVisible(bool(videos))
            lines = [f"<b>{heading}: {coach.NAMES.get(advice.metric, '')}{game}</b>"]
            for video in videos:
                title = video.title if len(video.title) <= 40 else video.title[:39] + "…"
                how = history.describe(made.get(video.video_id))
                lines.append(f"{coach.shown(advice.metric, getattr(video, advice.metric))} · "
                             f'<a href="{youtube.studio_url(video.video_id)}">{escape(title)}</a>'
                             + (f"<br><small>{escape(how)}</small>" if how else ""))
            label.setText("<br>".join(lines))

    def _open_studio(self, row: int, _column: int) -> None:
        video_id = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        QDesktopServices.openUrl(QUrl(youtube.studio_url(video_id)))

    def _export(self) -> None:
        name = f"channel_{date.today():%Y-%m-%d}_{self.days_combo.currentData()}days.csv"
        chosen, _ = QFileDialog.getSaveFileName(self, "Export the videos", name, "CSV (*.csv)")
        if not chosen:
            return
        try:
            channel.write_csv(chosen, self._videos())
        except OSError as error:
            self.status.setText(f"⚠ Could not write the file: {error}")
            return
        self.status.setText(f"Saved {chosen}")

    # -- Step

    def busy(self) -> bool:
        return self.runner.busy() or self.ai_runner.busy()

    def stop_for_close(self) -> None:
        self.runner.stop_for_close()
        self.ai_runner.stop_for_close()

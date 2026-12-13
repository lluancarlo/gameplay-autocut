"""Channel > Report: how the channel's videos are doing (the work itself is in channel.py).

Nothing is read until Refresh is pressed, or a video is selected to see where its viewers leave.
It needs no recording, only the YouTube sign-in.
"""

from __future__ import annotations

from datetime import date
from html import escape

from PySide6.QtCore import QPointF, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QPushButton, QTableWidget, QTableWidgetItem, QToolTip, QVBoxLayout, QWidget,
)

from . import ai_coach, channel, coach, retention, theme, video_io, youtube
from .cooldown import Cooldown
from .steps import JobRunner, Prefs, Step, _elastic, _primary

# (heading, what it shows, the text of a number, tooltip); the three to improve are marked ★
COLUMNS = (
    ("Title", lambda v: v.title, str, "Double-click a video to open it in Studio"),
    ("Published", lambda v: v.published_at or v.published, str, ""),
    ("Views", lambda v: v.views, lambda n: f"{n:,}", "Every start or replay"),
    ("★ Stayed", lambda v: v.stayed, lambda n: f"{n:.0f}%",
     "Engaged views ÷ views. A rough stand-in for Studio's “Stayed to watch”, which the API does not give"),
    ("★ Avg viewed", lambda v: v.percent, lambda n: f"{n:.0f}%", "Average percentage viewed (over 100% = replays)"),
    ("★ Likes /1k", lambda v: v.likes_per_1000, lambda n: f"{n:.1f}", "Likes per 1,000 engaged views"),
    ("★ Subs /1k", lambda v: v.subscribers_per_1000, lambda n: f"{n:.2f}",
     "Subscribers gained per 1,000 engaged views"),
    ("Avg time", lambda v: v.duration, lambda n: f"{n:.0f} s", "Average view duration"),
    ("Shares", lambda v: v.shares, lambda n: f"{n:,}", ""),
    ("Comments", lambda v: v.comments, lambda n: f"{n:,}", ""),
    ("Subs lost", lambda v: v.lost, lambda n: f"{n:,}", "Unsubscribed from this video's page"),
    ("Hours", lambda v: v.minutes / 60, lambda n: f"{n:,.1f}", "Watch time"),
    ("Coach", lambda v: "", str, "Compared with your own typical Short"),
)
PUBLISHED = 1
EXTRA = tuple(i for i, c in enumerate(COLUMNS) if c[0] in ("Avg time", "Shares", "Comments", "Subs lost"))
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


KINDS = (("All videos", ""), ("Shorts", "short"), ("Long videos", "long"))
SOURCES = {"SHORTS": "Shorts feed", "SUBSCRIBER": "Home and subscriptions", "YT_SEARCH": "Search",
           "YT_CHANNEL": "Channel pages", "EXT_URL": "Other sites", "RELATED_VIDEO": "Suggested videos",
           "NO_LINK_OTHER": "Direct or unknown", "PLAYLIST": "Playlists", "NOTIFICATION": "Notifications"}


class RetentionChart(QWidget):
    """The share still watching along the video (and, dashed, against videos of similar length), the
    steepest fall marked. A click asks for that second."""

    clicked = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.curve: retention.Retention | None = None
        self.length = 0.0
        self.drop: float | None = None          # its second
        self.setMinimumHeight(130)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_curve(self, curve: retention.Retention | None, length: float) -> None:
        found = retention.summary(curve, length)
        self.curve = curve if found is not None else None
        self.length, self.drop = length, found.drop_second if found else None
        self.setVisible(self.curve is not None)
        self.update()

    def _plot(self) -> QRectF:
        return QRectF(40, 8, max(self.width() - 68, 1), max(self.height() - 28, 1))

    def second_at(self, x: float) -> float:
        plot = self._plot()
        return min(max((x - plot.left()) / plot.width(), 0.0), 1.0) * self.length

    def paintEvent(self, _event) -> None:
        if self.curve is None:
            return
        plot, curve = self._plot(), self.curve
        top = max(1.0, max(curve.watching))

        def at(share: float, value: float) -> QPointF:
            return QPointF(plot.left() + share * plot.width(), plot.bottom() - value / top * plot.height())

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for value in (0.0, 0.5, 1.0):
            painter.setPen(QPen(QColor(theme.BORDER_SOFT), 1))
            painter.drawLine(at(0, value), at(1, value))
            painter.setPen(QColor(theme.MUTED))
            painter.drawText(QRectF(0, at(0, value).y() - 8, 36, 16),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{value:.0%}")
        for share in (0.0, 0.25, 0.5, 0.75, 1.0):
            x = at(share, 0).x()
            painter.drawText(QRectF(x - 25, plot.bottom() + 3, 50, 16), Qt.AlignmentFlag.AlignHCenter,
                             f"{share * self.length:.0f} s")
        if len(curve.relative) == len(curve.times):
            painter.setPen(QPen(QColor(theme.MUTED), 1, Qt.PenStyle.DashLine))
            painter.drawPolyline(QPolygonF([at(t, v) for t, v in zip(curve.times, curve.relative)]))
        painter.setPen(QPen(QColor(theme.ACCENT_HOVER), 2))
        painter.drawPolyline(QPolygonF([at(t, v) for t, v in zip(curve.times, curve.watching)]))
        if self.drop is not None and self.length:
            x = at(self.drop / self.length, 0).x()
            painter.setPen(QPen(QColor(theme.DANGER_HOVER), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))

    def mouseMoveEvent(self, event) -> None:
        if self.curve is None:
            return
        second = self.second_at(event.position().x())
        share = second / self.length
        index = min(range(len(self.curve.times)), key=lambda i: abs(self.curve.times[i] - share))
        QToolTip.showText(event.globalPosition().toPoint(),
                          f"{second:.0f} s: {self.curve.watching[index]:.0%} watching. Click to watch from here", self)

    def mousePressEvent(self, event) -> None:
        if self.curve is not None and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(int(self.second_at(event.position().x())))


def curve_text(curve: retention.Retention, length: float) -> str:
    """What is written under the chart: the curve in words, then where the views came from."""
    lines = []
    found = retention.summary(curve, length)
    if found is None:
        lines.append(f"YouTube did not answer: {curve.problem}" if curve.problem else
                     "YouTube has no retention curve for this video (too few views, or too new).")
    else:
        said = [f"At 2 s: {found.at_2s:.0%}", f"at the end: {found.at_end:.0%}"]
        if found.drop_second is not None:
            said.append(f"biggest drop: {found.drop:.0%} from {found.drop_second:.0f} s (red line)")
        if found.replay_second is not None:
            said.append(f"replayed around {found.replay_second:.0f} s")
        if found.relative is not None:
            said.append("dashed: against videos of similar length")
        lines.append(" · ".join(said))
    total = sum(curve.sources.values())
    if total:
        top = sorted(curve.sources.items(), key=lambda s: s[1], reverse=True)[:3]
        lines.append("From: " + ", ".join(f"{SOURCES.get(k, k.replace('_', ' ').capitalize())} {v / total:.0%}"
                                          for k, v in top if v))
    viewers = [f"{name} {curve.viewers[key][0]:,.0f} views, {curve.viewers[key][1]:.0f}% watched"
               for key, name in (("SUBSCRIBED", "Subscribers:"), ("UNSUBSCRIBED", "Others:"))
               if key in curve.viewers]
    if viewers:
        lines.append(" · ".join(viewers))
    return "\n".join(lines)


def _read_curves(creds, report: channel.Report, log, cancel: video_io.Canceller) -> None:
    """The retention of the Shorts the coach compares. The report stands without it."""
    advice = coach.advise(report)
    if not advice.metric:
        return
    better, weaker = ai_coach.pick(advice.pool, advice.metric)
    log("Reading where viewers leave…")
    try:
        get = youtube.api_get(creds, lambda: cancel.cancelled)
        for video in better + weaker:
            retention.read(get, video)
    except (youtube.NotConnected, youtube.UploadError, youtube.QuotaExceeded) as error:
        log(f"No retention this time: {error}")


class ChannelTab(Step):
    def __init__(self, prefs: Prefs, cooldown: Cooldown | None = None) -> None:
        super().__init__()
        self.prefs = prefs
        prefs.register("youtube/report_days", 28, int)
        self.report: channel.Report | None = None
        self.runner = JobRunner(self)
        self.runner.message.connect(lambda line: self.status.setText(line))
        self.cooldown = cooldown or Cooldown(self)
        self.cooldown.changed.connect(self._gate_refresh)

        self.ai_runner = JobRunner(self)            # apart: the numbers show while the AI is still thinking
        self.ai_runner.message.connect(lambda line: self.ai_label.setText(escape(line)))
        self._ai_for: channel.Report | None = None  # the report the running AI job is about
        self.detail_runner = JobRunner(self)        # one video's retention
        self._selected = ""                          # the video whose retention is shown

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        header = theme.page_header("Report")
        layout.addWidget(header)
        top = header.row                              # the controls sit beside the title
        self.days_combo = QComboBox()
        for days in (7, 28, 90):
            self.days_combo.addItem(f"Last {days} days", days)
        self.days_combo.addItem("All time", 0)
        self.days_combo.setCurrentIndex(max(self.days_combo.findData(prefs.get("youtube/report_days")), 0))
        self.days_combo.currentIndexChanged.connect(self._days_changed)
        top.addWidget(self.days_combo)
        self.kind_combo = QComboBox()
        for name, kind in KINDS:
            self.kind_combo.addItem(name, kind)
        self.kind_combo.currentIndexChanged.connect(lambda _i: self._show())
        top.addWidget(self.kind_combo)
        self.export_button = QPushButton("Export CSV…")
        self.export_button.setIcon(theme.icon("fa6s.file-export"))
        self.export_button.clicked.connect(self._export)
        top.addWidget(self.export_button)
        self.refresh_button = _primary("Refresh")
        self.refresh_button.clicked.connect(self._refresh_clicked)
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
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)   # the many numbers may scroll
        self.table.setColumnWidth(0, 260)
        header.setStretchLastSection(True)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.setSortingEnabled(True)
        self.table.sortItems(PUBLISHED, Qt.SortOrder.DescendingOrder)
        self.table.cellDoubleClicked.connect(self._open_studio)
        layout.addWidget(self.table, 1)

        # -- the video selected: where its viewers leave
        self.detail = theme.Card()
        box = self.detail.body
        head = QHBoxLayout()
        self.detail_title = _elastic(QLabel())
        head.addWidget(self.detail_title, 1)
        watch = QPushButton("Watch")
        watch.clicked.connect(lambda: self._watch(0))
        head.addWidget(watch)
        close = QPushButton("Close")
        close.clicked.connect(self.table.clearSelection)
        head.addWidget(close)
        box.addLayout(head)
        self.chart = RetentionChart()
        self.chart.clicked.connect(self._watch)
        box.addWidget(self.chart)
        self.detail_label = theme.muted(QLabel())
        _elastic(self.detail_label)
        self.detail_label.setWordWrap(True)
        self.detail_label.setTextFormat(Qt.TextFormat.PlainText)
        # Room for its four lines: a wrapping label is otherwise squeezed under the chart.
        self.detail_label.setMinimumHeight(5 * self.detail_label.fontMetrics().lineSpacing())
        box.addWidget(self.detail_label)
        self.detail.setVisible(False)
        layout.addWidget(self.detail)

        self.status = _elastic(QLabel("Press Refresh to read your channel's numbers."))
        layout.addWidget(self.status)
        self._show()
        self._restore()
        self._gate_refresh()

    def _days_changed(self, _index: int) -> None:
        self.prefs.set("youtube/report_days", self.days_combo.currentData())
        if self.report is not None:
            self._refresh_clicked()          # a read like any other

    def _refresh_clicked(self) -> None:
        self.cooldown.start()
        self.refresh()

    def refresh(self) -> None:
        if self.runner.busy():
            return
        days = self.days_combo.currentData()
        cancel = video_io.Canceller()

        def job(log, _progress):
            creds = youtube.credentials()
            report = channel.fetch(creds, days, log, lambda: cancel.cancelled)
            _read_curves(creds, report, log, cancel)
            return report

        self.runner.start(job, cancel, self._fetched, self._failed)
        self._busy()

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
        self.ai_label.setText("The AI is comparing your Shorts…")
        if self.ai_runner.busy():
            self.ai_runner.stop()              # about older numbers: it starts again when it has ended
            return
        cancel = video_io.Canceller()
        self._ai_for = report

        def job(log, _progress):
            return ai_coach.suggest(report, cancel, log)

        self.ai_runner.start(job, cancel, self._ai_done, self._ai_failed, self._ai_cancelled)

    def _ai_done(self, suggestion: ai_coach.Suggestion) -> None:
        if self._ai_for is not self.report:
            self.ask_ai()
            return
        used = "; ".join(suggestion.videos)
        self.ai_label.setText(
            f"<b>AI suggestion</b><br>"
            f"<b>What differs:</b> {escape(suggestion.observation)}<br>"
            f"<b>Try next:</b> {escape(suggestion.experiment)}<br>"
            f"<small>Compared {suggestion.compared} Shorts from YouTube's numbers, "
            f"{suggestion.curves} with a retention curve"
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

    def _gate_refresh(self) -> None:
        """Refresh and the period both read YouTube: closed during a read and the pause after it."""
        free = not self.runner.busy() and not self.cooldown.remaining()
        for widget in (self.refresh_button, self.days_combo):
            widget.setEnabled(free)
        self.refresh_button.setText(self.cooldown.label())

    def _busy(self) -> None:
        self._gate_refresh()
        self.export_button.setEnabled(not self.runner.busy() and bool(self._videos()))

    def show_report(self, report: channel.Report) -> None:
        self.report = report
        self._show()
        self._busy()

    def _failed(self, error: str) -> None:
        self.ai_runner.stop()
        self.ai_label.setVisible(False)
        self.report = None              # not the numbers of another period under this one's name
        self._show()
        self._busy()
        self.status.setText(f"⚠ {error}")
        self.status.setToolTip(error)

    def _videos(self) -> list[channel.Video]:
        if self.report is None:
            return []
        kind = self.kind_combo.currentData()
        return [v for v in self.report.videos if not kind or v.short == (kind == "short")]

    def _show(self) -> None:
        videos = self._videos()
        advice = coach.advise(self.report) if self.report is not None else None
        self._show_coach(advice)
        notes = advice.notes if advice else {}
        self.export_button.setEnabled(bool(videos) and not self.runner.busy())
        for column in EXTRA:
            self.table.setColumnHidden(column, self.report is not None and self.report.basic)
        selected = self._selected
        self.table.blockSignals(True)
        self.table.selectionModel().clear()          # the current row too: Qt would select its neighbor
        self.table.setSortingEnabled(False)          # or rows move while they are being filled
        self.table.setRowCount(len(videos))
        for row, video in enumerate(videos):
            for column, (_heading, value, text, _tip) in enumerate(COLUMNS):
                item = _Cell(value(video), video.published if column == PUBLISHED else text(value(video)))
                if column == COACH:
                    said = ", ".join(notes.get(video.video_id, []))
                    item = _Cell(said, said)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, video.video_id)
                    item.setToolTip(video.title)
                self.table.setItem(row, column, item)
        self.table.setSortingEnabled(True)
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).data(Qt.ItemDataRole.UserRole) == selected:
                self.table.selectRow(row)
        self.table.blockSignals(False)
        self._selection_changed()
        if self.report is None:
            for figure in self.figures:
                figure.setText("—")
            return
        totals = {"": self.report.totals, "short": self.report.shorts,
                  "long": self.report.long or channel.Stats()}[self.kind_combo.currentData()]
        for figure, (_heading, value) in zip(self.figures, TILES):
            figure.setText(value(totals))
        start, end = (f"{d:%d %b}" for d in (self.report.start, self.report.end))
        span = f"All time to {end}" if self.report.all_time else f"{start} – {end}"
        self.status.setText(f"{span} · {len(videos)} videos · YouTube's numbers run 2–3 days behind.")
        self.status.setToolTip(self.status.text())

    def _show_coach(self, advice: coach.Advice | None) -> None:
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
                lines.append(f"{coach.shown(advice.metric, getattr(video, advice.metric))} · "
                             f'<a href="{youtube.studio_url(video.video_id)}">{escape(title)}</a>')
            label.setText("<br>".join(lines))

    # -- one video's retention

    def _video(self, video_id: str) -> channel.Video | None:
        videos = self.report.videos if self.report is not None else []
        return next((v for v in videos if v.video_id == video_id), None)

    def _selection_changed(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        video = self._video(self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)) if rows else None
        self._selected = video.video_id if video else ""
        self.detail.setVisible(video is not None)
        # The narrowest window has room for the advice or for one video's curve, not both.
        self.coach_panel.setVisible(video is None and self.report is not None)
        if video is None:
            return
        self.detail_title.setText(video.title)
        self.detail_title.setToolTip(video.title)
        kept = retention.load().get(video.video_id)
        if kept is not None and kept.fetched == date.today().isoformat():
            self._show_curve(video, kept)
        elif video.privacy in ("private", "unlisted") and not video.views:
            self.chart.set_curve(None, 0)
            self.detail_label.setText("Not public yet: there is nothing to show.")
        else:
            self.chart.set_curve(None, 0)
            self.detail_label.setText("Asking YouTube where viewers leave…")
            self._read_curve(video)

    def _read_curve(self, video: channel.Video) -> None:
        if self.detail_runner.busy():
            return                              # asked again when it ends
        cancel = video_io.Canceller()

        def job(_log, _progress):
            return retention.read(youtube.api_get(youtube.credentials(), lambda: cancel.cancelled), video)

        def done(curve: retention.Retention) -> None:
            if curve.video_id == self._selected:
                self._show_curve(self._video(self._selected), curve)
            elif self._selected:
                self._selection_changed()

        def failed(error: str) -> None:
            if video.video_id == self._selected:
                self.detail_label.setText(f"YouTube did not answer: {error}")
            elif self._selected:
                self._selection_changed()

        self.detail_runner.start(job, cancel, done, failed)

    def _show_curve(self, video: channel.Video, curve: retention.Retention) -> None:
        self.chart.set_curve(curve, video.length)
        self.detail_label.setText(curve_text(curve, video.length))

    def _watch(self, second: int) -> None:
        if self._selected:
            at = f"&t={second}s" if second else ""
            QDesktopServices.openUrl(QUrl(f"https://www.youtube.com/watch?v={self._selected}{at}"))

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
        return self.runner.busy() or self.ai_runner.busy() or self.detail_runner.busy()

    def stop_for_close(self) -> None:
        self.runner.stop_for_close()
        self.ai_runner.stop_for_close()
        self.detail_runner.stop_for_close()

"""Channel > Report: how the channel's videos are doing (the work itself is in channel.py).

Nothing is read until Refresh is pressed, or a video is selected to see where its viewers leave, and
the coach (coach_card.py) runs only when Analyze is pressed. It needs no recording, only the sign-in.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from PySide6.QtCore import QPointF, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QPushButton, QTableWidget, QTableWidgetItem, QToolTip, QVBoxLayout, QWidget,
)

from . import analysis, channel, coach, games, learning, retention, theme, video_io, youtube
from .coach_card import CoachCard, when
from .cooldown import Cooldown
from .steps import JobRunner, Prefs, Step, _elastic, _primary

# (heading, what it shows, the text of a number, tooltip); the three to improve are marked ★
COLUMNS = (
    ("Title", lambda v: v.title, str, "Double-click a video to open it in Studio"),
    ("Coach", lambda v: "", str, "The videos in the coach's report: its best, its weakest and the others"),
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
)
COACH, PUBLISHED = 1, 2
LIVE_COLUMNS = ("Title", "Coach", "Published", "Views", "Comments")     # what a live count can fill
LIVE_TIP = "Live count: Analytics has nothing for this video yet. Its other numbers arrive in 2–3 days."
EXTRA = tuple(i for i, c in enumerate(COLUMNS) if c[0] in ("Avg time", "Shares", "Comments", "Subs lost"))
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
WHOSE = {"": "Channel", "short": "Shorts", "long": "Long videos"}      # what the figures above the table add up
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


def game_name(game_id: str) -> str:
    if game_id == learning.ALL:
        return "All games"
    try:
        return games.get(game_id).name
    except Exception:  # noqa: BLE001 -- a game pack that went away: its id still says which
        return game_id


def learn_from(creds, report: channel.Report, log, cancelled) -> None:
    """Learning judges every short on its whole life, whatever period is on screen: it gets the all-time
    numbers (one more read when the period is not already all time, kept as that period's report too).
    If that read fails, what was learned before stays."""
    try:
        whole = report if report.all_time else channel.fetch(creds, 0, log, cancelled)
        if whole is not report:
            channel.save_report(whole)
        learning.update(whole)
    except Exception:  # noqa: BLE001 -- learning is extra: the report is shown without it
        pass


class LearningCard(theme.Card):
    """What the channel's results taught the analysis (learning.py), one lesson a line with its effect."""

    def __init__(self) -> None:
        super().__init__("What works on your channel")
        self.text = theme.muted(QLabel())
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.TextFormat.PlainText)
        _elastic(self.text)
        self.body.addWidget(self.text)
        self.setToolTip("Learned after each Refresh from your shorts made with this app: what was in the clip "
                        "against how it did. It nudges the next analyses. Switch it off or reset it in Settings.")
        self.refresh()

    def lines(self) -> list[str]:
        state = learning.load()
        lines = [learning.status()]
        if not learning.enabled():
            return lines
        for game, found in (state.get("models") or {}).items():
            lessons = found.get("lessons") or []
            lines.append(f"{game_name(game)} ({found.get('shorts', 0)} shorts):")
            lines += [f"  • {lesson}" for lesson in lessons] or ["  • Nothing stands out yet: no changes."]
        return lines

    def refresh(self) -> None:
        self.text.setText("\n".join(self.lines()))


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
        prefs.register("youtube/report_kind", "short")      # the coach's own: it looks at Shorts
        self.kind_combo.setCurrentIndex(max(self.kind_combo.findData(prefs.get("youtube/report_kind")), 0))
        self.kind_combo.currentIndexChanged.connect(self._kind_changed)
        top.addWidget(self.kind_combo)
        self.game_combo = QComboBox()                    # filled from the report: the games of its videos
        self.game_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.game_combo.setToolTip("The [GAME] tag a title starts with")
        prefs.register("youtube/report_game", coach.ALL)
        self.game_combo.currentIndexChanged.connect(self._game_changed)
        top.addWidget(self.game_combo)
        self.export_button = QPushButton("Export CSV…")
        self.export_button.setIcon(theme.icon("fa6s.file-export"))
        self.export_button.clicked.connect(self._export)
        top.addWidget(self.export_button)
        self.refresh_button = _primary("Refresh")
        self.refresh_button.clicked.connect(self._refresh_clicked)
        top.addWidget(self.refresh_button)

        self.period_label = theme.muted(QLabel())     # whose figures, of which days
        layout.addWidget(self.period_label)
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

        self.card = CoachCard(prefs)
        self.card.asked.connect(self.analyze)
        self.ai_runner.message.connect(self.card.progress)
        layout.addWidget(self.card)

        self.lessons = LearningCard()
        layout.addWidget(self.lessons)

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

        bottom = QHBoxLayout()
        self.status = _elastic(QLabel("Press Refresh to read your channel's numbers."))
        bottom.addWidget(self.status, 1)
        self.legend = QLabel(f'<span style="color:{theme.ANALYZED}">■</span> In this report')
        self.legend.setVisible(False)
        bottom.addWidget(self.legend)
        layout.addLayout(bottom)
        self.card.changed.connect(self._mark)
        self._show()
        self._restore()
        self._gate_refresh()

    def _days_changed(self, _index: int) -> None:
        """Each period keeps what was read of it: shown again without asking YouTube."""
        self.prefs.set("youtube/report_days", self.days_combo.currentData())
        self.report = channel.load_report(self.days_combo.currentData())
        self._selected = ""
        self._show()
        self._busy()
        if self.report is None:
            self.status.setText("Press Refresh to read this period's numbers.")
            self.status.setToolTip("")

    def _game_changed(self, _index: int) -> None:
        if self.game_combo.signalsBlocked():
            return
        self.prefs.set("youtube/report_game", self.game_combo.currentData())
        self._selected = ""
        self._show()

    def _fill_games(self) -> None:
        """All games, then each of the report's, the remembered one picked."""
        games = [coach.ALL] + (coach.games(self.report) if self.report is not None else [])
        if games != [self.game_combo.itemData(i) for i in range(self.game_combo.count())]:
            kept = self.prefs.get("youtube/report_game")
            self.game_combo.blockSignals(True)
            self.game_combo.clear()
            for game in games:
                self.game_combo.addItem("All games" if game == coach.ALL else game or "Untagged", game)
            self.game_combo.setCurrentIndex(games.index(kept) if kept in games else 0)
            self.game_combo.blockSignals(False)

    def _game(self) -> str:
        return self.game_combo.currentData() if self.game_combo.count() else coach.ALL

    def _kind_changed(self, _index: int) -> None:
        self.prefs.set("youtube/report_kind", self.kind_combo.currentData())
        self._selected = ""
        self._show()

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
            learn_from(creds, report, log, lambda: cancel.cancelled)
            return report

        self.runner.start(job, cancel, self._fetched, self._failed)
        self._busy()

    def _fetched(self, report: channel.Report) -> None:
        channel.save_report(report)
        self.lessons.refresh()
        if report.days == self.days_combo.currentData():     # not if the period changed meanwhile
            self.show_report(report)
        else:
            self._busy()

    def _restore(self) -> None:
        """The numbers of last time; nothing is read from YouTube or the model."""
        report = channel.load_report(self.days_combo.currentData())
        if report is not None:
            self.show_report(report)

    # -- the coach

    def analyze(self, count: int) -> None:
        report, game = self.report, self._game()
        if report is None or self.ai_runner.busy():
            return
        cancel = video_io.Canceller()

        def job(log, _progress):
            try:
                get = youtube.api_get(youtube.credentials(), lambda: cancel.cancelled)
            except Exception:  # noqa: BLE001 -- the retention is extra: the report is made without it
                get = None
            return analysis.run(report, game, count, get, cancel, log=log)

        # It saves what it made: the card then shows whatever matches the period and game selected by now.
        self.ai_runner.start(job, cancel, lambda _found: self.card.set_busy(False),
                             lambda error: self.card.set_busy(False, error), lambda: self.card.set_busy(False))
        self.card.set_busy(True)

    def _mark(self) -> None:
        """Colour the rows of the videos in the report on the card, and say their part in it."""
        found = self.card.analysis
        said = {}
        if found is not None and found.metric:
            said = dict.fromkeys(found.videos, "Analyzed")
            said.update(dict.fromkeys(found.best, "Best"))
            said.update(dict.fromkeys(found.weakest, "Weakest"))
        marked = False
        self.table.setSortingEnabled(False)          # or rows move while they are being changed
        for row in range(self.table.rowCount()):
            part = said.get(self.table.item(row, 0).data(Qt.ItemDataRole.UserRole), "")
            marked = marked or bool(part)
            cell = self.table.item(row, COACH)
            cell.value = part
            cell.setText(part)
            for column in range(len(COLUMNS)):
                item = self.table.item(row, column)
                item.setData(Qt.ItemDataRole.BackgroundRole, QColor(theme.ANALYZED) if part else None)
                item.setData(Qt.ItemDataRole.ForegroundRole, QColor("#ffffff") if part else None)
        self.table.setSortingEnabled(True)
        self.legend.setVisible(marked)

    def _gate_refresh(self) -> None:
        """Refresh reads YouTube: closed during a read and the pause after it. The period only shows what
        was read of it, so it stays free."""
        self.refresh_button.setEnabled(not self.runner.busy() and not self.cooldown.remaining())
        self.refresh_button.setText(self.cooldown.label())

    def _busy(self) -> None:
        self._gate_refresh()
        self.export_button.setEnabled(not self.runner.busy() and bool(self._videos()))

    def show_report(self, report: channel.Report) -> None:
        self.report = report
        self._show()
        self._busy()

    def _failed(self, error: str) -> None:
        self._show()                    # what was read of this period before stays
        self._busy()
        self.status.setText(f"⚠ {error}")
        self.status.setToolTip(error)

    def _of_kind(self) -> list[channel.Video]:
        if self.report is None:
            return []
        kind, game = self.kind_combo.currentData(), self._game()
        return [v for v in self.report.videos
                if (not kind or v.short == (kind == "short")) and coach.of_game(v, game)]

    def _videos(self) -> list[channel.Video]:
        """What the table and the CSV show: public videos alone ("" is a report saved before privacy was)."""
        return [v for v in self._of_kind() if v.privacy in ("public", "")]

    def _hidden(self) -> str:
        """The videos left out of the table, by kind: "2 scheduled, 1 private"."""
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        counts: dict[str, int] = {}
        for v in self._of_kind():
            if v.privacy not in ("public", ""):
                name = "scheduled" if v.privacy == "private" and v.published_at > now else v.privacy
                counts[name] = counts.get(name, 0) + 1
        return ", ".join(f"{n} {name}" for name, n in counts.items())

    def _show(self) -> None:
        self._fill_games()
        videos = self._videos()
        kind, game = self.kind_combo.currentData(), self._game()
        self.period_label.setVisible(self.report is not None)
        if self.report is not None:
            days = coach.period_days(self.report)
            fetched = f" · data from {when(self.report.fetched)}" if self.report.fetched else ""
            whose = WHOSE[kind] + ("" if game == coach.ALL else f" · {self.game_combo.currentText()} (tiles: its "
                                   "videos with full numbers, added up)")
            self.period_label.setText(f"{whose} · {f'last {days} days' if days else 'all time'}{fetched}")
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
                if video.live and COLUMNS[column][0] not in LIVE_COLUMNS:
                    item.setText("—")                 # YouTube's full numbers are not there yet
                if video.live:
                    item.setToolTip(LIVE_TIP)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, video.video_id)
                    item.setToolTip(video.title + (f"\n{LIVE_TIP}" if video.live else ""))
                self.table.setItem(row, column, item)
        self.table.setSortingEnabled(True)
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).data(Qt.ItemDataRole.UserRole) == selected:
                self.table.selectRow(row)
        self.table.blockSignals(False)
        self.card.set_report(self.report, kind, game)     # marks the rows
        self._selection_changed()
        if self.report is None:
            for figure in self.figures:
                figure.setText("—")
            return
        totals = {"": self.report.totals, "short": self.report.shorts,
                  "long": self.report.long or channel.Stats()}[kind]
        if game != coach.ALL:
            # YouTube has no totals by game: the table's videos added up, those with full numbers
            totals = coach.together([v for v in videos if not v.live])
        for figure, (_heading, value) in zip(self.figures, TILES):
            figure.setText(value(totals))
        start, end = (f"{d:%d %b}" for d in (self.report.start, self.report.end))
        span = f"All time to {end}" if self.report.all_time else f"{start} – {end}"
        hidden = self._hidden()
        hidden = f" ({hidden} not shown: see Upload)" if hidden else ""
        self.status.setText(f"{span} · {len(videos)} public videos{hidden} · YouTube's numbers run 2–3 days behind.")
        self.status.setToolTip(self.status.text())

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
        self.card.setVisible(video is None and self.report is not None)
        self.lessons.setVisible(video is None)
        if video is None:
            return
        self.detail_title.setText(video.title)
        self.detail_title.setToolTip(video.title)
        kept = retention.cached(video.video_id, self.report.start, self.report.end)
        if kept is not None:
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
        report = self.report

        def job(_log, _progress):
            get = youtube.api_get(youtube.credentials(), lambda: cancel.cancelled)
            return retention.read(get, video, report.start, report.end)

        def done(curve: retention.Retention) -> None:
            if curve.video_id == self._selected and report is self.report:
                self._show_curve(self._video(self._selected), curve)
            elif self._selected:
                self._selection_changed()

        def failed(error: str) -> None:
            if video.video_id == self._selected and report is self.report:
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

    def refresh_learning(self) -> None:
        """Settings changed learning (switched, reset): show it."""
        self.lessons.refresh()

    # -- Step

    def busy(self) -> bool:
        return self.runner.busy() or self.ai_runner.busy() or self.detail_runner.busy()

    def stop_for_close(self) -> None:
        self.runner.stop_for_close()
        self.ai_runner.stop_for_close()
        self.detail_runner.stop_for_close()

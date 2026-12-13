"""Channel > Report: the coach's card, showing the saved report of the selected period and game.

The work is in coach.py and analysis.py; channel_tab.py runs it when Analyze is pressed.
"""

from __future__ import annotations

from datetime import date
from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget

from . import analysis, channel, coach, theme
from .steps import Prefs, _elastic

NOT_CHOSEN = "*"        # the remembered game before one is picked ("" is the untagged videos)


def _day(text: str) -> str:
    return f"{date.fromisoformat(text):%d %b}"


def based_on(found: analysis.Analysis) -> str:
    """What the report was made from; nothing the AI did not read is claimed."""
    parts = []
    if found.videos:
        first, last = _day(found.published_from), _day(found.published_to)
        span = first if first == last else f"{first} – {last}"
        parts.append(f"{len(found.videos)} video{'s' if len(found.videos) > 1 else ''} published {span}")
    parts.append(f"numbers of the last {found.days} days" if found.days else "numbers of all time")
    parts.append(f"analyzed {_day(found.analyzed_on)}")
    if found.compared and not found.problem:
        parts.append(f"AI compared {len(found.best)} with {len(found.weakest)} on {coach.NAMES[found.metric]}")
        parts.append("read: titles, descriptions, hashtags, length, day/hour, scores, "
                     f"retention ({found.curves} of {found.compared})")
    return "Based on: " + " · ".join(parts)


def _wrapped(label: QLabel | None = None) -> QLabel:
    label = _elastic(label or QLabel())
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.RichText)
    return label


class CoachCard(theme.Card):
    asked = Signal(str, int)     # Analyze was pressed: the game, how many videos
    changed = Signal()           # another report is on screen, or none

    def __init__(self, prefs: Prefs) -> None:
        super().__init__("Coach · Shorts only")
        self.prefs = prefs
        prefs.register("youtube/coach_game", NOT_CHOSEN)
        prefs.register("youtube/coach_count", coach.COUNT_DEFAULT, int)
        self.report: channel.Report | None = None
        self.analysis: analysis.Analysis | None = None      # the one on screen
        self._busy = False
        self._note = ""                                     # the running job's progress, or why it failed
        self.setStyleSheet(f"QFrame#card {{ border: 1px solid {theme.SUCCESS}; }}")    # green: the advice
        self.body.setSpacing(6)

        row = QHBoxLayout()
        self.body.removeWidget(self.title_label)            # the selectors sit beside the title
        row.addWidget(self.title_label)
        row.addStretch(1)
        row.addWidget(QLabel("Last"))
        self.count = QSpinBox()
        self.count.setRange(coach.COUNT_MIN, coach.COUNT_MAX)
        self.count.setValue(prefs.get("youtube/coach_count"))
        self.count.setKeyboardTracking(False)               # not the "1" on the way to "15"
        self.count.valueChanged.connect(self._count_changed)
        row.addWidget(self.count)
        row.addWidget(QLabel("videos"))
        row.addSpacing(10)
        row.addWidget(QLabel("Game"))
        self.game = QComboBox()
        self.game.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.game.currentIndexChanged.connect(self._game_changed)
        row.addWidget(self.game)
        row.addSpacing(10)
        self.button = QPushButton("Analyze")
        theme.set_role(self.button, "primary")
        self.button.clicked.connect(lambda: self.asked.emit(self.game.currentData(), self.count.value()))
        row.addWidget(self.button)
        self.body.addLayout(row)

        self.message = theme.muted(_wrapped())
        self.body.addWidget(self.message)

        self.content = QWidget()
        box = QVBoxLayout(self.content)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        self.headline = _wrapped()
        box.addWidget(self.headline)
        scores = QHBoxLayout()
        self.scores: list[QLabel] = []
        for _ in range(4):
            score = _wrapped()
            score.setObjectName("score")
            self.scores.append(score)
            scores.addWidget(score, 1)
        box.addLayout(scores)
        self.next, self.why, self.since = _wrapped(), _wrapped(), _wrapped()
        self.based = theme.muted(_wrapped())
        self.based.setToolTip("The AI never sees the video or hears its audio.")
        for label in (self.next, self.why, self.since, self.based):
            box.addWidget(label)
        self.body.addWidget(self.content)
        self._show()

    def set_report(self, report: channel.Report | None) -> None:
        if report is not self.report:
            self.report = report
            if not self._busy:
                self._note = ""
        games = coach.games(report) if report is not None else []
        if games != [self.game.itemData(i) for i in range(self.game.count())]:
            kept = self.prefs.get("youtube/coach_game")
            self.game.blockSignals(True)
            self.game.clear()
            for game in games:
                self.game.addItem(game or "Untagged", game)
            self.game.setCurrentIndex(games.index(kept) if kept in games else 0 if games else -1)
            self.game.blockSignals(False)
        self._show()

    def set_busy(self, busy: bool, problem: str = "") -> None:
        """A job started or ended; `problem` is why it gave no report."""
        self._busy = busy
        self._note = f"Could not analyze: {problem}" if problem else ""
        self._show()

    def progress(self, line: str) -> None:
        if self._busy:
            self._note = line
            self.message.setText(escape(line))
            self.message.setVisible(True)

    def _count_changed(self, count: int) -> None:
        self.prefs.set("youtube/coach_count", count)
        self._selector_changed()

    def _game_changed(self, _index: int) -> None:
        self.prefs.set("youtube/coach_game", self.game.currentData())
        self._selector_changed()

    def _selector_changed(self) -> None:
        if not self._busy:
            self._note = ""
        self._show()

    def _show(self) -> None:
        game = self.game.currentData()          # None: no public Short in the period
        saved = None
        if self.report is not None and game is not None:
            saved = analysis.load(coach.period_days(self.report), game)
        self.analysis = saved if saved is not None and saved.requested == self.count.value() else None
        self.button.setEnabled(not self._busy and game is not None)
        self.button.setText("Analyzing…" if self._busy else "Analyze")

        message = escape(self._note)
        if not message and self.analysis is None:
            if game is None:
                message = "No public Shorts in this period."
            elif saved is not None:
                message = f"This report was made with {saved.requested} videos: press Analyze to update."
            else:
                message = f"Press Analyze to look at your last {self.count.value()} videos of this game."
        self.message.setText(message)
        self.message.setVisible(bool(message))
        self.content.setVisible(self.analysis is not None)
        if self.analysis is not None:
            self._fill(self.analysis)
        self.changed.emit()

    def _fill(self, found: analysis.Analysis) -> None:
        self.headline.setText(f"<b>{escape(found.headline)}</b>")
        for number, label in enumerate(self.scores):
            label.setVisible(number < len(found.scores))
            if number >= len(found.scores):
                continue
            score = found.scores[number]
            focus = score.metric == found.metric and not score.passed
            mark, colour = ("✓", theme.SUCCESS_HOVER) if score.passed else ("✗", theme.DANGER_HOVER)
            theme.set_role(label, "focus" if focus else "")
            label.setText(f"{escape(score.name)}{' · <b>focus</b>' if focus else ''}<br>"
                          f'<span style="color:{colour}">{mark}</span> <b>{coach.shown(score.metric, score.value)}</b>'
                          f" / target {coach.shown(score.metric, score.target)}")
        # Too few videos: the tip says so, and there is nothing to do next.
        advice = escape(found.experiment or found.tip)
        self.next.setText(f"<b>Do next:</b> {advice}" if found.metric else advice)
        self.why.setText(f"<b>Why:</b> {escape(found.observation)}" if found.observation
                         else f"<small>No AI sentences: {escape(found.problem)}.</small>")
        self.why.setVisible(bool(found.observation or found.problem))
        since = found.since
        self.since.setVisible(bool(since))
        if since:
            metric = since["metric"]
            self.since.setText(f"Since {_day(since['date'])}: {coach.NAMES[metric]} "
                               f"{coach.shown(metric, since['then'])} → {coach.shown(metric, since['now'])}")
        self.based.setText(escape(based_on(found)))

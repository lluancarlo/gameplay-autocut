"""Settings > Youtube posts: how a game's reels are posted. One set per game, picked in the combobox."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QComboBox, QFormLayout, QLabel, QLineEdit, QPlainTextEdit

from . import games, theme, youtube
from .steps import Prefs, _elastic


class PostSettings(theme.Card):
    changed = Signal()      # a setting was edited

    def __init__(self, prefs: Prefs) -> None:
        super().__init__("Youtube posts")
        self.prefs = prefs
        self._loading = False
        form = QFormLayout()
        self.body.addLayout(form)

        self.game_combo = QComboBox()       # which game is edited; the one being analyzed stays as it is
        for game in games.all_games():
            self.game_combo.addItem(game.name, game.id)
        form.addRow("Game", self.game_combo)
        self.pattern_edit = QLineEdit()
        self.pattern_edit.setPlaceholderText(youtube.DEFAULT_PATTERN)
        self.pattern_edit.setToolTip("$PREFIX: the prefix below · $TITLE: the title typed in Upload · "
                                     "$TAGS: as many hashtags from the tags as fit in 100 characters")
        form.addRow("Title pattern", self.pattern_edit)
        self.example_label = theme.muted(_elastic(QLabel()))
        self.example_label.setWordWrap(True)
        form.addRow("", self.example_label)
        self.prefix_edit = QLineEdit()
        self.prefix_edit.setToolTip("The value of $PREFIX, e.g. GTA6. Empty for none.")
        form.addRow("Prefix", self.prefix_edit)
        self.tags_edit = QLineEdit()
        form.addRow("Tags", self.tags_edit)
        self.description_edit = QPlainTextEdit()
        self.description_edit.setFixedHeight(80)
        self.description_edit.setToolTip("The starting description in Upload of every reel of this game. "
                                         "Used when the reel is generated.")
        form.addRow("Description", self.description_edit)
        self.upper_check = QCheckBox("Write $TITLE in CAPITALS (hashtags stay as they are)")
        form.addRow("", self.upper_check)

        self.game_combo.currentIndexChanged.connect(lambda _i: self._load())
        self.pattern_edit.textChanged.connect(lambda text: self._edited("pattern", text))
        self.prefix_edit.textChanged.connect(lambda text: self._edited("prefix", text))
        self.tags_edit.textChanged.connect(lambda text: self._edited("tags", text))
        self.description_edit.textChanged.connect(
            lambda: self._edited("description", self.description_edit.toPlainText()))
        self.upper_check.toggled.connect(lambda on: self._edited("upper", on))
        self.show_game(str(prefs.get("app/game")))

    def game(self) -> str:
        return self.game_combo.currentData()

    def show_game(self, game_id: str) -> None:
        self.game_combo.setCurrentIndex(max(0, self.game_combo.findData(games.get(game_id).id)))
        self._load()

    def _load(self) -> None:
        post = self.prefs.post_settings(self.game())
        self._loading = True
        self.pattern_edit.setText(post["pattern"])
        self.prefix_edit.setText(post["prefix"])
        self.tags_edit.setText(post["tags"])
        self.description_edit.setPlainText(post["description"])
        self.upper_check.setChecked(post["upper"])
        self._loading = False
        self._show_hints()

    def _edited(self, field: str, value) -> None:
        if self._loading:
            return
        self.prefs.set(f"youtube/{self.game()}/{field}", value)
        self._show_hints()
        self.changed.emit()

    def _show_hints(self) -> None:
        """An example of a posted title (or what is wrong with the pattern), and the tags' length."""
        pattern = self.pattern_edit.text()
        tags = youtube.split_tags(self.tags_edit.text())
        problem = youtube.pattern_problem(pattern) if pattern.strip() else ""
        example = youtube.full_title("My title", self.prefix_edit.text(), tags, self.upper_check.isChecked(), pattern)
        self.example_label.setText(f"⚠ {problem}" if problem else f"Example: {example}")
        self.example_label.setToolTip(self.example_label.text())
        length = youtube.tags_length(tags)
        self.tags_edit.setStyleSheet(f"color: {theme.DANGER_HOVER};" if length > youtube.TAGS_MAX else "")
        self.tags_edit.setToolTip(f"Comma-separated · {length}/{youtube.TAGS_MAX} characters")

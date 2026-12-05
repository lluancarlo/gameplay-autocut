"""File > Settings: what is set once and rarely touched, kept out of the tabs.

The widgets are not copied: each tab creates its own (a tab reads its values straight from them) and
this dialog takes them over, so a change here is the change in the tab. Changes apply as they are
made; there is nothing to confirm. The dialog is built once and shown again, so the widgets stay put.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget,
)

from . import games
from .steps import AnalyzeTab, Prefs, ShortsStep
from .upload_tab import UploadTab


class SettingsDialog(QDialog):
    def __init__(self, parent: QWidget, prefs: Prefs, analyze: AnalyzeTab, shorts: ShortsStep, upload: UploadTab) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(620)
        self.upload = upload
        layout = QVBoxLayout(self)

        box = QGroupBox("Analysis")
        form = QFormLayout(box)
        form.addRow("Language", analyze.language_combo)
        form.addRow("Min AI score", analyze.min_ai)
        layout.addWidget(box)

        box = QGroupBox("Reels")
        form = QFormLayout(box)
        row = QHBoxLayout()
        row.addWidget(shorts.dest_edit, 1)
        row.addWidget(shorts.browse_button)
        form.addRow("Save to", row)
        layout.addWidget(box)

        box = QGroupBox("YouTube account")
        row = QHBoxLayout(box)
        self.account_label = QLabel()
        upload.account_changed.connect(self.account_label.setText)
        row.addWidget(self.account_label, 1)
        for button in (upload.client_button, upload.connect_button, upload.signout_button):
            row.addWidget(button)
        layout.addWidget(box)

        self.posts_box = box = QGroupBox("YouTube posts")
        form = QFormLayout(box)
        form.addRow("Tags", upload.tags_edit)
        self.prefix = upload.prefix_edit
        form.addRow("Title prefix", self.prefix)
        self.upper = QCheckBox("Write the short's title in CAPITALS (hashtags stay as they are)")
        self.upper.setChecked(bool(prefs.get("youtube/upper")))
        self.upper.toggled.connect(lambda on: self._set(prefs, "youtube/upper", on))
        form.addRow("", self.upper)
        self.footer = upload.footer_edit
        form.addRow("Description footer", self.footer)
        self.game_description = upload.game_description_edit
        form.addRow("Description", self.game_description)
        note = QLabel("Titles are posted as: prefix, your title, then as many hashtags from the tags as fit in 100 characters. "
                      "Description: the same text starts every reel of this game (empty: the AI's own); the footer follows it.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #6f6f6f;")
        form.addRow("", note)
        layout.addWidget(box)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _set(self, prefs: Prefs, key: str, value) -> None:
        prefs.set(key, value)
        self.upload.apply_defaults()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.upload.refresh_account()
        game = games.get(self.upload.game).name if self.upload.game else ""
        self.posts_box.setTitle(f"YouTube posts · {game}" if game else "YouTube posts (pick a game in tab 1)")

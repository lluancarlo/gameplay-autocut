"""Settings (behind the gear): what is set once and rarely touched, kept out of the pages.

The widgets are not copied: each page creates its own (a page reads its values straight from them) and
this dialog takes them over, so a change here is the change in the page. Changes apply as they are
made; there is nothing to confirm. The dialog is built once and shown again, so the widgets stay put.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout,
    QWidget,
)

from . import learning, theme
from .post_settings import PostSettings
from .steps import AnalyzeTab, Prefs, ShortsStep
from .storage_panel import StoragePanel
from .upload_tab import UploadTab


class SettingsDialog(QDialog):
    def __init__(self, parent: QWidget, prefs: Prefs, analyze: AnalyzeTab, shorts: ShortsStep, upload: UploadTab) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(620)
        self.prefs = prefs
        self.upload = upload
        layout = QVBoxLayout(self)

        layout.setSpacing(10)

        box = theme.Card("Analysis")
        form = QFormLayout()
        box.body.addLayout(form)
        form.addRow("Language", analyze.language_combo)
        form.addRow("Min AI score", analyze.min_ai)
        layout.addWidget(box)

        box = theme.Card("YouTube account")
        row = QHBoxLayout()
        box.body.addLayout(row)
        self.account_label = QLabel()
        self.account_label.setWordWrap(True)
        upload.account_changed.connect(self.account_label.setText)
        row.addWidget(self.account_label, 1)
        for button in (upload.client_button, upload.connect_button, upload.signout_button):
            row.addWidget(button)
        layout.addWidget(box)

        self.posts = PostSettings(prefs)
        self.posts.changed.connect(upload.apply_defaults)
        layout.addWidget(self.posts)

        box = theme.Card("Learning")
        row = QHBoxLayout()
        box.body.addLayout(row)
        self.learning_check = QCheckBox("Learn from my shorts' YouTube results")
        self.learning_check.setToolTip("After each Channel > Report Refresh, what did well on your channel nudges "
                                       "the next analyses a little (shown in Report). Off: every analysis is as new.")
        self.learning_check.setChecked(learning.enabled())
        self.learning_check.toggled.connect(self.set_learning)
        row.addWidget(self.learning_check, 1)
        self.reset_button = QPushButton("Reset…")
        self.reset_button.setToolTip("Forget every lesson and learn again from the shorts published from today on")
        self.reset_button.clicked.connect(self._reset_clicked)
        row.addWidget(self.reset_button)
        layout.addWidget(box)

        self.storage = StoragePanel(prefs, parent.folders_in_use)
        layout.addWidget(self.storage)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def set_learning(self, on: bool) -> None:
        learning.set_enabled(on)
        self._learning_changed()

    def reset_learning(self) -> None:
        learning.reset()
        self._learning_changed()

    def _reset_clicked(self) -> None:
        answer = QMessageBox.question(self, "Reset learning", "Forget what was learned from your channel? Learning "
                                      "starts again from the shorts published from today on.")
        if answer == QMessageBox.StandardButton.Yes:
            self.reset_learning()

    def _learning_changed(self) -> None:
        tab = getattr(self.parent(), "channel_tab", None)
        if tab is not None:
            tab.refresh_learning()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.upload.refresh_account()
        self.storage.refresh()
        self.learning_check.blockSignals(True)
        self.learning_check.setChecked(learning.enabled())
        self.learning_check.blockSignals(False)
        self.posts.show_game(str(self.prefs.get("app/game")))     # opens on the game picked in Analyze

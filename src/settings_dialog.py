"""Settings (behind the gear): what is set once and rarely touched, kept out of the pages.

The widgets are not copied: each page creates its own (a page reads its values straight from them) and
this dialog takes them over, so a change here is the change in the page. Changes apply as they are
made; there is nothing to confirm. The dialog is built once and shown again, so the widgets stay put.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget,
)

from . import theme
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

        self.storage = StoragePanel(prefs, parent.folders_in_use)
        layout.addWidget(self.storage)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.upload.refresh_account()
        self.storage.refresh()
        self.posts.show_game(str(self.prefs.get("app/game")))     # opens on the game picked in Analyze

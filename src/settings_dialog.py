"""File > Settings: what is set once and rarely touched, kept out of the tabs.

The widgets are not copied: each tab creates its own (a tab reads its values straight from them) and
this dialog takes them over, so a change here is the change in the tab. Changes apply as they are
made; there is nothing to confirm. The dialog is built once and shown again, so the widgets stay put.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget,
)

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

        box = QGroupBox("YouTube posts")
        form = QFormLayout(box)
        form.addRow("Tags", upload.tags_edit)
        self.prefix = QLineEdit(str(prefs.get("youtube/prefix")))
        self.prefix.setToolTip("Put first in every title, e.g. [GTAVI]. Empty for none.")
        self.prefix.textChanged.connect(lambda t: self._set(prefs, "youtube/prefix", t))
        form.addRow("Title prefix", self.prefix)
        self.upper = QCheckBox("Write the short's title in CAPITALS (hashtags stay as they are)")
        self.upper.setChecked(bool(prefs.get("youtube/upper")))
        self.upper.toggled.connect(lambda on: self._set(prefs, "youtube/upper", on))
        form.addRow("", self.upper)
        self.footer = QLineEdit(str(prefs.get("youtube/footer")))
        self.footer.setToolTip("Added under every description, e.g. #GTA6 #GTAVI #Shorts. Empty for none.")
        self.footer.textChanged.connect(lambda t: self._set(prefs, "youtube/footer", t))
        form.addRow("Description footer", self.footer)
        note = QLabel("Titles are posted as: prefix, your title, then as many hashtags from the tags as fit in 100 characters.")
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

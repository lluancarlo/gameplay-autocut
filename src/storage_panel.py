"""Settings > Storage: what cache/ uses, the clean-up rules and Clean now."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QSpinBox

from . import applog, cleanup, theme
from .steps import Prefs


def register(prefs: Prefs) -> None:
    prefs.register("storage/auto", True, bool)
    prefs.register("storage/limit_gb", cleanup.LIMIT_GB, int)


def at_start(prefs: Prefs) -> None:
    """The automatic clean-up, before the window opens anything. It never stops the app from starting."""
    register(prefs)
    if not prefs.get("storage/auto"):
        return
    try:
        freed = cleanup.delete(cleanup.plan(prefs.get("storage/limit_gb")))
    except Exception as error:  # noqa: BLE001
        applog.write(f"Clean-up skipped: {error}")
        return
    if freed:
        applog.write(f"Clean-up freed {cleanup.human(freed)}")


class StoragePanel(theme.Card):
    def __init__(self, prefs: Prefs, open_folders: Callable[[], list[Path] | None]) -> None:
        """`open_folders`: the recordings in use, or None while a job is running."""
        super().__init__("Storage")
        register(prefs)
        self.prefs = prefs
        self.open_folders = open_folders

        self.used = QLabel()
        self.body.addWidget(self.used)
        row = QHBoxLayout()
        self.auto = QCheckBox("Clean up when the app starts")
        self.auto.setChecked(prefs.get("storage/auto"))
        self.auto.toggled.connect(lambda on: prefs.set("storage/auto", on))
        row.addWidget(self.auto)
        row.addStretch(1)
        row.addWidget(QLabel("Limit for recordings"))
        self.limit = QSpinBox()
        self.limit.setRange(0, 999)
        self.limit.setSuffix(" GB")
        self.limit.setSpecialValueText("None")
        self.limit.setValue(prefs.get("storage/limit_gb"))
        self.limit.valueChanged.connect(self._limit_changed)
        row.addWidget(self.limit)
        self.clean_button = QPushButton("Clean now")
        self.clean_button.clicked.connect(self.clean)
        row.addWidget(self.clean_button)
        self.body.addLayout(row)

        rules = theme.muted(QLabel("Removes only what can be made again, or is public on YouTube. Hover for the rules."))
        rules.setToolTip(
            f"Removed: the picture and sound index of recordings unused for {cleanup.INDEX_DAYS} days (sooner over the "
            f"limit), reels public on YouTube for {cleanup.REEL_DAYS} days, older versions' analyses.\n"
            "Kept: cuts, AI reviews, reels not yet public, your settings, sign-in and recordings. The reels' "
            "cut and preview videos do not count towards the limit: only Clear cache deletes them.")
        self.body.addWidget(rules)

    def _limit_changed(self, value: int) -> None:
        self.prefs.set("storage/limit_gb", value)
        self.refresh()

    def refresh(self, note: str = "") -> None:
        parts = cleanup.usage()
        folders = self.open_folders()
        due = 0 if folders is None else sum(i.size for i in cleanup.plan(self.limit.value(), folders))
        said = " · ".join(f"{name} {cleanup.human(size)}" for name, size in parts if size >= 1024 ** 2)
        text = f"Using {cleanup.human(sum(size for _n, size in parts))}" + (f": {said}" if said else "")
        if note:
            text += f"\n{note}"
        elif folders is None:
            text += "\nWait for the running job to clean up."
        else:
            text += f"\nClean now would free {cleanup.human(due)}." if due else "\nNothing to clean up."
        self.used.setText(text)
        self.clean_button.setEnabled(due > 0)

    def clean(self) -> None:
        folders = self.open_folders()
        if folders is None:
            self.refresh()
            return
        freed = cleanup.delete(cleanup.plan(self.limit.value(), folders))
        self.refresh(f"Freed {cleanup.human(freed)}.")

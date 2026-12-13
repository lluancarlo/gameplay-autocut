"""The pause after a Refresh, so that clicking again and again cannot run into YouTube's rate limits.

One is shared by the pages that read YouTube. It runs on its own timer, so it goes on whichever page is shown.
"""

from __future__ import annotations

import math
import time

from PySide6.QtCore import QObject, QTimer, Signal

SECONDS = 30


class Cooldown(QObject):
    changed = Signal()          # started, or the seconds left moved on

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._until = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(200)        # often enough for no second to be skipped or held
        self._timer.timeout.connect(self._tick)

    def remaining(self) -> int:
        """Whole seconds still to wait, 0 when Refresh is free."""
        return max(0, math.ceil(self._until - time.monotonic()))

    def label(self) -> str:
        left = self.remaining()
        return f"Refresh ({left}s)" if left else "Refresh"

    def start(self) -> None:
        self._until = time.monotonic() + SECONDS
        self._timer.start()
        self.changed.emit()

    def _tick(self) -> None:
        if not self.remaining():
            self._timer.stop()
        self.changed.emit()

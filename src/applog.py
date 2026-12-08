"""cache/logs/app-YYYY-MM-DD.log: what the jobs report, and errors. The last 14 days are kept."""

from __future__ import annotations

from datetime import datetime

from . import config

KEEP = 14


def write(line: str) -> None:
    """Never raises: a log must not break the work it describes."""
    if not line.strip():
        return
    try:
        folder = config.DATA_DIR / "logs"
        path = folder / f"app-{datetime.now():%Y-%m-%d}.log"
        if not path.exists():
            folder.mkdir(parents=True, exist_ok=True)
            for old in sorted(folder.glob("app-*.log"))[:-(KEEP - 1)]:
                old.unlink()
        with open(path, "a", encoding="utf-8", errors="replace") as fh:
            fh.write(f"{datetime.now():%H:%M:%S} {line.rstrip()}\n")
    except OSError:
        pass

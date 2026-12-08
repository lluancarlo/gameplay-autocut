"""Build publish/ without losing what the app there has made.

    .venv\\Scripts\\python.exe tools\\build.py

PyInstaller deletes publish/ first, so cache/ (and an older build's data) is set aside and put back.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEEP = ("cache", "GameplayAutoCut-data", "GameplayAutoCut.ini")


def main() -> int:
    publish, aside = ROOT / "publish", ROOT / "publish-keep"
    running = subprocess.run(["tasklist"], capture_output=True, text=True, errors="replace").stdout.lower()
    if "gameplayautocut.exe" in running:
        print("Close Gameplay AutoCut first.")
        return 1
    if aside.exists():
        print(f"{aside} is left from a build that did not finish: move its content back into publish/ first.")
        return 1
    held = [name for name in KEEP if (publish / name).exists()]
    aside.mkdir()
    try:
        for name in held:
            (publish / name).rename(aside / name)
        return subprocess.call([sys.executable, "-m", "PyInstaller", "--noconfirm", "GameplayAutoCut.spec"], cwd=ROOT)
    finally:
        publish.mkdir(exist_ok=True)
        for item in aside.iterdir():
            item.rename(publish / item.name)
        aside.rmdir()


if __name__ == "__main__":
    sys.exit(main())

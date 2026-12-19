"""Build publish/ without losing what the app there has made.

    .venv\\Scripts\\python.exe tools\\build.py                          -> publish\\
    .venv\\Scripts\\python.exe tools\\build.py --dist publish-test      -> publish-test\\ (a second copy, for testing)
    .venv\\Scripts\\python.exe tools\\build.py --self-test              -> then run the built exe's --self-test

PyInstaller deletes the output folder first, so cache/ (and an older build's data) is set aside in
<dist>-keep/ and put back. A <dist>-keep/ left by a build that did not finish blocks the next one.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEEP = ("cache", "GameplayAutoCut-data", "GameplayAutoCut.ini")
SPEC = "GameplayAutoCut.spec"


def spec_for(dist: str) -> Path:
    """The spec that builds into ROOT/<dist>: the real one, or a copy beside it with only the folder name changed."""
    if dist == "publish":
        return ROOT / SPEC
    text = (ROOT / SPEC).read_text(encoding="utf-8")
    if text.count('name="publish")') != 1:
        raise SystemExit(f'{SPEC}: cannot find COLLECT(..., name="publish") to rename.')
    copy = ROOT / f"_{dist}.spec"  # beside the real one, so its relative paths still resolve
    copy.write_text(text.replace('name="publish")', f'name="{dist}")'), encoding="utf-8")
    return copy


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Gameplay AutoCut with PyInstaller.")
    parser.add_argument("--dist", default="publish", help="output folder inside the project (default: publish)")
    parser.add_argument("--self-test", action="store_true", help="run <dist>/GameplayAutoCut.exe --self-test after")
    args = parser.parse_args(argv)
    if not args.dist or Path(args.dist).name != args.dist:
        print("--dist is a folder name inside the project, like publish-test.")
        return 1
    dist, aside = ROOT / args.dist, ROOT / f"{args.dist}-keep"
    running = subprocess.run(["tasklist"], capture_output=True, text=True, errors="replace").stdout.lower()
    if "gameplayautocut.exe" in running:
        print("Close Gameplay AutoCut first.")
        return 1
    if aside.exists():
        print(f"{aside} is left from a build that did not finish: move its content back into {args.dist}/ first.")
        return 1
    spec = spec_for(args.dist)
    held = [name for name in KEEP if (dist / name).exists()]
    aside.mkdir()
    try:
        for name in held:
            (dist / name).rename(aside / name)  # a rename moves a junction (cache/models) without following it
        code = subprocess.call([sys.executable, "-m", "PyInstaller", "--noconfirm", spec.name], cwd=ROOT)
    finally:
        dist.mkdir(exist_ok=True)
        for item in aside.iterdir():
            item.rename(dist / item.name)
        aside.rmdir()
        if spec.name != SPEC:
            spec.unlink(missing_ok=True)
    if code == 0 and args.self_test:
        code = subprocess.call([str(dist / "GameplayAutoCut.exe"), "--self-test"], cwd=dist)
        print(f"self-test: {'ok' if code == 0 else 'FAILED'} (see {dist / 'cache' / 'self-test.json'})")
    return code


if __name__ == "__main__":
    sys.exit(main())

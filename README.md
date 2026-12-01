<div align="center">
  <img src="gameplay-autocut-logo.png" alt="Gameplay AutoCut" width="180">

  # Gameplay AutoCut

  ### A totally offline solution to transform gameplay into viral clips

  Long gameplay recording in, ready-to-post vertical shorts out. No cloud, no uploads, no subscription.
</div>

---

Gameplay AutoCut finds the best moments of a gameplay recording and turns the ones
you pick into **1080×1920 vertical shorts** for YouTube Shorts, TikTok and Reels.
It runs on Windows, entirely on your own PC, and is tuned for **GTA 6** for now.

![Picking the best moments of a recording](docs/pick-clips.png)

## How it works

The window has four tabs:

1. **Analyze**: choose or drop a recording (it plays right there), pick the game,
   the language of the titles (Auto-Detect, English, Italian, Portuguese) and the
   minimum AI score (5–10), then **Find clips**. Gameplay AutoCut listens to the
   audio, looks at the picture 10 times a second and reads text on screen; a local
   AI then watches every candidate and scores it 0–10, with a title and a
   description. Everything scored at least the minimum is kept.
2. **Clips**: watch each clip. A timeline of the whole recording runs across the
   window: clips in yellow, menus in dark grey, the score and the waveform below.
   Selecting a clip zooms to it; Ctrl + wheel zooms anywhere in the tab. Play, 2×
   forward and back, and frame-by-frame buttons sit under it. Right-click a clip,
   **Edit cut** (it turns green), move its start and end (±0.5 s, at the playhead,
   or by dragging its edges), then Save.
3. **Select**: every clip in a sortable table (score, AI score, title, description,
   the AI's reason, what was detected, length…) with a preview player. Check the
   ones that become reels; they turn yellow everywhere.
4. **Make reels**: watch each reel as it will come out — a live 9:16 player with
   the framing (blurred bars, or follow the action), the teaser and the menu jumps,
   with play/pause, ±1 s, frame steps and a scrub bar. Pick captions (your voice +
   the game's dialogue) and an optional teaser that opens with the best second,
   then generate them all or just the one you are watching. A rendered reel plays
   in the same player ("Rendered reel"). The reel is exactly the cut you set in
   step 2, with only menus (pause, map) taken out. The
   sound is levelled for the platforms, and the game ducks under your mic. A `_titles.txt` file is written next to
   them, ready to paste when you post.

Your voice is detected automatically, whether it is on its own audio track or
mixed with the game. Say **"clipar agora"** while playing and the moment you just
played becomes a clip, scored by the AI like the rest.

**Menus are cut out.** For GTA 6, pause menus, the map, settings, loading and save
screens are detected and taken out before the best moments are found, so a quick
map check in the middle of a chase no longer splits it in two. They are cut out of
the shorts too, exactly at their edges. The HUD, the weapon wheel, the phone, shops
and minigames are gameplay and stay. Other games: menus only lower the score, until
they get their own detector (`tools/menu_detector.py`, `config/games.json`).

## Run from source

Python 3.12, NVIDIA or other DirectX 12 GPU recommended.

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
pip uninstall -y onnxruntime
pip install -r requirements-vision.txt
pip install --no-deps -r requirements-ocr.txt
pip install -r requirements-cuda.txt     # optional: Whisper on an NVIDIA GPU
python GameplayAutoCut.py
```

The first analysis downloads the models (~5 GB) into `GameplayAutoCut-data\`. A
recording that was analysed before opens almost instantly.

## Build the .exe

```
pyinstaller GameplayAutoCut.spec          # -> publish\GameplayAutoCut.exe
publish\GameplayAutoCut.exe --self-test   # checks every model; writes GameplayAutoCut-data\self-test.json
```

The app is portable. Settings go in `GameplayAutoCut.ini` and models and cache
in `GameplayAutoCut-data\`, both next to the `.exe`. Delete them and nothing is left
behind.

## What's inside

| Part | Used for |
|---|---|
| ffmpeg (imageio-ffmpeg) | decoding, cutting, NVENC encoding |
| Whisper (faster-whisper) | speech and its language |
| CED (sherpa-onnx) | sounds: gunfire, engines, sirens, crashes, shouts |
| SigLIP 2 (ONNX Runtime, DirectML) | what the picture shows; menus, maps and pause screens |
| RapidOCR | text on screen ("A polícia está procurando você", subtitles…) |
| Qwen3-VL-4B (llama.cpp) | the AI review of the best moments |
| PySide6 | the window |

Tuning lives in `config/moments.json` and `config/shorts.json`; the supported games in `config/games.json`. The design notes
are in [`docs/ai-highlights/`](docs/ai-highlights/).

## Command line

```
python find-moments.py recording.mp4          # table of the best moments (--game other: no menu cuts)
python make-short.py clip.mp4                 # one clip -> vertical short
python -m pytest -q                           # tests
python tools/menu_detector.py train|test      # build / score a game's menu detector from eval/ labels
```

## License

MIT. See [LICENSE](LICENSE).

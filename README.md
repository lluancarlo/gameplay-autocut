<div align="center">
  <img src="gameplay-autocut-logo.png" alt="Gameplay AutoCut" width="180">

  # Gameplay AutoCut

  ### A totally offline solution to transform gameplay into viral clips

  Long gameplay recording in, ready-to-post vertical shorts out. Runs on your PC, no subscription; posting to YouTube is optional.
</div>

---

Gameplay AutoCut finds the best moments of a gameplay recording and turns the ones you pick into
**1080×1920 vertical shorts** for YouTube Shorts, TikTok and Reels. It runs on Windows, is tuned for
**GTA 6**, and supports **WarDogs**.

![The Channel section's Report page: view totals, the coach's advice and a table of videos](docs/channel-tab.png)
![The Creation section's Analyze page: drop a recording, pick the game and find clips](docs/creation-tab.png)

## Download

1. Get `GameplayAutoCut.zip` from the [latest release](https://github.com/lluancarlo/gameplay-autocut/releases/latest).
2. Extract it and run `GameplayAutoCut.exe`. No installer, Python or ffmpeg needed.
3. The first analysis downloads the AI models (~5 GB).

The `.exe` is unsigned, so SmartScreen warns on first launch; the release page lists SHA-256 checksums
to verify it. To update, move your `cache\` folder next to the new `.exe`.

## How it works

The window has three sections: **Channel** posts reels and shows how they do, **Creation** finds and
cuts the clips of a recording, **Edit** turns the cuts into finished reels. The app opens on Channel.

### Creation

1. **Analyze**: choose, drop or reopen a recording (it plays there), pick the game (GTA 6, WarDogs or
   Other game) and press **Find clips**. The app listens to the audio, looks at the picture 10 times a
   second and reads on-screen text. A local AI then scores each candidate 0–10 and writes a title and
   description. Clips at or above the minimum score are kept.
2. **Moments**: watch each clip on a timeline of the whole recording (clips yellow, menus dark grey,
   score and waveform below). Ctrl + wheel zooms. Play, 2× forward/back and frame-step buttons sit under
   it. Right-click a clip → **Edit cut** to move its start and end (±0.5 s, to the playhead, or by
   dragging), then Save.
3. **Select**: a sortable table of every clip (status, scores, detections, start, length, menus) with
   a preview. Tick clips and **Generate cut**: each is copied out of the recording (seconds, no
   re-encode) and becomes a reel. Cut clips have their own colour and a **Status**. If you change a
   cut in Moments afterwards, it shows **Changed** and a **Regenerate cut** button; its edits are
   kept. **Remove cut** (one or many, also on right-click) deletes the cut and keeps the edits.

### Edit

Every reel with a cut, of every recording, grouped by recording. It plays a light 1080p copy of
the cut, so even a 4K HDR recording plays smoothly, and it works without the original recording.

- A live 9:16 preview of each reel: framing (blurred bars, or webcam above gameplay), teaser and
  menu jumps, with playback controls and a scrub bar.
- Framing is per reel; a new reel starts from the last one you set. Add subtitles (your voice + game
  dialogue), an on-screen title and a teaser that opens with the best second.
- **Generate** renders every reel not rendered yet, or changed since (🔄); **Render this reel** does
  one. Menus are cut out, audio is levelled, and the game ducks under your mic when the mic has its
  own track. A `_titles.txt` with titles and descriptions is written, and the reels join Upload.

### Channel

- **Report**: your channel's numbers for 7, 28, 90 days or all time, retention per video and CSV
  export. See [Channel reports](#channel-reports).
- **Upload**: reels to upload plus every video on your channel. Preview a reel, edit its title,
  description and date, and upload the ticked ones (one a day by default). Right-click → **Edit**
  opens a reel in Edit as you left it (not once it is uploaded). See
  [Upload to YouTube](#upload-to-youtube). The app opens it when **Generate** finishes.

**Settings** (gear at bottom left, Ctrl+,): language (Auto-Detect, English, Italian, Portuguese),
minimum AI score, YouTube account, and per-game **Youtube posts** (title pattern, prefix, tags,
description, capitals). **Exit** (Ctrl+Q) is in the same menu.

**Voice**: detected whether it is on its own track or mixed with the game. Say **"clipar agora"**
while playing and the moment becomes a clip.

**Menus are cut out** (GTA 6 and WarDogs) before moments are found, so a quick map check doesn't split
a chase, and they are cut from the shorts too.
- GTA 6: pause, map, settings, loading and save screens. HUD, weapon wheel, phone, shops and minigames
  stay.
- WarDogs: map, scoreboard, death and round-end screens. Its facecam is ignored when reading text, and
  the AI knows what is fun in a shooter.
- Other game: menus only lower the score.

## Where your files are

Everything the app makes lives in `cache\` next to the `.exe`: settings, AI models, YouTube sign-in,
logs, and one folder per recording (`cache\videos\<name>-<id>\`) with its analysis and its reels.
Your recordings are never moved, and a renamed or moved recording is still recognized.

Each reel has a folder of its own, `reels\<id>\` (the id is where the clip peaks plus 4 characters,
like `45m10s-7f3a`):

| File | What it is |
|---|---|
| `reel.json` | the reel's cut, teaser, title, subtitles, styles and framing |
| `2_cut.<ext>` | the clip copied out of the recording, full quality |
| `3_preview.mkv` | the same at 1080p SDR, at most 60 fps: what Edit plays and usually renders from |
| `4_final.mp4` | the finished reel, what Upload posts |

Reels made by an older version are moved into this layout when their recording is opened.

- **Delete `cache\`** (or **Clear cache** under the gear) to reset the app: models download again and
  reels and upload history are lost.
- **Remove…** in Analyze forgets one recording.

## Upload to YouTube

Upload keeps one list (`cache\channel\uploads.json`), newest day first:

- **Reels not uploaded yet**: Status is empty or says what blocks it. Untick to leave one for later,
  or **Remove from list** (the file is kept).
- **Your channel's videos**, including ones posted from phone or Studio: **Scheduled**, **Public**,
  **Unlisted**, **Private** or **Removed**. Videos not on this PC show a thumbnail and **Watch on
  YouTube**.

The channel is read when you connect, first open Upload, or press **Refresh** (then both Refresh
buttons wait 30 s, for YouTube's limits). Besides model downloads, the app only goes online for YouTube.

**One-time setup** (your own free Google Cloud project, so nothing passes through anyone else):

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project and enable
   **YouTube Data API v3** and **YouTube Analytics API**.
2. Set up the **OAuth consent screen**: **External**, status **Testing**, your Google account as a
   **test user**. Under **Data Access**, add `https://www.googleapis.com/auth/yt-analytics.readonly`.
3. Create an OAuth client of type **Desktop app** and download `client_secret.json`.
4. In **Settings**, choose that file, then **Connect**.

Both files are kept in `cache\account\`. Never share or commit them.

**Good to know**

- In Testing, Google ends the sign-in after **7 days**: press **Reconnect**.
- Since November 2026, scheduled shorts go public on their date without the API audit. If one stays
  private, use the [YouTube API audit form](https://support.google.com/youtube/contact/yt_api_form).
- Upload quota is 100 a day by default, resetting at midnight Pacific.
- The API can't set the **game title**: set it in YouTube Studio.
- Titles follow the game's **title pattern**, by default `$PREFIX $TITLE $TAGS`: prefix (`GTA6`,
  `WARDOGS`), your title (in capitals unless turned off), then hashtags that fit in 100 characters.
  Upload shows the result.
- The game's **description** setting is how new reels' descriptions start.
- Default tags, prefixes, category, publish time, made-for-kids and altered-content answers are in
  `config/youtube.json` (built app: `_internal\config\youtube.json`).

## Channel reports

- **Refresh** reads the shown period; switching period reuses saved numbers (the line above the tiles
  says when they were read).
- Filter by **All videos**, **Shorts** or **Long videos**, and by game (the `[GAME]` tag a title starts
  with, or "Untagged"). With one game picked, the tiles total its videos.
- Only public videos are counted; scheduled, private and unlisted are listed in Upload.
- YouTube's reports run 2–3 days behind. Until they catch up, a new video shows only its live views
  and comments (other columns show —), and the coach skips it.
- ★ columns are the ones worth improving: stayed (engaged views ÷ views, a rough stand-in for Studio's
  "Stayed to watch"), average percentage viewed, and likes and subscribers per 1,000 engaged views.
- Select a video to see its **retention**: share still watching at each moment (over 100% = replays),
  compared with similar-length videos, with the biggest drop marked. Click the chart to open YouTube at
  that second. Videos with few views may have no curve.

**The coach** says what to work on next, from your newest Shorts of the selected game.

- Press **Analyze** and choose 5–20 videos (default 10). It needs at least 5 public Shorts with 30+
  views, and uses the selected period.
- It shows what to fix, four scores against targets (stayed, average viewed, likes and subscribers per
  1,000), **Do next**, **Why**, the change since the last report, and **Based on** (videos, dates,
  period, what the AI read).
- Analyzed videos are purple in the table; the **Coach** column says Best, Weakest or Analyzed.
- Each period, game and video count keeps its own report. **Refresh** clears the period's report.
- The advice comes from the local review AI, offline. It uses only YouTube's data (titles,
  descriptions, hashtags, length, publish time, numbers, retention, traffic sources), never the video
  itself, so it can say where viewers leave but not why on screen, and it can be wrong. Without the
  model you still get scores and a standard tip.
- Targets and texts are in `config/coach.json` (built app: `_internal\config\coach.json`). If Refresh
  says reports aren't included in the sign-in, press **Reconnect**.

## Storage

On start, the app cleans its `cache`:

- picture and sound indexes unused for 30 days (cuts and AI reviews stay; re-analysis is slower)
- finished reels public on YouTube for 14 days (Upload shows their thumbnail)
- analyses from older versions and half-downloaded files

Over the recordings limit (2 GB), newer indexes go too, oldest first. The reels' folders (about
250–300 MB a reel with their cut and preview) do not count towards it: only **Clear cache** or
**Remove…** deletes them. Unpublished reels, cuts, settings, sign-in and upload list are never removed.
**Settings > Storage** shows usage (reels on their own line), sets the limit, turns cleanup off, and
has **Clean now**.

## Run from source

Python 3.12; an NVIDIA or other DirectX 12 GPU is recommended.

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

The first analysis downloads the models (~5 GB) into `cache\`. Re-opening an analysed recording is
almost instant.

## Build the .exe

```
python tools\build.py                     # -> publish\, keeping its cache\
publish\GameplayAutoCut.exe --self-test   # checks the bundle; writes cache\self-test.json
```

The app is portable: delete its folder and nothing is left behind.

## What's inside

| Part | Used for |
|---|---|
| ffmpeg (imageio-ffmpeg) | decoding, cutting, encoding (NVENC on NVIDIA, else x264) |
| Whisper (faster-whisper) | speech and its language |
| CED (sherpa-onnx) | sounds: gunfire, engines, sirens, crashes, shouts |
| SigLIP 2 (ONNX Runtime, DirectML) | what the picture shows; menus, maps and pause screens |
| RapidOCR | text on screen ("A polícia está procurando você", subtitles…) |
| Qwen3-VL-4B (llama.cpp) | the AI review of the best moments, and the coach's advice |
| PySide6, QtAwesome | the window and its icons |
| google-auth-oauthlib | signing in to YouTube and uploading |

Tuning: `config/moments.json` and `config/shorts.json`. Game packs: `config/games/<id>/game.json` (add
your own in `cache/games/<id>/`). Design notes: [`docs/ai-highlights/`](docs/ai-highlights/).

## Command line

```
python find-moments.py recording.mp4          # table of the best moments (--game other: no menu cuts)
python make-short.py clip.mp4                 # one clip -> vertical short
python -m pytest tests -q                     # tests
python tools/menu_detector.py train|test      # build / score a game's menu detector from eval/ labels
python tools/menu_detector.py --game wardogs train-sparse   # WarDogs: train from sparse frame labels
```

## License

MIT. See [LICENSE](LICENSE).

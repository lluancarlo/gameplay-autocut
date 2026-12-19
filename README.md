<div align="center">
  <img src="gameplay-autocut-logo.png" alt="Gameplay AutoCut" width="180">

  # Gameplay AutoCut

  ### A totally offline solution to transform gameplay into viral clips

  Long gameplay recording in, ready-to-post vertical shorts out. Runs on your PC, no subscription; posting to YouTube is optional.
</div>

---

Gameplay AutoCut finds the best moments of a gameplay recording and turns the ones
you pick into **1080×1920 vertical shorts** for YouTube Shorts, TikTok and Reels.
It runs on Windows, on your own PC, and is tuned for **GTA 6**; **WarDogs** is supported too.

![The Channel section's Report page: view totals, the coach's advice and a table of videos](docs/channel-tab.png)
![The Creation section's Analyze page: drop a recording, pick the game and find clips](docs/creation-tab.png)

## Download

Get `GameplayAutoCut.zip` from the [latest release](https://github.com/lluancarlo/gameplay-autocut/releases/latest),
extract it to a folder and run `GameplayAutoCut.exe`. No installer, no Python, no ffmpeg; the first
analysis downloads the AI models (~5 GB). The `.exe` is unsigned, so Windows SmartScreen warns on the
first launch: the release page lists SHA-256 checksums and how to verify the download. To update,
keep your `cache\` folder and put it beside the new `.exe`.

## How it works

The window has two sections. **Creation** takes a recording to finished reels, step by step;
**Channel** posts them and shows how they do. The app starts on Channel.

### Creation

1. **Analyze**: choose or drop a recording, or reopen a recent one (it plays right there),
   pick the game (GTA 6, WarDogs or Other game), then **Find clips** (the language of the titles and the minimum AI score, 0–10, are in
   Settings). Gameplay AutoCut listens to the
   audio, looks at the picture 10 times a second and reads text on screen; a local
   AI then watches every candidate and scores it 0–10, with a title and a
   description. Everything scored at least the minimum is kept.
2. **AI Moments**: watch each clip. A timeline of the whole recording runs across the
   window: clips in yellow, menus in dark grey, the score and the waveform below.
   Selecting a clip zooms to it; Ctrl + wheel zooms anywhere in the page. Play, 2×
   forward and back, and frame-by-frame buttons sit under it. Right-click a clip,
   **Edit cut** (it turns green), move its start and end (±0.5 s, at the playhead,
   or by dragging its edges), then Save.
3. **Select**: every clip in a sortable table (score, AI score, title, description,
   the AI's reason, what was detected, length…) with a preview player. Filter by AI score
   or kind, and check the ones that become reels; they turn yellow everywhere.
4. **Create**: watch each reel as it will come out — a live 9:16 player with
   the framing (blurred bars, or webcam on top of the gameplay), the teaser and the menu jumps,
   with play/pause, ±1 s, frame steps and a scrub bar. Each reel can have subtitles (your voice +
   the game's dialogue), a title on screen and a teaser that opens with the best second.
   Then generate them all or just the one you are watching. A rendered reel plays
   in the same player ("Rendered reel"). The reel is the cut you set in
   step 2 (AI Moments), with menus (pause, map) taken out. The
   sound is levelled for the platforms, and the game ducks under your mic when the mic has its own
   audio track. A `_titles.txt` is written
   next to them, with titles and descriptions ready to paste, and the reels join the list in Upload.

### Channel

- **Report**: always open. Press **Refresh** to see the numbers of every public video on your channel
  for the last 7, 28 or 90 days or all time, see where viewers leave each one, and export a CSV
  (see [Channel reports](#channel-reports)).
- **Upload**: one list of the reels still to upload and every video on your channel. It plays a
  reel exactly as it will be sent; its title, description, day and hour are edited in one box
  (Save / Discard), and the ticked reels are uploaded to your channel, one a day by default
  (see [Upload to YouTube](#upload-to-youtube)). When **Generate** finishes, the app goes there by itself.

**Settings** (the gear at the bottom left, or Ctrl+,) holds what you set once: the language (Auto-Detect, English, Italian or
Portuguese) and minimum AI score, the YouTube account (client file, Connect, Sign out), and how titles and
descriptions are posted, per game (**Youtube posts**: title pattern, prefix, tags, description, capitals). **Exit** in the same menu (Ctrl+Q) quits.

Your voice is detected automatically, whether it is on its own audio track or
mixed with the game. Say **"clipar agora"** while playing and the moment you just
played becomes a clip, scored by the AI like the rest.

**Menus are cut out.** For GTA 6 and WarDogs, menu screens are detected and taken out before
the best moments are found, so a quick map check in the middle of a chase no longer splits it
in two. They are cut out of the shorts too, exactly at their edges. In GTA 6 those are the pause
menus, the map, settings, loading and save screens; the HUD, the weapon wheel, the phone, shops
and minigames are gameplay and stay. In WarDogs they are the map, scoreboard, death and round-end
screens; its facecam area is also ignored when reading on-screen text, and the AI review knows what
is fun in a shooter. With **Other game**, menus only lower the score.

## Where your files are

Everything the app makes is in the `cache\` folder beside the `.exe`: preferences, AI models,
the YouTube sign-in, logs, and one folder per recording (`cache\videos\<name>-<id>\`) with its
analysis, cuts and finished reels. Your recordings stay where they are. **Delete `cache\` and
the app is new again** (models download again, finished reels are gone, and it no longer knows
what it uploaded). **Clear cache** (under the gear) does it for you; **Remove…** in Analyze forgets one
recording. A recording that is renamed or moved is still recognized.

## Upload to YouTube

Upload keeps one list for you (`cache\channel\uploads.json`), so there is no file to open:

Everything is in one list, the most recent day first:

- **Reels you have not uploaded.** Their Status is empty, or says what stands in the way. Untick
  one to leave it for later, or **Remove from list** (the video file is kept).
- **The videos of your channel**, also those posted from your phone or Studio: **Scheduled**,
  **Public**, **Unlisted**, **Private** or **Removed**. One with no file on this PC shows its
  thumbnail and **Watch on YouTube**, which opens it in your browser.

The channel is read when you connect, when you first open Upload and when you press **Refresh**.
Apart from downloading its models, the app goes online only for YouTube: when you connect, and on
the Channel pages.
After a **Refresh**, both Refresh buttons count down 30 seconds
before they can be used again, to stay within YouTube's limits.

**One-time setup.** The app talks to YouTube through your own free Google Cloud
project, so nothing goes through anyone else's servers:

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project and
   enable **YouTube Data API v3** and **YouTube Analytics API**.
2. Set up the **OAuth consent screen** (Google Auth Platform): user type **External**,
   publishing status **Testing**, and add your own Google account as a **test user**.
   Under **Data Access**, add the scope `https://www.googleapis.com/auth/yt-analytics.readonly`.
3. Create an OAuth client of type **Desktop app** and download its `client_secret.json`.
4. In **Settings**, choose that file, then **Connect** and sign in in the browser.

Both files are kept in `cache\account\`. Never share or commit them.

**Good to know.**

- While the project is in Testing, Google ends the sign-in after **7 days**. Press
  **Reconnect** when the page asks.
- Since November 2026 YouTube no longer keeps uploads from unaudited API projects
  private, so scheduled shorts go public on their date without the
  [YouTube API audit form](https://support.google.com/youtube/contact/yt_api_form).
  If one ever stays private, that form is the fix.
- Uploads have their own daily quota (100 a day by default), far more than one short
  a day needs. It resets at midnight Pacific time.
- The API cannot set the **game title** (the game shown under a Gaming video): set it
  in YouTube Studio.
- **Settings → Youtube posts** is set per game. A title is posted as its **title pattern**, by default
  `$PREFIX $TITLE $TAGS`: the prefix (`GTA6`, `WARDOGS`), the title typed in Upload (in capitals
  unless you turn that off), then as many
  hashtags from the tags as fit in 100 characters. Upload shows the result under the title, and uses
  the settings of the game each reel was made from.
- The **description** there is what every reel of that game starts with in Upload (empty: it starts
  empty). It applies to reels generated afterwards.
- The starting tags and prefixes, category, publish time and the made-for-kids and altered-content
  answers live in `config/youtube.json` (in the built app, `_internal\config\youtube.json`).

## Channel reports

Each period keeps the numbers read of it: switching period shows them again without asking YouTube
(the line above the tiles says when they were read), and **Refresh** reads the period shown. You get
totals and a table of
every public video on your channel, filtered by **All videos**, **Shorts** or **Long videos**, and by
game (**All games**, or the `[GAME]` tag a title starts with; titles without one are "Untagged").
With one game picked, the tiles add up its videos with full numbers: YouTube has no totals by game.
Scheduled, private and unlisted videos are left out (the line under the table counts them; Upload
lists them).
A video published inside the period that YouTube's reports do not have yet (they run 2–3 days
behind) shows its live views and comments, as in Studio; its other columns show — until the reports
catch up, and the coach leaves it out until then.
The ★ columns are the ones worth improving: how many stayed, average percentage viewed,
likes and subscribers per 1,000 engaged views. "Stayed" is engaged views ÷ views, a rough
stand-in for Studio's "Stayed to watch", which the API does not provide. YouTube's numbers
run 2–3 days behind.

Select a video to see its **retention** in the selected period: the share still watching at each
moment (over 100% means replays), how that compares with videos of similar length, and the biggest
drop. Click the chart to open YouTube at that second. YouTube may give no curve for a video with few views.

The **coach** card says what to work on next, from your newest Shorts of the game picked at the top
(or of all games). It runs only when you press **Analyze**: choose how many videos (5 to 20, 10 by
default). It takes the public
Shorts with 30 views or more, needs 5 of them, and uses the numbers of the period selected at the
top. It shows:

- what to fix, and four scores against their targets (stayed, average viewed, likes and
  subscribers per 1,000), with the one in focus marked;
- **Do next** and **Why**, and how the score moved since the report before;
- **Based on**: how many videos, their dates, the period, and what the AI read.

The videos in the report are purple in the table, and its **Coach** column says Best, Weakest or
Analyzed. The coach follows the filters: it is shown with **Shorts** selected, and each period, game
and number of videos keeps its own report (with when it was last analyzed), so going back to one shows
it again. A **Refresh** brings new numbers, so the report of the period is cleared: press **Analyze**
again. The
targets and texts are in `config/coach.json` (in the built app, `_internal\config\coach.json`).

The two sentences come from the app's own local AI (the clip review model, offline). It compares
your best and weakest videos using what YouTube publishes about them: titles, descriptions,
hashtags, length, publish day and hour, numbers, retention and where the views came from. It never
sees a video or hears its audio, so it can say where people leave but not what was on screen, and
it can be wrong. Without the model you still get the scores and a standard tip. If Refresh says the
sign-in does not include reports, press **Reconnect** in Settings.

## Storage

Everything the app makes is in its `cache` folder. So that it does not grow for ever, when the app
starts it removes:

- the picture and sound index of a recording not used for 30 days (analyzing it again makes it
  anew, which takes longer; cuts and AI reviews stay)
- reels that YouTube has shown as public for 14 days (Upload then shows their thumbnail)
- analyses left by an older version, and half-downloaded files

Over the limit for recordings (2 GB), younger indexes go too, the oldest first. Reels not yet
public, your cuts, settings, sign-in and list of uploads are never removed. **Settings > Storage**
shows what is used, sets the limit or turns the clean-up off, and has **Clean now**.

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

The first analysis downloads the models (~5 GB) into `cache\`. A
recording that was analysed before opens almost instantly.

## Build the .exe

```
python tools\build.py                     # -> publish\, keeping its cache\
publish\GameplayAutoCut.exe --self-test   # checks the bundle; writes cache\self-test.json
```

The app is portable: everything it makes is in `cache\`, next to the `.exe`. Delete the
app's folder and nothing is left behind.

## What's inside

| Part | Used for |
|---|---|
| ffmpeg (imageio-ffmpeg) | decoding, cutting, encoding (NVENC on NVIDIA, else x264) |
| Whisper (faster-whisper) | speech and its language |
| CED (sherpa-onnx) | sounds: gunfire, engines, sirens, crashes, shouts |
| SigLIP 2 (ONNX Runtime, DirectML) | what the picture shows; menus, maps and pause screens |
| RapidOCR | text on screen ("A polícia está procurando você", subtitles…) |
| Qwen3-VL-4B (llama.cpp) | the AI review of the best moments, and the wording of the coach's suggestion |
| PySide6, QtAwesome | the window and its icons |
| google-auth-oauthlib | signing in to YouTube and uploading |

Tuning lives in `config/moments.json` and `config/shorts.json`; the game packs in `config/games/<id>/game.json` (add your own in `cache/games/<id>/`). The design notes
are in [`docs/ai-highlights/`](docs/ai-highlights/).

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

# Planning changelog

Records architectural decisions and open risks for the AI Gaming Highlights plan. Planning only —
no application code, dependency or model has changed.

---

## Revision 12 — 2026-11-29 — tabs, timeline, title language, minimum AI score

- **Window**: four tabs (Analyze, Clips, Select, Make reels) sharing one Session. Clips: zoomable timeline of the
  whole recording (moments yellow, the one being edited green, menus dark grey, score line, waveform), 2× back and
  forward, frame steps, Ctrl + wheel zoom anywhere, "Edit cut" (±0.5 s, at the playhead, drag the edges). Select:
  sortable table with preview; checked clips highlighted yellow everywhere. Short labels, details in tooltips.
- **Analyze** sets everything before the run: game, **language** of the AI's titles and descriptions (Auto-Detect =
  the language the player speaks; also limits the reaction words to that language) and **minimum AI score** (5–10,
  steps of 0.5). The recording plays in the tab once chosen.
- **No more top-N**: the AI reviews every candidate (`judge.review_all`) and motion is measured on every moment
  (`visual.motion.top` 0); only moments the AI scores at least the minimum are kept, unreviewed ones are dropped,
  "clipar agora" ones always stay. gta6-sample-01, English, minimum 6: 7 candidates reviewed in 29 s, 4 kept.
  Candidates still come from the detectors' peaks (at least `peaks.min_gap` 20 s apart, above `peaks.floor`).

- **Cut dead seconds removed** (asked by the user): the cut set in step 2 is final, so a short keeps all of it
  and only menus are taken out. It had removed 15 s of a hand-trimmed clip (12:37–12:52, a quiet walk around a
  wreck) and read as the audio cutting out. `keep_segments`, `trim` in shorts.json and the checkbox are gone.

- **Step 4 player** (`src/reel_player.py`): the still preview frame is replaced by a live 9:16 player. The
  recording plays through a QVideoSink and each frame is drawn with `shorts.plan`'s geometry (bars, zoom,
  offset, darkened fill; the blur is approximated by shrinking) or the follow crop (focus track worked out in
  the background, once per cut). It plays `pipeline.reel_pieces` — the teaser, then the clip with its menus
  jumped over — the same pieces the render cuts. Reel bar: teaser yellow, a mark at every jump (tooltip: what
  is left out), click/drag to seek. Keys: Space/K, ←/→ ±1 s, ,/. frames, Home. Captions are not drawn yet.
- **Rendered reels in the app**: "Rendered reel" plays the MP4 itself (looping); "Render this reel" renders
  just the one picked. A rendered reel stays ✅ while its cut is unchanged; `_titles.txt` lists every reel
  rendered in the session.

- **AI review prompt v5** (`src/moments/judge.py`), from the 33 v3 answers on the 2-hour stream: (1) the answer
  is written `what_happens` -> a critical `why` (what would make a viewer scroll away) -> `score` on a strict
  scale -> ... (v3 wrote the score first: "a sudden, violent ambush"
  got 3/10); (2) one second-by-second timeline replaces the separate lists: sounds with their confidence,
  what the picture looks like, the player's and the characters' words, subtitles and notifications, the
  detectors' strongest second and which frames were taken there; (3) 8 of the 16 frames are packed 0.4 s
  apart around the detectors' peak, the rest spread from second 0 (`burst_frames`, `burst_step_s`; v3 had one
  frame every 2-3 s, so a 1 s flip could fall between two); (4) the start of the action and the best moment
  are answered as frame numbers (v3's `action_starts_at` was 0 in 29 of 33 answers, so it never moved a clip).
  Frames are taken on a 0.1 s grid in one ffmpeg call per piece (`frames_at`).
- **Measured** on the 2-hour stream against the user's 3 reels (draft, one recording; one swapped rank moves
  p@5 by 0.2, so only big differences count). v3: p@5 0.60, nDCG@5 0.885, reels ranked 1/3/5. v4 (the four
  changes, an ordinary why): 0.40 / 0.498, 20 of 33 clips scored 7+ -- the richer input made everything look
  eventful. Same with the score written first (0.40 / 0.437, 22 of 33): the order was not the cause. v5 (critical
  why, strict scale): 0.60 / 0.853, reels 1/4/5, 4 of 33 at 7+, and its reasons catch detector mistakes. v5 +
  'Frame N' labels (`label_frames`): the truck's teaser lands on the flip (v5: plain driving), 12 answers move the
  start, but 0.40 / 0.384 -- off until more reels are labelled. No version placed cuts closer to the user's.
  The frame grab first passed -t as an output limit: with select dropping frames it was never reached and every
  clip decoded to the end of the file (15 min, CPU-bound); -t now limits the input. A review run is ~2 min.
- **Your reels are labels** (`src/evaluation/picks.py`): every render in step 4 writes its clips, as cut, as
  rating-3 moments of that recording in the evaluation set (split tune, status draft, whole recording
  reviewed). A re-render replaces its own label; hand-written labels are never touched.

- **Tab 2 editing**: hold the mouse wheel and drag to pan the timeline, anywhere and while a cut is edited
  (before, only the time ruler panned, and a left-drag on the clip band seeks or moves an edge). Save and
  Cancel sit at the far right of the edit row, green and red, with "● Not saved" / "No changes yet" beside
  them; right-clicking the timeline while editing offers Save cut / Cancel edit too.

- **Prompt v6: loudness and motion in the AI's timeline.** The optical flow measured on every moment (10/s) is
  kept per second (`Moment.motion_track`, raw px/frame) and the level in dB per second goes to the review. Both
  are flagged only where they stand out from the clip itself (`loud +N dB` at 4 dB over the clip's median,
  `motion xN` at 2x its median scene motion, `camera xN` at 3x): on a fixed scale ordinary driving read as
  maximum motion every second. On the truck clip the flip second reads `motion x3.6 · camera x7`, the barrier
  hit 5 s earlier `motion x2.7 · camera x6`; this game's mix is flat, the crash only +5 dB.

- **Perception audit** of the 33 v6 answers on the 2-hour stream (each `what_happens` checked against 24 frames
  of the window it saw, and its timeline): 28 right in essentials, 3 with a wrong detail (a barrier called a bridge
  support, a car hit called a tree), 2 wrong about the key event: one invented a van flipping, one repeated the
  image detector's "building collapsing" for a meditation's magic effect. A gunfight and an off-screen explosion
  that the frames do not show were right (subtitles, notifications, +22 dB). Perception is not what limits the
  ranking on this recording; misleading detector labels are a source of the errors there are. v6 ranks the
  user's reels 2/3/4 (p@5 0.60) and its teaser for the truck lands on the flip.
- **Fixed: answers 10 s early when a clip's lead-in was all menu.** The window's one gameplay piece then starts
  after the window, but only two or more pieces were remembered, so the AI's seconds (teaser, start of the
  action) counted from the window start; the dossier also named the wrong second 0. Cached answers are healed
  when applied (`_heal`). Two of 33 clips on the stream were affected.
- **Fixed: a reopened recording ranked differently.** The two-by-two comparisons ran only when the model was
  started for new reviews, so with every answer cached they were skipped although cached too. They always run
  now; the model starts only for a comparison that is not cached.

- **Prompt v8: "a building collapsing" hidden from the AI; answers no longer drift.** Asked: show only confident
  "looks like" labels. Measured instead of guessed: confidence does not separate right from wrong. "A building
  collapsing" was wrong 11 of 11 times at up to 1.00 (menus, blur, flashes, camera swirls) while the right labels
  (car flipping, gunfight, helicopter, water) sat at 0.61-0.85, so a cut at 0.8 keeps 7 wrong and drops most right
  ones. `judge.hide_concepts` keeps such concepts out of the AI's timeline and the detectors' one-liner (they
  still find moments). v6 already doubted the label 5 times of 6; hidden, the one it swallowed ("meditated then
  building collapsed") is gone. The A/B also showed that scores changed on clips whose input had not: llama.cpp's
  prompt cache carried the previous request's state into the next, so one clip's new prompt moved the scores of
  those reviewed after it. `cache_prompt` is off now: hiding vs showing changed 0 of the 22 clips without the label,
  and a repeated run gives identical answers. User's reels with v8: 2/3/8 (p@5 0.40, nDCG@5 0.531) -- the third
  reel scores 7 but loses four two-by-two comparisons in a row (4 small frames and the titles each) and sinks.
  The same answers without the comparison pass: 3/1/4, p@5 0.60, nDCG@5 0.906 (best yet; v3 0.885). Not changed:
  `rerank_top` stays 8 until decided.

- **Fixed: every reel started mute in VLC** (sound for half a second, mute again, back at ~2 s). `loudnorm` (3 s
  look-ahead) handed on its first ~2.5 s with squeezed timestamps: 117 AAC packets of 1024 samples stamped 1
  sample apart. ffmpeg decodes them in order, so the audio measured continuous; VLC follows the timestamps and
  dropped them as late. All 6 reels of the 2-hour stream had exactly 117. The audio is restamped from the sample
  count after loudnorm (`asetpts=N/SR/TB`); a test renders a reel and checks the packets follow 1024 apart (it
  fails without the fix). This was also part of the "muted parts" first reported: the check then decoded the
  audio with ffmpeg and missed it.

## Revision 11 — 2026-11-29 — menus cut out (GTA 6), game picker

Asked by the user: a quick pause or map check in the middle of the action must not stop the software from seeing
it as one good moment. Decisions: on by default; the game is picked in step 1 (GTA 6 / Other game); games without
a detector keep the zero-shot menu score as before; menus up to 60 s are joined over, longer ones are walls; the
short cuts exactly at the menu. What counts as a menu: pause (every tab), map, settings, loading and save screens
and their fades. HUD, weapon wheel, car options, phone, shops and minigames are gameplay.

- **Menu detector** (`src/moments/menus.py`, `tools/menu_detector.py`, `config/menus/gta6.npz`, 4.6 KB): logistic
  regression on the SigLIP 2 frame embeddings already computed (no extra analysis time), median per second,
  hysteresis (enter 0.8, stay 0.5), min 1 s, gaps ≤ 2 s filled. Trained on three menu recordings (train split,
  menu labels drawn at 1 frame/s); regularisation chosen by leave-one-recording-out at ≥ 99 % precision.
  **Held-out `gta6-sample-01`: precision 100 %, recall 98.6 %, 8/8 menu spans, 0 s of gameplay cut** (edges ±1 s
  not scored). The zero-shot score it replaces: 68 % / 73.6 % precision — it took the weapon wheel and the car
  options for menus. Labels are drafts (claude-draft) until reviewed.
- **Gameplay timeline** (`src/moments/timeline.py`): menu seconds are taken out before baselines, smoothing,
  peaks, windows, onset and lead-in; moments are mapped back afterwards. The models still run on the whole
  recording (caches unchanged); their per-second outputs, words, OCR events, markers and frame embeddings are
  condensed. Novelty is zeroed for 3 s after each join, and the first second after a menu takes the lower of its
  neighbours on every curve: the menu closing (blurred fade, unpause swoosh) read as "much louder than usual" and
  made peaks of its own.
- **AI review**: frames only from the gameplay pieces, seconds counted in gameplay, answers mapped back through
  the pieces; the cache key names the menus inside a clip, and other games get their own cache file. The game
  name comes from `config/games.json` (`judge.game` removed from moments.json).
- **Shorts**: menus inside a clip are cut exactly at their edges, then dead seconds inside each piece; the teaser
  is never a menu second. Step 3 skips menus while looping and draws them grey on the range bar; lengths count
  gameplay only.
- **Evaluation**: new metric `menu_in_top10_s` (labelled menu seconds left in the top-10 shorts); predictions
  record the menus each one cuts.
- **Measured on `gta6-sample-01`** (draft labels, one recording: indicative only), menus kept vs cut:
  p@5 20 % → 40 %, nDCG@10 0.27 → 0.33, recall 40 % → 40 %, menu left in the top 10 19.5 s → 2 s, suggestions
  peaking inside menus 7.7/h → 0, 11 → 7 moments. The clip at 04:28 with a 12 s map check inside was reviewed
  3/10 ("Quase quebrou o quadriciclo", 9 s of map on screen) and is now 8/10 ("Pegou na água e fugiu de moto",
  35 s of gameplay, the map cut). The two pauses at 08:36/08:55 and the map at 12:45 no longer create moments
  of their own. Remaining: 2 s of pause at 15:12 (the detector starts the last span 2 s late).

## Revision 10 — 2026-11-23 — clean audio, jump cuts; where the time goes

**Shorts** (`src/composer.py`, `config/shorts.json`):
- **Loudness**: every short is normalised to −14 LUFS / −1.5 dBTP (`loudnorm`), the level the platforms play
  at. Measured: −15.1 LUFS on a test short (single-pass loudnorm lands ~1 LU under).
- **Ducking**: when the player's microphone has its own track, the game ducks under it (sidechain compressor,
  threshold 0.01, ratio 8 → the game drops ~9 dB while you talk; measured −29.7 → −38.5 dB) and the voice
  gets a light FFT denoise.
- **Cut dead seconds** (step 4 checkbox, on): runs of ≥ 3 s below 25 % of the clip's own peak with nobody
  talking become jump cuts (0.5 s kept each side, 20 ms audio fades); never the first/last 2 s, never ±3 s
  around the peak/teaser, never below 12 s. GTA-6: 4 of the top 10 clips lose 4–7 s (the bridge jump loses
  the wait at the railing). Captions follow the cuts.

**Speed — measured, cold, 2-hour stream (523 s):** OCR 228 s (44 %), vision 139 s (27 %), AI review 93 s
(18 %), transcription 33 s (6 %), the rest 30 s. Findings:
- OCR is 81 ms/frame on DirectML (detection 43, recognition 38), ~2,800 frames: around-action reach covers
  79 % of the stream; shrinking it saves little and loses outcome texts (reach 8 s: 69 %, 5/7 kept).
  Native-size detection: −12 %, 7 % fewer texts. Models are already the small PP-OCRv6 ones.
- Running OCR and vision together: two DirectML sessions in one process crash; with a shared GPU lock the
  total is unchanged (428 s vs ~435 s) — both stages are GPU-bound.
- AI server start is 3 s; batched Whisper would save at most ~20 s.
- → Remaining real gains need less GPU work (e.g. vision at fewer frames per second away from candidates),
  which trades against the 10 fps precision the user asked for. Not changed.

## Revision 9 — 2026-11-23 — result improvements (hook, captions, markers, framing)

Asked by the user: "todas as melhorias de resultado (do 1 ao 8)". Decisions: optional teaser; captions for the
player's voice + the game's dialogue; test 4B vs 8B and keep 8B only if clearly better; a voice marker
"clipar agora" that the AI also reviews and scores.

1. **Hook**: clips open 2 s before the action (`onset.pre_roll_s` 5 → 2; judge `pre_roll_s` 3 → 1.5). Optional
   **Teaser** (step 4): the short opens with 1.5 s around the AI's `best_moment_at`, kept inside the clip.
2. **Length**: `clip.max` 45 → 35, `ideal` 22 (Shorts retain best at 15–35 s).
3. **Captions** (step 4, on by default; `src/captions.py`, libass): the player's words big at the bottom, 4 words
   at a time, the one being said in yellow; the game's subtitles (OCR) boxed at the top.
4. **Judge sees 16 frames** (448 px) instead of 8 (512 px), to place the start.
5. **Titles**: prompt with good pt-BR examples (never reused), then a bubble pass comparing the top 8 two by two.
   **4B vs 8B** on the 2-hour stream (33 reviews each): 8B 124 s vs 4B 92 s; 8B's Portuguese is more natural but
   it ranked the bridge jump 8th (4B: 2nd), copied a title example twice, and needs +5.8 GB → **4B stays**
   (`judge.model`, "8b" selectable). Judge cache key carries the prompt version.
6. **Scene cuts**: consecutive 10 fps SigLIP embeddings with cosine < 0.8 are shot changes; start/end snap to one
   within 1.5 s.
7. **Follow the action** (Adjust framing → Mode): full-height 9:16 crop whose x follows local motion (flow the
   camera does not explain, HUD masked), smoothed 1.5 s, as a piecewise ffmpeg crop expression.
8. **"clipar agora" marker**: matched in the transcript (fuzzy: clipa/clip/clipe a gora/clicar…); suspicious words
   in English passages are re-heard in Portuguese. Each marker makes a clip ending just before the phrase,
   starting where the action did (≤ 30 s), kept through overlaps, always AI-reviewed and scored; card shows
   "MARKED" and "You said 'clipar agora' at mm:ss". Words cache → `words-v3.json`. Test with the Windows pt-BR
   voice mixed into GTA-6.mp4: "Clipar agora." found; "Nossa, que salto! Clipar agora." was heard as "E para
   agora" and missed (not matched on purpose: too common a phrase).

Rendering moved to `src/composer.py` (`pipeline.make_shorts`): one ffmpeg call per short with teaser concat,
all audio tracks mixed, captions, bars or follow mode. A 20 s short renders in ~3 s with NVENC.

## Revision 8 — 2026-11-23 — usable MVP for GTA 6 (offline)

Scope decided with the user: GTA 6 only for now; fully offline; no camera; the player's voice may or may not be
there and must be **detected, never asked**; skipped for now: learning from the user, Twitch chat, other games.

- **Step 3 bar**: clicking/dragging the green bar seeks playback inside the clip; bounds change only with the
  Start/End ±1s buttons.
- **Clip starts** (user: "some cuts start already in the action"): start where the action starts (walk back
  through gunfire/engines/sirens/crashes/picture/loudness, pauses ≤ 5 s, then 5 s pre-roll, clip up to 45 s),
  never open or close on a menu run (≥ 3 s), drop clips squeezed between menus. Verified on the 2-hour stream:
  the chase-and-rollover at 24:30 now opens at 24:19 instead of 24:36.
- **GTA 6 concepts** (`config/events.json`): crash/rollover, vehicle fire, helicopter, arrest, motorcycle stunt
  (+ collapse, kept for later). Checked on the stream: rollover 24:33, night crash with fire 47:54, helicopter 32:25
  correct; "collapse" fires falsely in GTA (weapon wheel) — it carries no label rule.
- **OCR** (`src/moments/ocr.py`): RapidOCR 3.10 (Apache-2.0, PP-OCRv6 bundled) on DirectML at a fixed 960×540,
  51 ms/frame; reads accented Portuguese correctly. Reading every 2 s of a 2-hour file took 6 min, so only seconds
  with speech or near action are read (menus never). GTA 6 pt-BR HUD gives: "A polícia está procurando você"
  (**wanted → chase start**, used to open chase clips), "Fugiram" (police radio → **escape**), plus missions;
  no "WASTED" in the sample stream. Installed `--no-deps` (`requirements-ocr.txt`) so it cannot replace
  `opencv-python` or `onnxruntime-directml`.
- **Voice, detected** (`src/moments/voice.py`): extra audio tracks are sampled with Whisper's VAD (the one with
  speech is the mic). On one mixed track, every Whisper passage gets its own language check and passages in
  another language are transcribed again in it; with `game_language: en` (GTA 6), non-English speech is the
  player. Subtitles were tried first and failed (51 % "player speech" on GTA-6.mp4, which has none: subtitles are
  missed at 0.5 fps and street chatter has none) — they remain the fallback. Results: GTA-6.mp4 "no speech outside
  the game's language"; PORCO-DIO.mp4 (Italian) "you talk". With no player voice, speech/keyword signals are off
  and the shout/laughter signal is halved.
- **AI review** (`src/moments/judge.py`): llama.cpp **b12645 Vulkan** `llama-server` as a separate process
  (MIT, 39 MB, SHA-256 pinned) + **Qwen3-VL-4B-Instruct Q4_K_M** (Apache-2.0, 2.5 GB + 0.45 GB projector, revision
  pinned). Per candidate a dossier (8 frames from 10 s before the clip, player words, game dialogue, subtitles,
  HUD notifications, detector explanation) → JSON (score 0–10, event, pt-BR title and description, where the
  action starts). Final score = 0.6 × AI + 0.4 × detectors; the start moves to where the AI says the action begins
  (−3 s) when that stays inside the window. Reviews = 1 per 2.5 min of recording (10–60), strongest first, cached;
  **Use what we have** stops it. GTA-6.mp4: 10 reviews, bridge jump 9/10 ("Jogador e amigo saltam de ponte em
  rio…"), dull drives 3/10.
- **Step 4** writes `<recording>_titles.txt` with each short's AI title and description.
- `VVideo.exe --self-test` also reads "WASTED" through OCR and starts the AI runtime; passes on the frozen build.
- Measured on the 2-hour stream (1080p30 H.264, cold): transcription + OCR ≈ 5 min (OCR read 93 % of the
  recording: speech and action cover most of a GTA session), vision ≈ 2 min, AI review of 34 candidates ≈ 1 min
  (~2 s each on the RTX 4080) — about 8 min in all; re-analysis from cache 1 min 23 s. OCR found 5 "wanted"
  notifications and 1 escape. Top 5: chase ending in a rollover (24:19), truck rollover (11:40, AI 9/10), police
  chase (19:00), crash with the car on fire (47:38), machine-gun fight (15:37). AI titles are useful but not always
  idiomatic Portuguese ("Caminhão Sobe Ponto de Destruição!").

## Revision 7 — 2026-11-23 — M3 implemented (visual detection)

- `src/moments/visual.py`: per-second concept logits (max over the 10 frames of each second), **relative** curves
  (logit − 120 s rolling median, above `floor`) **gated by presence** (absolute logit ≥ −5 → 1 at −3). Without the
  gate "police cars chasing a car" fired on every GTA drive. Semantic novelty (1 − cos to the previous 10 s) is a
  separate curve. Menu/map/pause detector: (non_gameplay − ordinary) logit margin, AUC 0.914 on the GTA-6 draft
  menu spans (non_gameplay alone 0.840); at margin ≥ 1, precision 0.77 / recall 0.78.
- Fusion: new `vision` curve (strongest event concept, menus removed) at **weight 0.25**; `novelty` at **0** (it lowered
  nDCG@10 on the draft set); score multiplied by (1 − 0.9 × menu); peaks that are ≥ 0.75 sure to be a menu are dropped.
- `src/moments/motion.py`: DIS optical flow on the top 20 moments (decoded grey, 320 px, 10 fps), RANSAC similarity
  model = camera motion, residual = local motion, static-HUD mask. Calibration: the 90th-percentile residual was
  noise (16 px/frame on a parked-car scene); the **median** residual separates — meditation 0.2, driving 0.3, the
  bridge jump 5.6, a The Finals gunfight 7. Evidence only from (local − 2) / 6 ≥ 0.5; never labels on its own.
- Labels: rules are per signal `[min_value, min_seconds]`; new label `unusual` (see:water); **event labels take
  precedence over `reaction`**; **picture-only labels are capped at "low"** unless sound, speech or motion agree;
  `escape` rule implemented, **off** (no reviewed chase data to prove it).
- Bounds: picture-led moments start `lead` (8 s) before the concept's run begins, stepping over dropouts up to
  3 s (the murky underwater frame read as a "menu" for 3 s). Same-label moments that nearly touch are merged;
  same-label look-alikes (cos > 0.95) dropped.
- UI: step 3 curve greys menus/maps/pause; summary says how much was left out; new type 🌀 unusual; explanations
  include "looks like …", "sudden change on screen", "fast movement in the scene".
- Measured on GTA-6: the bridge jump — missed by the audio detector — is now **#1**, "Unusual (water) — looks like a
  person jumping into water, much louder than usual, sudden change on screen", high confidence, 03:57–04:27 (the
  fall is at ~04:00). 1:55 of menus and maps detected; 3 menu peaks dropped. Re-analysis of a cached recording: ~8 s.
- **Gate: not passable yet.** On the single draft-labelled recording, relevance did not move (p@5 40 %, p@10 30 %,
  recall 60 % at every vision weight tried; nDCG@10 0.45 → 0.42; strict recall 0.40 → 0.20 — one moment out of five).
  The draft label for the jump (03:40–04:10, drawn from 5 s contact sheets, including the dare beforehand) is
  matched to the neighbouring "prank" truth instead, which is a label-quality problem as much as a detector one.
  **Decision D35:** keep vision on by default (qualitatively clearly better, no labelled evidence against it) and
  re-run the gate as soon as reviewed labels and a holdout recording exist. Reverting is one config line
  (`weights.vision: 0`).
- M3b (X-CLIP comparison) not run: it is a separate, dev-only experiment.

## Revision 6 — 2026-11-23 — M2 implemented (vision foundation)

Decisions (all measured on the target machine unless marked):

- **D27 — sampling at 10 frames/s** for the whole recording (user decision; plan said 1–2 fps dense + 4–8 fps
  adaptive). Cost measured below; `cpu_fps` = 2 on machines without a usable GPU. Configurable in
  `config/moments.json` → `vision`.
- **D28 — model:** `google/siglip2-base-patch16-224` (Apache-2.0, confirmed from the repo's own metadata), image tower
  only, as the `onnx-community` ONNX export pinned at revision `ba1f3b0`, fp16 file (186 MB, SHA-256 checked).
  **No PyTorch anywhere** — the text tower runs once in the dev tool `tools/build_prompt_bank.py`.
- **D29 — runtime: ONNX Runtime DirectML 1.24.4** replaces the CPU `onnxruntime` wheel (option B of
  MODEL_EVALUATION §7.3). Throughput, batch 64: CPU 22 img/s (fp32) / 18 (fp16); **DirectML 312 (fp32) / 726 (fp16)**;
  CUDA EP (`onnxruntime-gpu` 1.26 with pip CUDA/cuDNN) **failed** to initialise cuDNN and fell back to CPU. DirectML
  needs no CUDA DLLs and works on any DX12 GPU. CED (sherpa-onnx's own ORT), Whisper's VAD (now on the DirectML wheel's
  CPU provider) and the vision model were verified together in one process (risk R3 closed on this machine).
- **D30 — preprocessing:** ffmpeg `format=rgb24,scale=224:224:flags=bilinear` (RGB conversion **before** resizing).
  Against the reference PIL bilinear: pixel MAE 0.07–0.10/255, embedding cos ≥ 0.9993 on 4 GTA-6 frames
  (resizing in YUV first gave 0.976–0.997). DirectML fp16 vs CPU fp32 embeddings: cos 1.0000.
- **D31 — tokenizer:** Gemma `tokenizer.json` pads to 64 and appends EOS, but does **not** lowercase ("A Photo" and
  "a photo" differ) — the bank builder lowercases explicitly. `logit_scale` = exp(4.72445) and `logit_bias` = −16.77172
  read from the Google checkpoint's safetensors header at revision `75de2d5`.
- **D32 — decode policy (M2b):** 10 fps pipeline, 60 s samples, CPU vs NVDEC: H.264 3440×1440p60 12× vs 6× realtime,
  HEVC 5× vs 12×, **AV1 0.8× vs 5.6×**; 1080p: H.264 72× vs 31×, HEVC 37× vs 40×, AV1 4.7× vs 25×. → `decode: auto`
  uses NVDEC for HEVC/AV1 when an NVIDIA GPU is present, the CPU otherwise.
- **D33 — prompt bank** `config/events.json` → `config/events.npz` (24 prompts, 8 concepts), carrying the image encoder's
  SHA-256 and the events.json hash; the app refuses a mismatched bank.
- **D34 — `VVideo.exe --self-test`** writes `VVideo-data/self-test.json` (ffmpeg, ORT providers, a real vision
  inference, prompt bank, sound model, Whisper runtime). Passed on the frozen build on the target machine.

Measured: GTA-6 (15:32, 1080p30 H.264) visual pass 9,318 frames in 19 s (481 frames/s, decode-bound); 60 s of
3440×1440p60 AV1 in 10.5 s, H.264 in 4.8 s. Cache: ~14 MB per 15 min at 10 fps (float16).

Sanity check against the draft GTA-6 labels (per-second concept scores, no tuning, indicative only): bridge-jump
`water` AUC 0.97 — the 5 highest seconds of the whole video are 04:05–04:20, the moment the audio detector missed;
`vehicle` vs driving stretches AUC 0.92; `non_gameplay` vs menu spans AUC 0.83.

Not affecting the moments yet: the embeddings are cached and reported (step 2 log, step 3 summary); M3 fuses them.

Still open: clean-environment validation (no-GPU VM, NVIDIA driver-only profile) — run `VVideo.exe --self-test` there.
New risk **R15**: onnxruntime-directml is pinned at 1.24.4 (DirectML is in maintenance upstream); CUDA EP remains a
fallback to revisit if DirectML stalls.

## Revision 5 — 2026-11-23 — M1 implemented (audio labels)

- CED now keeps all 527 class probabilities per second (`sounds.npz`, float16, ~4 MB/hour); sound groups
  (`reaction`, `gunfire`, `explosion`, `vehicle`, `siren`, `crash`) are defined by AudioSet class name in
  `config/moments.json` and can change without re-listening. A test checks every name exists in the model.
- New relative curves `vehicle`, `siren`, `crash`, at **weight 0** (`engine.fuse` ignores zero-weight curves, so
  relevance is identical to the baseline — verified on the evaluation set and by a unit test). On the draft GTA-6
  labels, weights 0.2–0.3 lowered p@10 (30 → 20 %) and recall (60 → 40 %), so they stay at 0 until reviewed data
  says otherwise.
- Every moment gets `label` (combat / vehicle / destruction / reaction / unlabelled), `label2`, `level`
  (low / medium / high — not a calibrated probability), `label_score`, `evidence` and a one-line `explanation`
  (`src/moments/labels.py`, rules in `config/moments.json`).
- UI: step 3 cards show the type, a **Type** filter with counts, and the explanation with its level under the
  player; step 4 lists each clip's type. `find-moments.py` prints label and explanation.
- Gate (draft labels, 1 recording — indicative only): relevance unchanged; classification on matched moments went
  from 0 % labelled to: reaction P 80 % / R 67 % (n = 6), vehicle 1/1; 25 % left unlabelled.
- Old analysis caches (`sounds.json`) are not reused: the first analysis of a recording after this update re-runs
  the sound model (seconds), Whisper's cache is kept.

## Revision 4 — 2026-11-23 — app restructured as a four-step auto-clipper

- Decision **D26**: the app is one guided flow — 1 Video → 2 Find clips → 3 Pick clips → 4 Make shorts — in
  `src/gui.py` (window, non-clickable step header) and `src/steps.py` (the steps). Steps advance themselves;
  Back / New video / Cancel are the only ways around.
- Step 4 cuts and reframes in one encode (`pipeline.clip_shorts`), so cuts are exact (no keyframe snapping);
  `pipeline.preview_clip` renders the vertical preview; framing is adjustable in a dialog with live preview.
- The "Make shorts" folder converter and the "Moments" tab are gone from the window (`make-short.py` keeps the
  converter on the command line).
- D25 refined: **user-facing** features ship with UI in the app; evaluation is **developer tooling** and stays out
  of the app and the `.exe` (`python tools/evaluate.py --gui` opens its window, now `src/evaluation/window.py`).

## Revision 3 — 2026-11-23 — M0 implemented

- Decision **D25**: every feature ships with UI in the app; the user tests only through the window.
- Evaluation code lives in the app package `src/evaluation/` (`dataset.py`, `metrics.py`, `runner.py`) and is shared by
  the new **Evaluation tab** (`src/evaluation_tab.py`) and `tools/evaluate.py`. Also `tests/test_evaluate.py`,
  `eval/splits.json`, `eval/labels/`, `docs/ai-highlights/labelling-guide.md`.
- Evaluation folder: repo `eval/` from source, `VVideo-data\eval` in the `.exe`, selectable in the tab; relative
  recording paths resolve against the folder's parent.
- Baseline frozen in `eval/baseline/` from the current audio-only detector on `GTA-6.mp4` (example recording,
  split `tune`, **draft** labels written from 5-s contact sheets + transcript, not watched with sound).
- Reproducibility checked: re-scoring saved predictions and a full re-analysis without cache give identical metrics.
- Finding: on this recording the "speech" and "keywords" signals fire on **game dialogue** (single mixed audio track,
  no player microphone), so the detector ranks NPC arguments first and misses the best visual moment (bridge jump).
  New risk **R14**: recordings without a separate mic track turn the reaction/keyword signals into dialogue detectors.

## Revision 2 — 2026-11-18 — architecture review corrections

### Decisions

| # | Decision | Rationale | Where |
|---|---|---|---|
| D1 | SigLIP 2 remains the visual encoder **candidate**, not a settled choice; adoption requires the M2c validation checklist (pinned revision, tokenizer: Gemma, 64 tokens, `max_length` padding, explicit lowercasing; preprocessing parity; ONNX parity) | Tokenizer config of the checkpoints can bypass lowercasing; preprocessing/export errors produce plausible but wrong scores | MODEL_EVALUATION §9 |
| D2 | Precomputed text embeddings are a **versioned artefact** (`config/events.npz`) carrying checkpoint revision, encoder SHA-256, tokenizer hash, `logit_scale`/`logit_bias`, prompt-file hash; runtime refuses mismatches | Silent drift between image encoder and text embeddings is undetectable from the output | MODEL_EVALUATION §9.5, ARCHITECTURE §9 |
| D3 | Image–text similarity is a **feature, not event recognition**; labels need temporal persistence plus a second modality or OCR, and abstain otherwise | A still frame cannot show what happened | ARCHITECTURE §6.0 |
| D4 | New experiment **M3b: X-CLIP vs pooled SigLIP**, dev-only, with an explicit adoption rule | Test temporal video–text modelling instead of assuming either way | MODEL_EVALUATION §10, IMPLEMENTATION M3b |
| D5 | Sampling = dense 1–2 fps over the whole file + **adaptive 4–8 fps** inside top-N candidate windows | Fine temporal detail where it matters at a cost independent of recording length | ARCHITECTURE §6.1 |
| D6 | **Semantic novelty** (embedding change) and **motion** (optical flow) are separate modules and curves | They answer different questions and fail differently | ARCHITECTURE §6.2 |
| D7 | Motion split into **camera vs local** (RANSAC affine on DIS flow) with a static-HUD mask; motion never labels alone | Player camera movement dominates raw flow in FPS/TPS games | ARCHITECTURE §6.3 |
| D8 | Temporal context only through **named rules with visible inputs**, auto-disabled below precision 0.6 / 10 occurrences on `tune` | Avoid narrative assumptions such as "calm after a chase = escape" without evidence | ARCHITECTURE §6.4 |
| D9 | Separate metric sets for **relevance** (precision@k, nDCG@k, temporal recall) and **classification** (per-label/per-game P/R/F1 on matched moments, abstention), plus **calibration** (ECE, Brier, reliability) | Ranking quality and label correctness are different failures | DATASET_RESEARCH §5 |
| D10 | Splits by **whole recording**: train / tune / holdout, fixed in `eval/splits.json`; holdout only at gates | Prevent temporal leakage and tuning on test data | DATASET_RESEARCH §4.2 |
| D11 | Relevance ratings 0–3; graded via nDCG, binary at ≥ 2; second annotator on ≥ 1 h per game with weighted κ | Relevance is subjective and must be measured as such | DATASET_RESEARCH §4.3–4.5, §5.1 |
| D12 | **No per-label calibration below 30/30 examples**; shared calibrator up to 100/100; otherwise low/medium/high levels | Small-sample calibrators overfit | ARCHITECTURE §7 |
| D13 | Every detection change must beat the **frozen audio-only baseline on holdout** (bootstrap CI over recordings, or consistent across all holdout games while holdout is small) | Require measurable improvement, not anecdotes | DATASET_RESEARCH §5.4, IMPLEMENTATION gates |
| D14 | Dataset collection is **incremental (P1–P4)**: The Finals first (4 recordings, ~3–4 h), then WarDogs, a driving stand-in, then GTA VI when footage exists — reaching 10–15 h by P3 | Reconciles "3–5 recordings" with "10–15 h"; keeps all targets in scope | DATASET_RESEARCH §4.4 |
| D15 | Three label kinds — **evaluation**, **training**, **weak** — never mixed; weak labels never used as negatives | Prevent contamination of metrics | DATASET_RESEARCH §4.1 |
| D16 | **Unreviewed or un-cut moments are never negatives**; only explicit 👎 / "wrong label" (the latter only for that label) | Absence of action is not a judgement | DATASET_RESEARCH §4.1, IMPLEMENTATION M4 |
| D17 | kNN activates at ≥ 5 positives + 5 explicit negatives per label (≥ 2 recordings); logistic at ≥ 30 + 30 (≥ 3 recordings); bounded adjustment | Defined minimums; small evidence cannot override strong signals | DATASET_RESEARCH §6.2 |
| D18 | Personalisation evaluated by leave-one-recording-out and held-out learning curves | Prove gains on recordings whose feedback was not used | DATASET_RESEARCH §6.3 |
| D19 | Feedback and feature vectors stay **local**; the "opt-in sharing" idea from revision 1 is removed | Privacy; no upload path | ARCHITECTURE §9, DATASET_RESEARCH §6.1 |
| D20 | ONNX Runtime source identified: CPU `onnxruntime` 1.32 is required by **faster-whisper** (Silero VAD, used via `vad_filter=True`); sherpa-onnx carries its own `onnxruntime.dll`; CTranslate2 4.9 carries `cudnn64_9.dll` | Needed before any packaging decision | MODEL_EVALUATION §7.1 |
| D21 | Packaging decided by measurement in **M2a** in the order D (CPU only) → A (`onnxruntime-gpu` 1.26.x, CUDA 12.8, replacing the CPU wheel) → B (DirectML) | CPU/GPU ORT wheels overwrite each other; ORT ≥ 1.27 targets CUDA 13 while CTranslate2 is on CUDA 12 | MODEL_EVALUATION §7.2–7.3 |
| D22 | **Clean Windows environment validation** (no-GPU VM; driver-only NVIDIA profile) is an acceptance criterion in M2a and M8; `--self-test` flag planned | The dev machine hides missing-DLL problems | MODEL_EVALUATION §7.4 |
| D23 | Decode default is **CPU unless measured otherwise**; M2b benchmarks CPU vs NVDEC across H.264/HEVC/AV1 and resolutions | Measured: CPU 16–86× realtime vs NVDEC 5.6–30× on H.264 here | PERFORMANCE §1, IMPLEMENTATION M2b |
| D24 | Estimates revised: prototype ~6–7 weeks (was 5–6), MVP ~14–18 weeks (was 13–17) | Runtime spike, validation, adaptive pass and evaluation rigour added | IMPLEMENTATION Totals |

### Unresolved risks

| Risk | Impact | Mitigation / when resolved |
|---|---|---|
| R1 ORT CUDA-12 availability: docs contradict each other on CUDA-12 builds after 1.26 | Could force CUDA 13 next to CTranslate2's CUDA 12, or pin an ageing ORT | M2a: check PyPI files; fall back to D or B |
| R2 `onnxruntime-gpu` replacing the CPU wheel while faster-whisper declares `onnxruntime` | pip may reinstall the CPU wheel and silently remove CUDA EP | Constraints/post-install step; startup check that CUDA EP is listed when expected |
| R3 Two ORT copies in one process (sherpa-onnx's DLL + Python ORT-GPU) | DLL clash or crash on load | M2a test; fallback B or C |
| R4 SigLIP 2 licence confirmed only via secondary sources | Shipping risk | Check exact pinned repo before M2c completes |
| R5 Zero-shot concept scores may not transfer across art styles | Labels stay at low precision | Relative scoring, abstention, auto-demotion of failing labels |
| R6 Rule-defined events (kill/death/victory) may remain unreliable without profiles | Reduced feature parity with Eklipse | OCR (M6), optional profiles (M9) |
| R7 Camera-motion separation fails in parallax-heavy scenes | Noisy motion curve | Motion never labels alone; measured per label in M3 |
| R8 Small holdout (P1: 1 recording) gives wide CIs | Gates may be inconclusive early | Consistency-across-games rule; grow holdout in P2–P3 |
| R9 Annotation effort (20–30 person-hours) and rater subjectivity | Delays; noisy ground truth | Phased collection; second annotator; κ reported |
| R10 No GTA VI footage yet; WarDogs footage must be supplied | Target-game claims untested | P2/P4 phases; holdout-first for unseen games |
| R11 X-CLIP ONNX export feasibility unknown | Even a winning experiment may be costly to ship | Only attempted if M3b decision rule passes |
| R12 HEVC/AV1 recordings not yet benchmarked | Decode policy may differ by codec | M2b matrix |
| R13 Download size grows beyond today's ~3 GB first run | User friction | Base encoder default; optional models; sizes shown before download |

---

## Revision 1 — 2026-11-18 — initial plan

Initial five documents: architecture, model evaluation, dataset research, implementation plan,
performance plan; measured decode throughput on the target machine.

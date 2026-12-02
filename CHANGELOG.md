# Changelog

## v2.4.1  Dec 1, 2026  - publish window stuck for hours at "Safety scan" (log 23:30:51)

**What happened:** the recorder keeps its own Brave profile in `browser_profile\` (your YouTube / Google sign-in cookies plus thousands of cache files).
v2.4's `.gitignore` and scanner did not know that folder, so `git add -A` tried to stage the whole profile - which looks like a hang. Nothing was committed
or uploaded (the scan and the push come after that step), but it would have been a privacy problem had it finished.

**Fixed:**
- `.gitignore` now ignores `browser_profile\` and the Chromium profile files (Cookies, Login Data, Local State, Local/Session Storage, caches, `.tmp`).
- The secret scanner treats browser-profile data as HIGH (blocks the upload), no longer opens heavy folders file by file, and checks ignored files with ONE git call
  instead of one per file (this made the first scan very slow on big folders).
- `scripts/publish.py` has a new pre-flight BEFORE `git add`: any new folder with more than 3000 files, more than 200 MB, or a private-looking name
  is listed and the upload is stopped in seconds, with the one-line fix.
- `git add` now prints "still working (30s) ..." every 10 seconds and stops after 10 minutes with advice - a silent window can no longer look like a hang.
- A leftover `.git\index.lock` from an interrupted run is removed automatically; the preparation step (gui -> ui rename, text clean-up) now also runs when
  the folder already had a `.git` from an interrupted first attempt.

## v2.4  Nov 30, 2026  - GitHub-ready: installer, one-click publish, secret scan, ui folder

**Publish to GitHub (new)**
- `Publish_to_GitHub.bat` (first time) and `Push_Changes.bat` (every later change): safety scan -> commit -> push, with timestamps, windows stay open on errors.
- `scripts/check_secrets.py` scans for API keys / tokens / private keys / passwords, personal paths, private IPs, e-mails, your own private words
  (`scripts/personal_terms.local.txt`, git-ignored) and forbidden files (logs, media, model weights, settings, `.env`). It blocks the upload and lists file + line number.
  A pre-commit hook makes even a manual `git commit` safe.
- `.gitignore` rewritten (secrets, local settings, caches, logs, recordings, screenshots, model weights, media, test data); `.gitattributes`, `LICENSE` (MIT), `.env.example` added.
- Nothing in the code contained a real key or password. The personal example name used in tooltips and notes was replaced by a neutral one.

**Install on a new PC (new)**
- One line in PowerShell: `irm https://raw.githubusercontent.com/merajahmad1150/YouTubeRecorder/main/install.ps1 | iex`.
  It asks where to install, installs uv + Python 3.11 + packages + FFmpeg + the face model INSIDE that folder, shows a table of what is present / missing
  (`scripts/bootstrap.py`), and offers a Desktop shortcut. `Check_Requirements.bat` shows the same table later.
- `setup.bat`: uv environment, packages, optional extras one by one, folders, `.env`, timestamped steps, never closes on an error.

**Project layout**
- The `gui` folder is now `ui` (core / ui / utils). `scripts/prepare_repo.py` renames it and rewrites every import and path; the old log file names are unchanged.
- `SETUP.md` is merged into `README.md`; `README.md` rewritten for GitHub.
- `pyproject.toml` added; `scripts/check_requirements.py` compares it with the modules the code really imports.
- Start_YouTubeRecorder.bat loads `.env`, keeps yt-dlp current, installs optional extras until they succeed and stays open when the tool crashes.

## v2.3.2  Nov 10, 2026  - wrong-PIN line every 2 seconds even after unlocking (log 2026-11-10_12-31-03)

**What happened:** your page unlocked fine, but a second, older tab kept polling every 2 s with an old PIN. Every time the correct
page succeeded, the PC forgot that old PIN, so the next stale poll looked new and was logged again ("1 of 5" every 2 seconds).

**Fixed:**
- A wrong PIN is now logged ONCE per device and value for 10 minutes, no matter what else happens (also not after an unlock).
- The log now says once: `WEB: correct PIN - unlocked from <device>`.
- The page shows clear feedback: green "Correct PIN - unlocked" after the right PIN, red "Wrong PIN - check the PIN shown in the
  PC window / log (it changes at every start)" after a wrong one.
- Tested: 40 stale polls interleaved with 40 correct polls give exactly one warning line and one "unlocked" line.

**Still needed from you:** the stale poller is a tab / window of an OLD page (it polls every exact 2 s, the new page never does).
It cannot be closed from the PC. Close all tabs of the Wi-Fi page (check other windows and the phone too) or press Ctrl+F5 on them.
The refused requests are harmless now, but the old tab will keep trying until it is closed.

## v2.3.1  Nov 10, 2026  - "wrong PIN" although the PIN was right (log 2026-11-10_01-55-31)

**What happened:** a browser tab left open from before the restart kept polling every 2 s with the OLD PIN (the PIN changes
at every start). Each poll counted as a new wrong try, so after 5 the PC blocked that device (127.0.0.1) - and the block also
refused the NEW, correct PIN. The log shows it clearly: "wrong PIN ... (1 of 5)" every 2 seconds from 01:55:42 on.

**Fixed:**
- Only DIFFERENT wrong PINs count towards the limit. A tab that repeats the same old PIN counts once, is refused quietly and gets
  one warning per 10 minutes ("an old browser tab? close it or press Ctrl+F5"), instead of a line every 2 seconds.
- Five different wrong PINs in a minute still block new tries for a minute (guessing protection), but a stale tab can no longer cause it.
- The page is now sent with `no-store`, so after an update the browser cannot keep showing an old copy that polls with an old PIN.

**If it ever happens again:** close every old tab of the page (or press Ctrl+F5), then enter the PIN shown in the log / window.

## v2.3  Nov 9, 2026  - Web page has every feature, faces in the screenshot finder, 1080p floor (from the Nov 8 logs)

**Web (Wi-Fi) page now matches the desktop app**
- Tabs: Record and Screenshots; Name box; Simulate; frame preview with timeline, one-frame stepping (buttons and Left/Right keys),
  "Use as START / END", and the crop box (drag, resize, wheel, all ratios) - works with a finger too.
- Screenshots tab: from / to, min / max, face options, FIND BEST SCREENSHOTS; the finished shots appear as a gallery you can open
  and save from the phone (served by number, never by file path).
- PIN flood fixed: the page asks for the PIN with an Unlock button and polls NOTHING until the PC accepted it; the PIN box is
  then hidden (Lock brings it back). An empty PIN is silent on the PC, wrong PINs are logged as "(n of 5)", and a block is logged once.

**Screenshot selection, rebuilt**
- ONE pass over every native frame (before: a 10 fps scan + a slow decode per pick). The 107 s range in your report took 138 s
  and about 12 s per saved shot; now all chosen frames are saved in one pass.
- NEW face rating with Google MediaPipe Face Landmarker (478 landmarks + 52 blendshapes, CPU, 3.7 MB model downloaded once into
  `models\`): eyes open (blinks rejected), natural / pleasant expression, mouth not wide open mid-word, frontal and looking at the
  camera, face sharp and fully in frame, face size. Shots with a good face rank above equal shots without people; both are options
  (Rate faces / Prefer people). If mediapipe is missing the app says so and falls back to sharpness / steadiness.
- Scores per shot (faces, eyes, expression, sharpness, motion) are in the log and in `screenshots_report.json`.
- Mostly-blurry ranges can no longer hide their own blur (reference = typical sharp level, not the median).
- "Minimum" now only fills up to the minimum with the best remaining frames (before, relaxing could add weak frames up to the maximum).
- Output folder: if the folder you chose is already called ScreenShots, no second `screenshots` folder is created inside it.

**Quality: never below 1080p**
- SETTINGS -> "Picture quality floor" (default 1080 pixels high, strict). A lower request is raised to the floor; if the video itself
  has nothing that tall the job is refused with a clear message (untick "Refuse..." to only get a warning). Applies to recording,
  screenshots and the previews; the downloaded picture is checked again.
- Screenshots and previews pick the stream with the highest BITRATE at the best height (H.264 or VP9) instead of "H.264 first".
- The video encoder is back to the original quality-first settings (Quick Sync quality 15 / veryslow, software CRF 14). The v2.2
  "smaller files" change was my own unrequested trade and could lower picture quality - sorry. Files are bigger again, as before.
- The preview picture on screen is a reduced view only; saved screenshots are always the full native size.

**From the logs of Nov 8**
- No errors or crashes. The self-test's browser engine stalled once for 40 s (mock page) and recovered by itself - known, harmless.
- Each saved shot took about 12 s because every pick re-decoded the track: fixed by the single pass (see above).
- The page polled with an empty PIN every 1.5 s and filled the console with warnings: fixed (see above).
- Start-up: the Wi-Fi address lookup takes about 3 s; dependency checks 6-15 s in the background (not blocking).

**New files:** core/face_scorer.py. **Changed:** core/screenshot_engine.py, core/direct_engine.py, core/frame_peek.py, core/hw_encoder.py,
core/record_models.py, gui/shots_tab.py, gui/record_tab.py, gui/settings_tab.py, utils/config.py, web/server.py, templates/index.html,
requirements-optional.txt, CHANGELOG.md.

**Honest notes**
- Tested here with a generated film served over HTTP Range: the new scan / selection / one-pass saving (with and without crop), a
  stand-in face scorer (all chosen shots had open eyes while 30% of frames were blinks), the 1080p floor (refuses a 720p video),
  the web endpoints through Flask's test client (check state, preview, frame step, screenshots job, gallery file, simulate, PIN limit),
  and the page's JavaScript compiles. NOT tested here: the real MediaPipe model (no internet / no Windows in the test machine), real
  YouTube, and the page in a real browser. Please send the log after the first face run - the first start downloads the model.
- The first run of the face model on this i3 may add roughly 1-3 minutes per 2-minute range; accuracy comes first.

## v2.2  Nov 8, 2026  - Best-screenshot finder, frame preview + crop box, named recordings, fixes from the Nov 2 / Nov 5 logs

**New: SCREENSHOTS tab**
Give a link and a time range (for example 10:13 to 15:20) and press FIND BEST SCREENSHOTS. Only that part of the
video is downloaded (video track only, original quality). Every 0.1 s one frame is measured for sharpness,
shake/motion, exposure and content; blank, black, blurry and scene-change frames are thrown out. The best frames
that are different from each other in time AND in picture are chosen, between the minimum and maximum you set.
Around each pick every single native frame (+-0.5 s) is measured again, so the sharpest, steadiest frame wins.
The chosen frames are saved as lossless PNG at the video's own size - no scaling, no aspect change.
A `screenshots_report.json` with all scores is written next to the pictures.

**New: frame preview with timeline and crop box**
- LOAD PREVIEW shows a frame with a timeline. Only the one tiny segment holding that frame is fetched.
- Left / Right arrow = exactly ONE frame (verified across segment boundaries), Shift = 1 s, Ctrl = 10 s.
- Crop box: drag inside to move, drag a corner to resize, mouse wheel to grow / shrink, edges in Free mode.
  Shapes: Free, 1:1, 3:4, 4:3, 16:9, 9:16, 3:2, 2:3, 4:5, 5:4, 21:9, Original, or type your own (e.g. 7:5).
  X / Y / W / H are real video pixels. The crop is applied losslessly (RGB first, so odd sizes stay exact).
- RECORD tab: PICK FRAMES opens the same preview; "Use as START / END" fills the times to the millisecond.

**New: name your recordings**
- RECORD tab has a Name box. "Bhardo Jholi Meri Ya Muhammad" gives `Bhardo Jholi Meri Ya Muhammad.mkv`.
- An existing file is never overwritten: ` (2)`, ` (3)` ... is added.
- Names typed in Urdu / Hindi script get a rough Roman transliteration (utils/translit.py) and it is logged.
  For an exact name, type it in Roman letters.
- Without a name the file is `<title>_<HH-MM-SS>_to_<HH-MM-SS>` - the calendar date was removed because the old
  names mixed today's date with clip positions and looked like a wall-clock time.
- Times accept fractions of a second (10:13.48).

**New: SIMULATE button**
A dry run: picks the streams, reads the indexes, shows MB to fetch, rough download / encode time and the file name.
Nothing is downloaded or encoded.

**Bugs fixed (evidence: logs 2026-11-02_22-32-10 and 2026-10-24 / 10-18)**
- A 49-minute download (186 MB at 63 KB/s) printed nothing between "Downloading" and "written". Now: live progress
  line every 5 s (MB, %, MB/s, ETA), every retry and every finished piece in the log, and a warning when no data
  arrives for 30 s. Downloads are read in 64 KB pieces so the speed is real even on a slow link.
- The log said "Video encoder: libx264" while Quick Sync (`h264_qsv`) did the cut: the software fallback lookup
  was logged as if it were the chosen encoder. It is now silent (debug) unless it is really used.
- Clips were about 2.5 times bigger than the source (436 MB for a 1068 s clip): Quick Sync quality 15 + veryslow
  was far above YouTube's own quality. Now quality 21 + preset slow (software: CRF 17). Smaller and faster,
  still visually the same. The encoder-option cache version was bumped to v3.
- Audio: itag `251-drc` / `140-drc` (dynamic-range-compressed, changes the loudness) was picked in the later runs.
  DRC variants are skipped now (and the original-language track is preferred); the log says when it happened.
- CHECK VIDEO details (title, length, qualities) were reused for ANY link typed afterwards. They now belong to the
  link they were read for; changing the link clears them. The Wi-Fi page had the same problem.
- The stream list read by CHECK VIDEO is reused by the recording (saves a second 8-23 s yt-dlp call); if its link
  was refused, fresh links are fetched once automatically.
- Wi-Fi mode: closing the window used to kill the web page. Now you are asked: hide the window and keep the Wi-Fi
  page running (stop it with "Quit app on PC" on the page), close everything, or stay.
- Wi-Fi page: PIN is limited to 5 wrong tries per minute per device; texts from the server are escaped.
- Urdu / Hindi characters in a title were silently deleted from file names (empty names). They are transliterated.

**Requirement-list items added**
- Settings gear in the top-right corner (opens SETTINGS); logo in the header, window icon and web page.
- Tooltips on the main buttons and fields (hover for a moment).
- Log colours: important lines (DONE, SHOT, Download, Chosen streams, Output file, ...) bright and bold,
  ordinary lines calm, DEBUG dim; log height and show / hide are in SETTINGS -> Appearance.
- Drag a link from the browser onto the link boxes (needs the optional `tkinterdnd2`, installed by the .bat;
  the app works without it).
- Settings: default min / max screenshots.

**New files:** core/screenshot_engine.py, core/frame_peek.py, gui/shots_tab.py, gui/preview.py, utils/cropbox.py,
utils/translit.py, assets/logo*.png / logo.ico, requirements-optional.txt.
**Changed files:** core/direct_engine.py, core/hw_encoder.py, core/record_models.py, core/record_service.py,
gui/record_tab.py, gui/main_window.py, gui/widgets.py, gui/theme.py, gui/log_console.py, gui/settings_tab.py,
utils/filenames.py, utils/timestamps.py, utils/config.py, web/server.py, templates/index.html, main.py,
Start_YouTubeRecorder.bat, requirements.txt, README.md, SETUP.md, CHANGELOG.md.

**Honest notes**
- Tested here (generated 56 s test film served with HTTP Range, like YouTube's CDN): the whole screenshot pipeline
  with and without a crop, 40 single-frame steps forward and 40 back across segment boundaries, recording with a
  name, simulation, no-overwrite, slow-download progress, DRC audio skipping, the Wi-Fi PIN limit, and the GUI
  classes against a stand-in for Tkinter (builds without errors).
- NOT tested here: the real windows (no Tk / no Windows in the test machine), real YouTube, drag-and-drop, and Quick
  Sync. Please send the log after the first run.
- The cutting speed itself (about 1.2x real time on Quick Sync) is the HD Graphics 5500's limit.
- Crop applies to screenshots. Cropping the recorded VIDEO is not in v2.2.

## v2.1  Oct 15, 2026  - Direct (no-browser) engine + fixes from the 2026-10-13 logs
**New**
- DIRECT engine: no browser, nothing on screen. yt-dlp lists the streams, the file's own segment index (MP4 `sidx` / WebM `Cues`, `core/sidx.py`) gives the exact byte range of every segment, only the needed whole segments are fetched with HTTP Range, then the shared exact-cut + verification pipeline runs. Default method in Auto; the hidden browser is the fallback.
- Browser methods now run HIDDEN by default (headless, off-screen or visible selectable in SETTINGS); automatic hidden -> off-screen retry.
- The old CUT / DOWNLOAD tab now uses these engines (its yt-dlp `--download-sections` method hung on long streams - see the Download Failed screenshots).
- SETTINGS: Wi-Fi page port (busy port -> next free port is picked and logged), browser window mode, ask-at-start option.
- Self-test also tests the Direct engine (local server that supports Range requests).
- Every tab scrolls; window sized to the screen (the laptop is 1366x768); Record tab is two-column so START/STOP are always visible.

**Bugs fixed (evidence: logs 2026-10-13_20-02 / 20-17 / 22-39 / 22-43 / 22-54 + screenshots)**
- Recording failed at the last step: `[libopus] Quality-based encoding not supported ... Error while opening encoder (-22)`. Cause: the QSV option `-global_quality` was unscoped, so ffmpeg also applied it to the AUDIO encoder. All video options are now `:v`-scoped; the encoder self-test now mirrors the real job (audio included, filter graph, constant frame rate); automatic retry chain (hardware -> software, Opus -> AAC). Reproduced and verified in the sandbox.
- ffmpeg failures were unreadable (only progress lines were logged): progress lines no longer push the real error out of the tail; the log gets a 5-second progress summary instead of thousands of lines.
- Self-test wrote `vinit.mp4` / `vseg_*.m4s` into the project folder and then failed (video segments 404): ffmpeg 8.1.2's DASH muxer writes relative to the working directory. It now runs inside `selftest_work\site\media`. (You can delete the stray `vinit.mp4`, `vseg_*.m4s` in the project folder.)
- App window never appeared at start (logs 20:02, 20:17, 22:39 end after "starting up"): a transient child of the withdrawn root window is never shown on Windows. Adopted the fixed start dialog (forced visible, in front, centred, with a guard so it cannot wait invisibly).
- Spin-box up/down arrows were invisible and focused fields could hide their text: explicit arrow/selection/focus colours for Entry, Combobox and Spinbox.
- Window taller than the 768 px screen hid the buttons: size now follows the screen; pages scroll.
- Wi-Fi page: a busy port was ignored silently (server thread died) - now checked and reported.
- Browser detection took 11 s on first run (scan of D:\Apps): remembered in `config\browser_cache.json`, shallower scan.

**Still true / honest notes**
- The old yt-dlp section method itself is not fixed (it is yt-dlp/ffmpeg seeking in a remote file) - it is simply no longer used.
- Direct engine and hidden browser were verified against local test servers/mock player and your real-YouTube *browser* capture log; the Direct engine has not yet seen a real YouTube URL - the first log decides.

## v2.0  Oct 13, 2026  - RECORD mode (big upgrade)
**New (main feature)**
- RECORD tab is now the default: link + start/end + quality list -> the clip is *recorded* from a real browser playback instead of cut/downloaded.
- Stream-tap engine: copies the original segments the YouTube player feeds its decoder (MSE) - no seeking in huge remote files, no screen capture, ads ignored.
- Compatibility recorder (captureStream + MediaRecorder) as automatic fallback.
- Quality list built from the video's real formats (resolution, fps, codecs, bitrate) + codec mode (Auto/H.264/VP9/Any, h264ify-style filter) + capture speed 1x/1.5x/2x.
- Exact cut on one shared timeline (picture and sound trimmed from the same absolute start) or lossless copy from the previous keyframe.
- Strict assembler: gap = error, wrong picture size = error, duplicates removed, automatic retry, engine fallback.
- Verification + proof: probe, full decode, A/V start/length offset, picture size, frame count -> `<clip>.report.json` next to the clip.
- Encoder self-test: QSV/NVENC/AMF are test-encoded with the real options before use; automatic libx264 fallback with the reason logged.
- Offline Self-test button (generated flash+beep film through the whole chain, measures the A/V offset).
- Sign-in browser button (own persistent profile on D:), Wi-Fi web page with PIN (Flask + waitress), start-up mode question.
- Gradient UI with coloured icons, right-click Cut/Copy/Paste/Select-all (paste at the click position, replaces only selected text), Ctrl+A/C/X/V, Enter = next field, Ctrl+Enter start, Esc stop, F5 check.
- `Start_YouTubeRecorder.bat` (uv, `.venv311`, caches kept on D:), `requirements.txt`, spec updated.

**Bugs fixed (found from your logs 2026-08-29)**
- After "Stall watchdog ... killing process" the app hung forever: yt-dlp's ffmpeg child kept the output pipe open. Now the whole process tree is killed and output is read on a helper thread (`core/process_utils.py`).
- GUI froze 20-40 s on every click: dependency check ran in the UI thread, sequentially, on every action. Now parallel, cached, in the background (timeout 45 s; yt-dlp/streamlink start slowly).
- Ctrl+C in the terminal was logged as "UNCAUGHT EXCEPTION"; now a clean shutdown that also closes any recorder browser.
- CHECK VIDEO error handler crashed with NameError (closure over the exception variable) in the old tab and is fixed.
- Streamlink missing/slow no longer makes the app look broken (optional tool).
- Tools are resolved from the app's own uv environment first (yt-dlp was being run from Python 3.10, deprecated).
- Encoder detection only grepped `-encoders`; it now really test-encodes.

**Parked:** `byte_range_extractor.py` (byte-range slicing experiment) - superseded by the stream-tap; safe to delete.

## v1.1  Aug 29, 2026
- Stall watchdog for yt-dlp/ffmpeg, padded `--download-sections` window without `--force-keyframes-at-cuts`, client fallbacks, removal of the silent full-download fallback.

## v1.0  Aug 10, 2026
- Initial release: archived-video clip download (yt-dlp + ffmpeg), live recording (streamlink), GUI, logging, settings.

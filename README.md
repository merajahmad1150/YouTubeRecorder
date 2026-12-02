# YouTube Recorder

**Record an exact part of a YouTube video, pick the best screenshots from it, and control everything from your PC or your phone.**
Windows, CPU-only friendly (built and tested on an Intel Core i3-5010U laptop with 12 GB RAM and no graphics card).

> Personal-use tool. Respect YouTube's Terms of Service and the copyright of the videos you record. The tool does not break DRM.

## Install on a new PC (one line)

Open **PowerShell** and paste:

```powershell
irm https://raw.githubusercontent.com/merajahmad1150/YouTubeRecorder/main/install.ps1 | iex
```

It asks **where to install** (default `D:\Tools\YouTubeRecorder`), scans what the PC has and what is missing, shows a table, asks once,
then installs everything **inside that folder**: Python 3.11 (through uv), the packages, FFmpeg and the face model.
Only the optional Desktop shortcut lives outside it.

## Install from a clone (developers)

1. `git clone https://github.com/merajahmad1150/YouTubeRecorder.git`
2. Run `setup.bat` (creates `.venv311` with uv, installs the packages, shows what is missing - the window stays open on errors).
3. Optional: copy `.env.example` to `.env` and fill in real values. **The tool needs no keys today**; `.env` is for future features and is never committed.
4. Run `Start_YouTubeRecorder.bat`.

## What it does

| Tab | What you get |
|---|---|
| **RECORD** | Link + start/end time (milliseconds allowed) + a name -> an exact, verified clip (`MKV` / `MP4`). Real qualities are listed after CHECK VIDEO; the picture never goes below the minimum height (default 1080p, setting). SIMULATE shows size, time and file name without downloading anything. |
| **SCREENSHOTS** | Link + time range + min/max count -> the sharpest, steadiest, most different frames as lossless PNG at the video's native size. Optional face rating (eyes open, natural expression, looking at the camera) with the MediaPipe Face Landmarker. Movable / resizable crop box with 1:1, 3:4, 4:3, 16:9, 9:16 ... on a frame preview with timeline; Left/Right = one frame. |
| **Wi-Fi page** | Everything above from a phone or tablet on the same Wi-Fi (PIN protected, LAN only). |
| CUT / DOWNLOAD, LIVE | Older tabs: cut/download an archived video, record a live stream. |

Handy: right-click paste/copy/cut in every box, `Ctrl+Enter` start, `Esc` stop, `F5` check video, tooltips on the buttons, a settings gear (top right), colour-highlighted log.

## Hardware assumptions

Built for **low-spec, CPU-only** PCs. Expect real-time-ish speed, not instant results: cutting uses Intel Quick Sync when present (automatic CPU
fallback), the screenshot scan reads every frame on purpose (accuracy first) and the face rating adds roughly 1-3 minutes per 2-minute range on a 2015 dual-core.
About 3 GB of disk is needed for the tool itself, plus your recordings.

## Folder structure

```
YouTubeRecorder/
  Start_YouTubeRecorder.bat   launcher (double-click)          setup.bat      one-click environment setup
  Check_Requirements.bat      what is installed / missing      install.ps1    one-line installer for new PCs
  Publish_to_GitHub.bat       first-time publish               Push_Changes.bat   one-click commit + push
  main.py                     entry point
  core/                       recording engines, screenshot finder, face scoring, encoders, yt-dlp / ffmpeg helpers
  ui/                         windows, tabs, preview + crop box, log panel, theme
  utils/                      settings, logging, file names, time stamps, crop geometry, transliteration
  web/  templates/            Wi-Fi page (Flask + waitress)
  assets/                     logo, helper scripts for the browser engine, self-test page
  scripts/                    installer helper, secret scanner, publish tools, requirements check
  config/  logs/  recordings/  models/  temp/      created locally, contents are NOT in Git
  .env.example  pyproject.toml  requirements*.txt  CHANGELOG.md  LICENSE
```

## Nothing private is in this repository

`.gitignore` keeps these on your PC only: `.env`, keys / cookies / credentials, `config/settings.json` (your folders), logs, recordings,
screenshots, model weights (`*.task *.onnx *.pt ...`), media files, test data and caches. **Large weights are never committed**: the face model
(3.7 MB) is downloaded on first use into `models\`. `scripts/check_secrets.py` runs before every publish and blocks the upload when it finds
a key, a token, a personal path, a private IP or a private word.

## Publishing your own changes

Double-click `Push_Changes.bat` (secret scan -> commit -> push). First time: `Publish_to_GitHub.bat`.

## Known limitations / open issues

- Windows only (batch files, Quick Sync, Tk window). Needs internet for YouTube; YouTube changes break downloaders from time to time - `yt-dlp` is updated at every start.
- Crop box applies to screenshots only (not to recorded video yet).
- The face rating needs the `mediapipe` package + model; without them the finder falls back to sharpness / steadiness. It has been tested with a stand-in scorer, not yet on a large set of real videos.
- Wi-Fi page: plain HTTP with a PIN, meant for a trusted home network only - do not expose the port to the internet.
- Urdu / Hindi / Arabic names are only transliterated roughly (type file names in Roman letters for exact results). AI-assisted transliteration (Gemini API) is planned.
- No automatic update of the tool itself yet (re-run the installer line to update; settings, logs and recordings are kept).

## Suggested next steps

Batch queue for several clips, crop for recorded video, Gemini-based Roman-Urdu titles, a tray icon so the Wi-Fi mode runs without a window.

## License

MIT - see `LICENSE`.

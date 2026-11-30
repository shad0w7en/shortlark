# Stream Clipper

Press OBS's **Save Replay** hotkey during a stream, and a **1080x1920 (9:16) YouTube Short**
is made and queued for upload: gameplay on top, your facecam below. A Windows dashboard
provides first-run setup, settings, setup checks, and upload status.

- Finds your facecam in whatever scene is live: moved, mirrored, partly off-screen, inside
  groups or nested scenes. If the cam covers half the screen or more (a "Talking" scene),
  it makes a single 9:16 crop instead.
- Takes the layout from the moment you press the hotkey, so switching scenes right
  afterwards doesn't change the clip.
- Keeps uploads in a queue that survives crashes and reboots. Waits by itself when YouTube's
  limits are hit and resumes afterwards.
- Plain-English errors, Windows toast notifications, a `doctor` command and a setup wizard.
- Extras: a tray app, optional burned-in captions, smarter titles, a blurred-background
  layout.

**New to coding?** Follow the [beginner's guide for streamers](docs/GETTING_STARTED_FOR_STREAMERS.md)
for download, setup, and your first clip.

---

## Quick start (Windows)

**Windows release ZIP (no Python needed).** Download
`StreamClipper-vX.Y.Z-windows.zip` from the [Releases page](https://github.com/shad0w7en/stream-clipper/releases),
extract it somewhere permanent, and double-click `StreamClipperGUI.exe`. The dashboard guides
you through OBS, your own Google Desktop OAuth JSON, layout settings, and setup checks. OBS,
your own Google OAuth login, and separately installed FFmpeg are still required.

**Developer/source install (Python 3.11+ required).** Install Python from
<https://www.python.org/downloads/windows/> and check that `py --version` reports 3.11 or
newer. Get the source either by cloning with Git:
```powershell
git clone https://github.com/shad0w7en/stream-clipper.git
cd stream-clipper
```
or, without Git, use **Code > Download ZIP** on the GitHub page, extract it, and open a
PowerShell window in the extracted project folder. From that folder, create the environment
and install:
```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[gui]"
```
Run each command separately. In **Command Prompt** rather than PowerShell, activate with
`.venv\Scripts\activate.bat` instead.

Then, in either case:

1. **OBS:** *Tools > WebSocket Server Settings*: tick **Enable WebSocket server** and note
   the password. *Settings > Output > Replay Buffer*: enable it and set the length. Click
   **Start Replay Buffer** (or let it start with the stream). Give **Save Replay** a hotkey
   in *Settings > Hotkeys*.
2. **YouTube:** create your own Google OAuth client (see [YouTube setup](#youtube-setup),
   about 10 minutes, once).
3. Run the wizard:
   ```powershell
   stream-clipper setup        # or: StreamClipper.exe setup
   ```
   It installs FFmpeg with winget if needed, connects to OBS, reads OBS's Recording Path,
   lets you pick the facecam source from a list, copies your `client_secret.json` and
   logs you in to YouTube.
4. Check everything:
   ```powershell
   stream-clipper doctor
   ```
5. Start it before you go live:
   ```powershell
   stream-clipper run          # or double-click StreamClipperTray.exe
   ```
   Press the Save Replay hotkey. A toast appears when the Short is ready, and another when
   it's on YouTube (private by default).

Running `stream-clipper` (or double-clicking `StreamClipper.exe`) with no arguments shows
a menu.

## Windows release (maintainers)

The [release workflow](.github/workflows/release.yml) runs when a `v*` version tag is pushed.
It builds `StreamClipperGUI.exe`, the CLI and tray executables, then publishes
`StreamClipper-vX.Y.Z-windows.zip` with this guide. PyInstaller bundles the application and
Python dependencies. FFmpeg and each streamer's OAuth files are not included. The executable
is currently unsigned, so Windows SmartScreen may show a warning.

---

## YouTube setup

Everyone who uses Stream Clipper needs **their own** Google OAuth client. It's free.

1. Go to <https://console.cloud.google.com/>, then create a project (e.g. "Stream Clipper").
2. **APIs & Services > Library**: search **YouTube Data API v3** and click **Enable**.
3. **Google Auth Platform** (formerly "OAuth consent screen"):
   - *Branding*: app name "Stream Clipper", your email.
   - *Audience*: User type **External**. While it's in **Testing**, add your Google account
     under *Test users*.
   - *Data access*: add the scopes `.../auth/youtube.upload` and `.../auth/youtube.readonly`.
4. **Clients > Create client**: Application type **Desktop app**, then **Create**, then
   **Download JSON**.
   - The file must start with `{"installed": ...`. If yours starts with `{"web": ...` you
     picked "Web application". Make a Desktop app client instead (the app tells you this
     too).
5. Run `stream-clipper setup` (or `youtube-login`). When the browser opens:
   - pick your **main Google account**,
   - then on the next screen pick the channel you want Stream Clipper to upload to (brand
     accounts are listed there),
   - approve the permissions. The app prints which channel it got. If it's the wrong one,
     run `stream-clipper youtube-login` again.
6. **Stop logins from expiring:** in *Google Auth Platform > Audience*, click **Publish
   app** ("In production"). In *Testing* mode, Google expires the login after 7 days and
   uploads pause with an `invalid_grant` message. For a personal tool you don't need
   Google's verification; you'll just see an "unverified app" warning once at login (click
   *Advanced > Go to Stream Clipper*).

The login is saved to `%APPDATA%\StreamClipper\token.json`, readable only by your Windows
user. Secrets never go in the project folder.

### Limits you should know (checked against Google's docs, Nov 2026)

| Limit | What it is | What Stream Clipper does |
|---|---|---|
| **API quota** | `videos.insert` has its own "Video Uploads" bucket: **100 calls per day**, 1 unit each. It resets at **midnight Pacific Time** (12:30 or 1:30 PM IST, depending on US daylight saving). Every call counts, including failed ones. | On `quotaExceeded`, pauses uploads until just after midnight PT, then resumes. |
| **Channel daily upload limit** | Separate from API quota. YouTube doesn't publish a number. Verifying the channel's phone number in *YouTube Studio > Settings > Channel > Feature eligibility* gives a higher daily limit. | On `uploadLimitExceeded`, pauses for `limit_pause_hours` (default 6) and tries again. |
| **Unverified API project = private?** | This was the rule from July 2020. On **2 Nov 2026** Google reversed it: uploads from unverified projects are no longer forced to private. | Uploads use your `privacy` setting (default `private`). If YouTube reports a different privacy than requested, the app warns you. |
| **Testing-mode login** | Refresh tokens expire after **7 days**. | Pauses uploads (AUTH), shows a toast explaining the fix, and resumes when you log in again. |
| **Shorts length** | Vertical or square videos up to **3 minutes** count as Shorts. | Clips longer than `max_seconds` (180) keep the last 3 minutes. |

---

## Commands

| Command | What it does |
|---|---|
| `stream-clipper` | Menu |
| `stream-clipper setup` | Guided wizard (FFmpeg, OBS, folder, facecam, YouTube) |
| `stream-clipper doctor [--offline]` | Checks FFmpeg, encoder, folders, OBS connection, facecam in the live scene, replay buffer running, clip length, YouTube login, queue |
| `stream-clipper run` | Watch for replays, clip, upload. Ctrl+C stops after the current clip. |
| `stream-clipper sources` | Lists sources in the live scene with their positions and marks your facecam |
| `stream-clipper youtube-login [--no-browser]` | Log in and choose the channel |
| `stream-clipper clip FILE [--no-obs] [--upload/--no-upload] [--output DIR]` | Make a Short from any file |
| `stream-clipper queue list [--status S]` | Show uploads |
| `stream-clipper queue retry [ID] [--now]` | Retry failed uploads (`--now` also lifts limit/login pauses) |
| `stream-clipper queue add FILE [--title T] [--scene S]` | Queue an existing video |
| `stream-clipper queue clear [done\|failed\|pending\|all]` | Tidy the list (never deletes video files) |
| `stream-clipper config` | Shows every setting and where it came from (password masked) |
| `StreamClipperGUI.exe` | Windows setup dashboard, layout controls, setup check, watching and upload queue |
| `stream-clipper tray` / `StreamClipperTray.exe` | Tray app |

`--config PATH` goes before the command: `stream-clipper --config D:\sc.toml run`.

---

## Configuration

Settings come from (highest wins): **environment variables > `.env` > `config.toml` >
defaults**. `config.toml` is read from the current folder, otherwise from
`%APPDATA%\StreamClipper\config.toml`. `.env` is read from the current folder and
`%APPDATA%\StreamClipper\.env`. The Windows dashboard saves its common settings in the
app-data `.env`; Google OAuth files and tokens also stay in that per-user app-data folder.
Every key has an environment name
`STREAMCLIPPER_<SECTION>_<KEY>`, e.g. `STREAMCLIPPER_CLIP_GAMEPLAY_RATIO=0.65`. All problems
are reported together. See [`config.example.toml`](config.example.toml).

| Key | Default | Meaning |
|---|---|---|
| `obs.host` / `obs.port` | `localhost` / `4455` | OBS WebSocket |
| `obs.password` | `""` | Put it in `.env` as `STREAMCLIPPER_OBS_PASSWORD` |
| `obs.facecam_source` | `Dslr` | Source name of your cam |
| `obs.timeout` | `3.0` | Seconds |
| `paths.replay_dir` | `""` | Empty = ask OBS for its Recording Path |
| `paths.output_dir` | `""` | Empty = `<replay_dir>\Shorts` |
| `paths.replay_patterns` | `["Replay *.mkv", "Replay *.mp4"]` | Which files count as replays |
| `paths.ffmpeg` | `""` | Empty = PATH or the winget install folder |
| `watch.stable_seconds` | `2.0` | File size must stop changing for this long |
| `watch.debounce_seconds` | `5.0` | A second replay within this window is skipped |
| `watch.min_bytes` | `262144` | Smaller files are treated as broken |
| `watch.max_wait_seconds` | `180` | Give up on a file that never finishes |
| `watch.poll_seconds` | `1.0` | How often the folder is checked |
| `clip.length_seconds` | `0` | 0 = whole replay, otherwise the last N seconds |
| `clip.max_seconds` | `180` | Shorts limit |
| `clip.layout` | `auto` | `auto`, `stacked`, `single` or `blur` |
| `clip.aspect_ratio` | `9:16` | `9:16` (Shorts default) or `1:1` (square; may not be recognized as a Short) |
| `clip.gameplay_ratio` | `0.6` | Gameplay 1080x1152 on top, cam 1080x768 below |
| `clip.fullscreen_threshold` | `0.5` | Cam covering this share of the canvas or more gives a single 9:16 crop |
| `clip.gameplay_zoom` | `1.0` | Above 1 zooms the gameplay crop in |
| `clip.fallback_facecam` | `[]` | `[x, y, w, h]` canvas pixels used when OBS is unreachable or the cam is hidden. `[]` = centre 9:16 crop |
| `clip.audio_tracks` | `[1]` | OBS tracks to use. `[]` mixes all tracks |
| `clip.encoder` / `preset` / `crf` | `libx264` / `veryfast` / `21` | `h264_nvenc` works on NVIDIA GPUs |
| `clip.audio_bitrate` | `160k` | AAC |
| `clip.fps` | `0` | 0 = keep the source rate (60) |
| `clip.delete_source_after_clip` | `false` | Delete the replay .mkv once the Short exists |
| `clip.captions` / `captions_model` / `captions_language` | `false` / `small` / `""` | Burned-in captions (extra install, see below) |
| `youtube.enabled` | `true` | Upload at all |
| `youtube.privacy` | `private` | `private`, `unlisted` or `public` |
| `youtube.category_id` | `20` | Gaming |
| `youtube.title_template` | `{game} \| {date} {time} #Shorts` | Fields: `{time} {date} {datetime} {weekday} {tz} {scene} {game} {hook} {n}` |
| `youtube.description_template` | `Clipped live on {date} at {time} ({tz}).\n\n#Shorts` | Same fields |
| `youtube.tags` | `["shorts", "gaming", "live"]` | The game name is added automatically |
| `youtube.scene_games` | `{}` | `"OBS scene" = "Game"` for `{game}` |
| `youtube.default_game` | `""` | `{game}` when the scene isn't mapped (default: the scene name) |
| `youtube.title_hooks` | `[]` | Rotating openers for `{hook}` |
| `youtube.expected_channel` | `""` | Warns if you log in to a different channel |
| `youtube.made_for_kids` / `notify_subscribers` | `false` / `false` | |
| `youtube.delete_clip_after_upload` | `false` | Delete the local Short only after YouTube confirms |
| `youtube.max_attempts` | `10` | Network/server retries (60 s, 120 s, ... up to 6 h) |
| `youtube.limit_pause_hours` | `6` | Pause after the channel upload limit |
| `youtube.client_secret_file` / `token_file` | `""` | Default `%APPDATA%\StreamClipper\...` |
| `general.timezone` | `Asia/Calcutta` | For `{time}` in titles |
| `general.notifications` | `true` | Windows toasts |
| `general.log_level` | `INFO` | Logs: `%APPDATA%\StreamClipper\logs` (5 files of 1 MB) |

### How the layout is chosen

1. **Cam covers 50% or more** of the canvas: a full-height 9:16 crop centred on the cam.
2. **Cam visible**: *stacked*. The top 1080x1152 panel is a centre crop of the gameplay,
   and the bottom 1080x768 panel is your cam (cropped to fit, never stretched).
3. **Cam hidden, or OBS not reachable**: your `fallback_facecam` box if set, otherwise a
   centre 9:16 crop.
4. `layout = "blur"`: the whole 16:9 frame in the middle over a blurred, zoomed copy of
   itself.

Positions are converted the way OBS draws them: crop, then alignment (left=1, right=2,
top=4, bottom=8), then scale (negative = mirrored, so a mirrored left-aligned cam extends
to the left), rotation, bounding boxes, groups and nested scenes. Boxes are trimmed to the
canvas, snapped to even pixels, and rescaled if your recording resolution differs from
the canvas.

---

## Extras

- **Tray app:** `pip install -e ".[gui]"` then `stream-clipper tray`, or use
  `StreamClipperTray.exe` from the release zip. It has Start/Stop, Open clips folder,
  Check setup, Upload queue, Retry, Log in to YouTube, Edit settings and Open log. Put a
  shortcut to it in `shell:startup` to start it with Windows.
- **Captions:** `pip install -e ".[captions]"`, then set `clip.captions = true`. This uses
  faster-whisper locally (the first run downloads about 460 MB for `small`). Lines are
  short and bold at the bottom. *Not included in the .exe* (too large); use the Python
  install for captions.
- **Smarter titles:** `scene_games`, rotating `title_hooks`, a daily `{n}` counter, and
  automatic trimming to YouTube's limits (100-character titles without `<` `>`, 500
  characters of tags), so uploads don't fail with `invalidTitle`.
- **Blur layout:** `clip.layout = "blur"`.
- **Instagram Reels / TikTok:** see [docs/PLATFORMS.md](docs/PLATFORMS.md) for the real API
  limits and the plan. Not built yet, by design.

---

## Troubleshooting

| Message / symptom | Fix |
|---|---|
| *OBS is not reachable at localhost:4455* | Start OBS; tick *Enable WebSocket server*; check the port. |
| *OBS rejected the WebSocket password* | `stream-clipper setup` again, or fix `STREAMCLIPPER_OBS_PASSWORD` in `%APPDATA%\StreamClipper\.env`. |
| Facecam WARN in doctor | The live scene doesn't show a source with that exact name. Run `stream-clipper sources` and copy the name. |
| Every clip is a centre crop | The cam was hidden or OBS was unreachable when you pressed the hotkey. Set `clip.fallback_facecam` to your usual cam box. |
| *Replay buffer NOT running* | Click *Start Replay Buffer*, or enable auto-start in OBS's Output settings. |
| *FFmpeg was not found* | `winget install Gyan.FFmpeg`, then open a **new** terminal. |
| *...is for a 'Web application' OAuth client* | Create a **Desktop app** client and download that JSON. |
| *invalid_grant ... 'Testing' mode* | Publish the OAuth app (step 6 of YouTube setup), then `stream-clipper youtube-login`. |
| Uploaded to the wrong channel | `stream-clipper youtube-login` and pick the brand account on the second screen. |
| *daily upload limit* / *quota is used up* | Nothing to do: uploads resume automatically. `queue list` shows what's waiting. Phone-verify the channel for a higher limit. |
| Upload failed for good | `stream-clipper queue list` shows the reason. Fix it, then `queue retry`. |
| A replay was skipped | Pressed twice within 5 s, the file was tiny/corrupt, or it existed before `run` started. See the log. |
| Logs | `%APPDATA%\StreamClipper\logs\stream-clipper.log` |

---

## Sharing with someone else

Give them the release zip (or this repo), **not** your files from
`%APPDATA%\StreamClipper`. Each person must:

1. create **their own** Google Cloud project and **Desktop app** OAuth client (YouTube
   setup above). Never share your `client_secret.json` or `token.json`: anyone with them can
   upload to your channel,
2. install FFmpeg (the wizard does it). It isn't bundled because FFmpeg is GPL,
3. run `StreamClipper.exe setup`, then `doctor`.

For non-technical friends: `StreamClipperTray.exe`, then *Check setup (doctor)*.

---

## Development

```bash
pip install -e ".[dev,gui]"
ruff check src tests scripts packaging
python scripts/secret_scan.py
pytest -q
```

Tests use a fake OBS client fed with real scene numbers (1920x1080 canvas, `Dslr` at scale
0.286: mirrored, off-canvas, rotated, bounded, grouped, nested), real FFmpeg encodes of
generated 1920x1080 replays, and an end-to-end run of the watcher, the encode and the
queued upload with a fake YouTube client. Logging handlers are removed after every test.

**Releasing:** bump `version` in `pyproject.toml` and `src/stream_clipper/__init__.py`,
update `CHANGELOG.md`, then push a tag:
```bash
git tag v1.0.0
git push origin v1.0.0
```
GitHub Actions builds `StreamClipper.exe` and `StreamClipperTray.exe` with PyInstaller
and attaches `StreamClipper-v1.0.0-windows.zip` to a GitHub Release.

### Pushing this project to GitHub (first time)

Create an **empty** repository called `stream-clipper` on GitHub (no README or license),
then in the project folder:

```bash
git init -b main                      # skip if the folder already has .git
python scripts/secret_scan.py         # must say "nothing found"
git add .
git status                            # check: no client_secret*.json, token.json or .env
git commit -m "Stream Clipper 1.0.0"
git remote add origin https://github.com/shad0w7en/stream-clipper.git
git push -u origin main
git tag v1.0.0
git push origin v1.0.0                # builds the .exe release
```

Optional: block secret commits locally with a pre-commit hook:
```bash
printf '#!/bin/sh\npython scripts/secret_scan.py\n' > .git/hooks/pre-commit
chmod +x .git/hooks/pre-commit        # Git Bash on Windows
```

## License

MIT. FFmpeg is not included; it is installed separately under its own license.

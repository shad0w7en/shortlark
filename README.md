# Shortlark

<p align="center"><img src="docs/images/logo.png" alt="Shortlark logo" width="240"></p>

Made by Shadow7en: [Insta: Shadow7en](https://www.instagram.com/shadow7en/) · [YT: Shadow7en](https://www.youtube.com/@Shadow7eN)

*Formerly Stream Clipper. Your settings and data stay in `%APPDATA%\StreamClipper`.*

Press OBS's **Save Replay** hotkey during a stream, and a **1080x1920 (9:16) YouTube Short**
is made for you to review: gameplay on top, your facecam below. Nothing goes to YouTube
until you approve that Short: you check the title, description, tags and when it goes
public, then press **Approve & upload**. A Windows dashboard provides setup, clipping
controls, the review list and upload status.

- Finds your facecam in whatever scene is live: moved, mirrored, partly off-screen, inside
  groups or nested scenes. If the cam covers half the screen or more (a "Talking" scene),
  it makes a single 9:16 crop instead.
- Takes the layout from the moment you press the hotkey, so switching scenes right
  afterwards doesn't change the clip.
- Keeps uploads in a queue that survives crashes and reboots. Waits by itself when YouTube's
  limits are hit and resumes afterwards.
- Plain-English errors, Windows toast notifications, a `doctor` command and a setup wizard.
- Optional AI titles: shortlark.in listens to the Short's sound and suggests a title and
  description, which you can change before approving.
- Extras: a tray app, optional burned-in captions, smarter titles, a blurred-background
  layout.

**New to coding?** Follow the [beginner's guide for streamers](docs/GETTING_STARTED_FOR_STREAMERS.md)
for download, setup, and your first clip.

---

## Quick start (Windows)

**Windows release (no Python or FFmpeg install needed).** From the
[Releases page](https://github.com/shad0w7en/shortlark/releases), either download the
portable ZIP and extract it, or run the Windows installer. Open `Shortlark.exe`. A setup
wizard connects OBS and your YouTube channel. The window has a Dashboard, Review,
Upcoming, Logs and Settings, in light or dark. The Dashboard's **Today** card shows uploads
left today, Shorts waiting for your review and how many are scheduled; **Your Shorts** shows
live progress (making a Short, writing an AI title, upload percentage, paused uploads with
**Try uploads now**) and each recent Short's step. **Review** lists every Short waiting for
you: change anything, pick *Schedule* (a suggested time is filled in), *Unlisted*, *Private*
or *Public*, then press **Approve & upload**, or **Discard** to keep the file but never
upload it. **Upcoming** shows Shorts you scheduled and when they go public. OBS Studio is
still required for replay capture. From 1.5, release builds sign in through Shortlark's own
Google app and AI titles come from shortlark.in (free, 10 Shorts per channel a day), so
there is no Google project or AI key to set up. Running from source without that client
file still uses your own Google client (YouTube setup below).

The window uses Microsoft Edge WebView2, which comes with Windows 11 and almost every
Windows 10 PC. If it is missing, the installer offers Microsoft's download page, and
`Shortlark.exe` opens the older classic window until it is installed (`Shortlark.exe
--classic` always opens the classic one).

**Developer/source install (Python 3.11+ required).** Install Python from
<https://www.python.org/downloads/windows/> and check that `py --version` reports 3.11 or
newer. Get the source either by cloning with Git:
```powershell
git clone https://github.com/shad0w7en/shortlark.git
cd shortlark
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
2. **YouTube:** release builds sign in through Shortlark's own Google app, so there's
   nothing to create. Running from source, create your own Google OAuth client first (see
   [YouTube setup](#youtube-setup), about 10 minutes, once).
3. Run the wizard:
   ```powershell
   shortlark setup        # or: ShortlarkCLI.exe setup
   ```
   It installs FFmpeg with winget if needed, connects to OBS, reads OBS's Recording Path,
   lets you pick the facecam source from a list and logs you in to YouTube (from source,
   it first copies your `client_secret.json`).
4. Check everything:
   ```powershell
   shortlark doctor
   ```
5. Start it before you go live:
   ```powershell
   shortlark run          # or double-click ShortlarkTray.exe
   ```
   Press the Save Replay hotkey. A toast appears when the Short is ready for review. Open
   **Review** in the window (or `shortlark queue review` and `queue approve`), approve it,
   and another toast appears when it's on YouTube.

Running `shortlark` (or double-clicking `ShortlarkCLI.exe`) with no arguments shows
a menu.

## Windows release (maintainers)

This `free` branch is **Shortlark Free**, the public edition. The
[release workflow](.github/workflows/release.yml) runs when a `free-v*` tag (like
`free-v1.5.0`) is pushed
(an ordinary branch push does not publish a release). It builds the dashboard, CLI, and tray
executables, bundles Python dependencies and FFmpeg 9.1, then publishes a portable ZIP and a
Windows installer. Releases target Windows 10/11 x64. OBS, sign-ins and AI keys are not
bundled. Shortlark's Desktop OAuth client is: the workflow writes it to
`src/stream_clipper/data/google_client.json` from the `GOOGLE_DESKTOP_CLIENT_JSON` repository
secret, checks it with `scripts/check_google_client.py`, and fails a tag build without it.
The file is git-ignored and the secret scan refuses it. The smoke test checks that `Shortlark.exe` contains its window (pywebview,
pythonnet and the WebView2 library; exit code 2 if not) and FFmpeg. pywebview and pythonnet
ship their own PyInstaller hooks, so no extra build flags are needed. FFmpeg's license, build README, and source notice ship with the packages. The
executables are unsigned, so Windows SmartScreen may show a warning.

---

## YouTube setup

From 1.5, release builds sign in through Shortlark's own Google app; press **Sign in to
YouTube** and you're done. The steps below are for running from source (or 1.4 and
earlier), where you need **your own** Google OAuth client. It's free.

1. Go to <https://console.cloud.google.com/>, then create a project (e.g. "Shortlark").
2. **APIs & Services > Library**: search **YouTube Data API v3** and click **Enable**.
3. **Google Auth Platform** (formerly "OAuth consent screen"):
   - *Branding*: app name "Shortlark", your email.
   - *Audience*: User type **External**. While it's in **Testing**, add your Google account
     under *Test users*.
   - *Data access*: add the scopes `.../auth/youtube.upload` and
     `.../auth/youtube.readonly`. That is all Shortlark asks for: it uploads new Shorts and
     reads your channel name. It cannot edit, delete or reschedule videos already on your
     channel.
4. **Clients > Create client**: Application type **Desktop app**, then **Create**, then
   **Download JSON**.
   - The file must start with `{"installed": ...`. If yours starts with `{"web": ...` you
     picked "Web application". Make a Desktop app client instead (the app tells you this
     too).
5. Run `shortlark setup` (or `youtube-login`). When the browser opens:
   - pick your **main Google account**,
   - then on the next screen pick the channel you want Shortlark to upload to (brand
     accounts are listed there),
   - approve the permissions. The app prints which channel it got. If it's the wrong one,
     run `shortlark youtube-login` again.
   - Versions 1.3-1.5 also asked for `youtube.force-ssl` (edit access). From 1.6 a sign-in
     with that access is not used: sign in once more and Shortlark asks Google to withdraw
     the old access first.
   - The API compliance audit for publishing public/unlisted videos is separate from Google
     OAuth consent verification. Google says a sensitive-scope review may be required for
     public apps; personal-use apps can qualify for an exception. See
     [Google's OAuth verification guidance](https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification).
6. **Stop logins from expiring:** in *Google Auth Platform > Audience*, click **Publish
   app** ("In production"). In *Testing* mode, Google expires the login after 7 days and
   uploads pause with an `invalid_grant` message. For a personal tool you don't need
   Google's verification; you'll just see an "unverified app" warning once at login (click
   *Advanced > Go to Shortlark*).

The login is saved to `%APPDATA%\StreamClipper\token.json`, readable only by your Windows
user. Secrets never go in the project folder.

### Limits you should know (checked against Google's official docs, Dec 2026)

| Limit | What it is | What Shortlark does |
|---|---|---|
| **API quota** | `videos.insert` has a dedicated bucket of **100 uploads/day** (1 unit per call). Other API methods share a **10,000-unit/day** bucket; quota resets at midnight Pacific Time. | Only approved Shorts are uploaded. When the upload bucket is used up (YouTube reports `quotaExceeded`, or 429 `rateLimitExceeded` for "Video Uploads per day"), uploads pause until midnight Pacific Time without using up attempts. The Dashboard's **Today** card shows uploads left by this app's own count; YouTube has no API for remaining quota. For more, use Google's YouTube API quota extension form; the developer policies allow one API project per app, so don't spread uploads over extra projects. |
| **Channel daily upload limit** | Separate from API quota. YouTube doesn't publish a number. Verifying the channel's phone number in *YouTube Studio > Settings > Channel > Feature eligibility* gives a higher daily limit. | On `uploadLimitExceeded`, pauses for `limit_pause_hours` (default 6) and tries again. **Try uploads now** on the Dashboard (or signing in again, or `queue retry --now`) tries at once. |
| **API compliance audit** | Google's current upload guide says uploads from unverified API projects are not restricted to private and an API Compliance Audit is not required to upload public or unlisted videos. Channel/account restrictions can still affect publishing. | Uploads use the visibility you chose when approving; a scheduled Short is uploaded private with YouTube's `publishAt`, so YouTube makes it public at that time. The uploader warns if YouTube reports another privacy. |
| **Testing-mode login** | Refresh tokens expire after **7 days**. | Pauses uploads (AUTH), shows a toast explaining the fix, and resumes when you log in again. |
| **Shorts length** | Vertical or square videos up to **3 minutes** count as Shorts. | Clips longer than `max_seconds` (180) keep the last 3 minutes. |

Shortlark's upload list (`%APPDATA%\StreamClipper\queue.sqlite3`) keeps each Short's file
path, title, description, tags, chosen visibility and publish time, upload status and the
YouTube video ID. Finished, failed and discarded entries are removed after 30 days; the
clip files themselves are never deleted unless you turn on `delete_clip_after_upload`.

YouTube says an active Community Guidelines strike can keep scheduled videos private during
the penalty period; reschedule after the freeze. Shorts between one and three minutes with an
active Content ID claim may also be blocked from playback. See
[Community Guidelines strike effects](https://support.google.com/youtube/answer/2802032) and
YouTube's [Shorts length rules](https://support.google.com/youtube/answer/15424877).

---

## Commands

| Command | What it does |
|---|---|
| `shortlark` | Menu |
| `shortlark setup` | Guided wizard (FFmpeg, OBS, folder, facecam, YouTube) |
| `shortlark doctor [--offline]` | Checks FFmpeg, encoder, folders, OBS connection, facecam in the live scene, replay buffer running, clip length, YouTube login, queue |
| `shortlark run` | Watch for replays, clip, upload. Ctrl+C stops after the current clip. |
| `shortlark sources` | Lists sources in the live scene with their positions and marks your facecam |
| `shortlark youtube-login [--no-browser]` | Sign in to YouTube |
| `shortlark queue review` | Shorts waiting for your approval, with a suggested publish time |
| `shortlark queue approve ID [--title T] [--description D] [--tags a,b] [--privacy schedule\|unlisted\|private\|public] [--publish-at "YYYY-MM-DD HH:MM"]` | Approve one Short so it uploads with these values (anything left out keeps its current text) |
| `shortlark queue discard ID` | Never upload this Short (the file is kept) |
| `shortlark delete-my-data [--yes]` | Disconnect YouTube and delete what Shortlark keeps, on this PC and on shortlark.in |
| `shortlark clip FILE [--no-obs] [--upload/--no-upload] [--output DIR]` | Make a Short from any file |
| `shortlark queue list [--status S]` | Show uploads |
| `shortlark queue retry [ID] [--now]` | Retry failed uploads (`--now` also lifts limit/login pauses) |
| `shortlark queue add FILE [--title T] [--scene S]` | Add an existing video for review |
| `shortlark queue clear [done\|failed\|discarded\|pending\|all]` | Tidy the list (never deletes video files) |
| `shortlark config` | Shows every setting and where it came from (password masked) |
| `Shortlark.exe` | Windows dashboard for clipper setup, review and the upload queue |
| `shortlark tray` / `ShortlarkTray.exe` | Tray app |

`--config PATH` goes before the command: `shortlark --config D:\sc.toml run`.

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
| `youtube.privacy` | `unlisted` | Visibility picked first in Review when you don't schedule: `private`, `unlisted` or `public` |
| `youtube.ai_titles` | `true` | Ask shortlark.in for a title and description from each Short's sound (Settings: **AI titles**) |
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
| `youtube.client_secret_file` / `token_file` | `""` | Google OAuth client and sign-in; default `%APPDATA%\StreamClipper\...` |
| `general.timezone` | `Asia/Calcutta` | For `{time}` in titles |
| `general.notifications` | `true` | Windows toasts |
| `general.log_level` | `INFO` | Logs: `%APPDATA%\StreamClipper\logs` (5 files of 1 MB). Keys, tokens and passwords are removed from logs. |

### Review, AI titles and publish times

**Every Short waits for you.** A new Short goes to **Review** with its template title. It is
uploaded only after you approve that one Short; there is no automatic or bulk publishing.
When you approve you can change the title (up to 100 characters, no `<` or `>`), the
description (up to 5000 bytes) and the tags, and pick:

- **Schedule**: uploaded now as *private*, and YouTube makes it public at the time you
  choose (at least 15 minutes ahead). Review suggests the next free time in the window
  below, a gap after the Shorts you already scheduled.
- **Unlisted**, **Private** or **Public**: uploaded with that visibility straight away.

Made for kids is always *No* and the category comes from `youtube.category_id` (Gaming);
Review shows both. **Discard** keeps the file but never uploads it.

| Key | Default | Meaning |
|---|---|---|
| `youtube.shorts_window_enabled` | `true` | Set `false` to suggest any time of day |
| `youtube.shorts_window_start` / `shorts_window_end` | `10:00` / `22:00` | Asia/Kolkata window for suggested times |
| `youtube.shorts_gap_hours` | `2.0` | Gap between suggested times |

**AI titles.** With `youtube.ai_titles` on (the default), Shortlark cuts up to the first 3
minutes of the Short's sound with FFmpeg (small Ogg/Opus mono audio, no video) and sends it
with your short-lived YouTube access token to shortlark.in. shortlark.in checks the token with
Google, asks Gemini for a title and description, and returns them; the sound and the text are
not kept. It is free for 10 Shorts per channel a day (UTC). The suggestion appears in Review
when ready; **Write with AI again** asks for a new one, and once the day's 10 are used the
template text stays and you can write your own. Older `youtube.ai_provider`, `ai_model`,
`ai_api_key` settings and the old scheduler's `youtube.shorts_cutoff_date`,
`shorts_max_videos`, `shorts_transcript_sources`, `shorts_max_attempts`,
`shorts_caption_wait_hours` and `ai_min_interval_seconds` are ignored.
`SHORTLARK_SERVICE_URL` points the app at a local server for development (https, or http to
localhost only).

**What is kept and for how long.** On your PC: the sign-in (`token.json`), your settings,
the upload list (finished entries removed after 30 days) and logs. The channel name saved
with the sign-in is checked again, or forgotten, every 30 days. shortlark.in keeps your
channel ID and name and daily AI counts for at most 30 days (see
https://shortlark.in/legal/privacy). **Settings > Disconnect and delete my data** (or
`shortlark delete-my-data`) asks shortlark.in to delete your channel's data, asks Google to
withdraw Shortlark's access, deletes the sign-in and removes uploaded entries and their video
IDs from the list. It never changes or deletes anything on YouTube. You can also remove
Shortlark's access at <https://myaccount.google.com/permissions>.

**Upgrading from 1.3-1.5.** The old daily "Shortlark Shorts" task, the scheduler's database
(`shorts-scheduler.sqlite3`) and the downloaded caption tool (`%APPDATA%\StreamClipper\yt-dlp`)
are removed when the app starts; the installer removes the task too. Shorts that were waiting
to upload move to Review so you can approve them. Videos the old scheduler already scheduled
on YouTube are not changed.

Official references: [YouTube upload/audit guidance](https://developers.google.com/youtube/data/guides/uploading_a_video),
[videos.insert and `publishAt`](https://developers.google.com/youtube/v3/docs/videos#status.publishAt),
[quota costs](https://developers.google.com/youtube/data/determine_quota_cost),
[OAuth refresh-token expiry](https://developers.google.com/identity/protocols/oauth2#expiration),
[revoking a token](https://developers.google.com/identity/protocols/oauth2/native-app#tokenrevoke),
[Shorts length/aspect ratio](https://support.google.com/youtube/answer/15424877).

### AI Shorts (preview)

With `[ai_shorts] enabled = true` (**Settings > AI Shorts**), each replay saved with the OBS
hotkey becomes one edited Short instead of a plain clip, and that Short goes to **Review**:

1. **Wait.** With `process_when = "after_stream"` (the default) nothing runs while OBS is
   streaming or recording; `live` works at once on a few CPU threads at low priority.
2. **Transcribe** on this PC with faster-whisper (`whisper_model`, `language`), and measure
   the loudness of the mic and game tracks (`mic_track`, `game_track`).
3. **Plan.** The words with timings, loudness per second, quiet stretches and the game name
   go to `POST https://shortlark.in/api/v1/ai/edit-plan` with your YouTube access token
   (like AI titles; `SHORTLARK_SERVICE_URL` for a local server). The answer is checked: 1-3
   kept ranges, a hook, title, description, 3-5 hashtags, Roman captions for Hindi, and up to
   3 zooms. Anything unusable is replaced by a safe default (the whole replay, zooms on the
   loudest game moments). No speech: the whole replay with the template title and no AI.
4. **Render** once with FFmpeg: the kept parts, pauses cut, the layout (below), word-by-word
   captions in `caption_style` `bold`, `clean` or `boxed`, the hook, and with `zooms = true`
   smooth 1.0 → 1.15 punch-ins on the gameplay (the cam panel is not zoomed).
5. **Review.** One item with the file, the AI title, description and tags, an **AI edit**
   label and a suggested publish time. **Approve & upload** uploads exactly that, like any
   Short; **Make the edit again** plans and renders it again; **Discard** never uploads it.

Each step is saved, so a restart continues where it stopped. Temporary problems are retried
with backoff (`max_attempts`); the AI's daily limit waits for its Retry-After; a refused
sign-in or a missing speech engine holds the Short with a plain message and **Retry**. AI
Shorts never upload, schedule or edit anything on YouTube themselves. With
`clip.delete_source_after_clip` the replay is deleted only after its Short leaves Review, so
it can be made again. Finished AI jobs are forgotten after 30 days, and **Disconnect and
delete my data** forgets them at once. Files go to `output_dir` (default
`Desktop\Shortlark AI Shorts`).

**Full-screen cam.** In a scene where the cam covers the screen, the Short is the full cam
cropped to 9:16, and the crop follows the face: positions are median-smoothed, small moves
inside a dead zone (4% of the width) are ignored, and the crop glides to the face's new
place with an eased start and stop, never faster than 25% of the width per second, always
inside the picture. A replay that switches between a corner-cam scene and a full-screen cam
scene uses each scene's own layout and cuts between them exactly at the switch.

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

- **Tray app:** `pip install -e ".[gui]"` then `shortlark tray`, or use
  `ShortlarkTray.exe` from the release zip. It has Start/Stop, Review Shorts (opens the
  window), Open clips folder, Check setup, Upload queue, Retry, Log in to YouTube, Edit settings and Open log. Put a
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
| *OBS rejected the WebSocket password* | `shortlark setup` again, or fix `STREAMCLIPPER_OBS_PASSWORD` in `%APPDATA%\StreamClipper\.env`. |
| Facecam WARN in doctor | The live scene doesn't show a source with that exact name. Run `shortlark sources` and copy the name. |
| Every clip is a centre crop | The cam was hidden or OBS was unreachable when you pressed the hotkey. Set `clip.fallback_facecam` to your usual cam box. |
| *Replay buffer NOT running* | Click *Start Replay Buffer*, or enable auto-start in OBS's Output settings. |
| *FFmpeg was not found* | `winget install Gyan.FFmpeg`, then open a **new** terminal. |
| *...is for a 'Web application' OAuth client* | Create a **Desktop app** client and download that JSON. |
| *invalid_grant ... 'Testing' mode* | Publish the OAuth app (step 6 of YouTube setup), then `shortlark youtube-login`. |
| Uploaded to the wrong channel | `shortlark youtube-login` and pick the brand account on the second screen. |
| *daily upload limit* / *uploads for today are used up* | Nothing to do: uploads resume automatically, and each waiting Short says until when. Phone-verify the channel for a higher limit, then press **Try uploads now**. |
| *Sign in to YouTube once more* | Your sign-in is from 1.5 or earlier and has edit access Shortlark no longer uses. Sign in again; the old access is withdrawn. |
| A Short isn't uploading | It is waiting in **Review**. Approve it there (or `queue approve ID`). |
| *AI titles for today are used* | The channel's 10 free AI titles for the day are used. Write the title yourself, or press **Write with AI again** tomorrow. |
| Upload failed for good | **Your Shorts** shows the reason. Fix it, then press **Upload now** on that clip (or `queue retry`). |
| Approved clips sit at *Waiting to upload* | Clips upload only while the Clipper is on (window or tray app). Press **Start**, or **Upload now** to upload them without watching OBS. |
| *Another Shortlark app is uploading* (log) | Only one app on the PC uploads at a time, so the tray app and the window never upload a clip twice. The other one takes over when the first closes. |
| A replay was skipped | Pressed twice within 5 s, the file was tiny/corrupt, or it existed before `run` started. See the log. |
| The window looks plain and old | WebView2 is missing; install Microsoft's Evergreen Bootstrapper from <https://developer.microsoft.com/microsoft-edge/webview2/consumer/>. |
| Someone is helping you | **Logs > Copy for help** copies recent log lines. Keys and passwords are never in the logs. |
| Logs | `%APPDATA%\StreamClipper\logs\stream-clipper.log` (also the **Logs** page) |

---

## Sharing with someone else

Give them the release zip (or this repo), **not** your files from
`%APPDATA%\StreamClipper`. Each person must:

1. sign in with their own YouTube channel. Never share your `token.json`: anyone with it can
   upload to your channel,
2. install FFmpeg (the wizard does it). It isn't bundled because FFmpeg is GPL,
3. run `ShortlarkCLI.exe setup`, then `doctor`.

For non-technical friends: `ShortlarkTray.exe`, then *Check setup (doctor)*.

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
git tag v1.2.0
git push origin v1.2.0
```
GitHub Actions builds the GUI, CLI, and tray executables with PyInstaller, bundles FFmpeg,
and attaches a portable ZIP and Windows installer to a GitHub Release.

### Pushing this project to GitHub (first time)

Create an **empty** repository called `shortlark` on GitHub (no README or license),
then in the project folder:

```bash
git init -b main                      # skip if the folder already has .git
python scripts/secret_scan.py         # must say "nothing found"
git add .
git status                            # check: no client_secret*.json, token.json or .env
git commit -m "Shortlark 1.2.0"
git remote add origin https://github.com/shad0w7en/shortlark.git
git push -u origin main
git tag v1.2.0
git push origin v1.2.0                # builds the .exe release
```

Optional: block secret commits locally with a pre-commit hook:
```bash
printf '#!/bin/sh\npython scripts/secret_scan.py\n' > .git/hooks/pre-commit
chmod +x .git/hooks/pre-commit        # Git Bash on Windows
```

## License

The Shortlark source is MIT licensed. Windows releases also bundle FFmpeg under its
GPL license; see `licenses/ffmpeg` in the release package for the license, build README,
and source notice.

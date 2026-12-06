# Shortlark

<p align="center"><img src="docs/images/logo.png" alt="Shortlark logo" width="240"></p>

Made by Shadow7en: [Insta: Shadow7en](https://www.instagram.com/shadow7en/) · [YT: Shadow7en](https://www.youtube.com/@Shadow7eN)

*Formerly Stream Clipper. Your settings and data stay in `%APPDATA%\StreamClipper`.*

Press OBS's **Save Replay** hotkey during a stream, and a **1080x1920 (9:16) YouTube Short**
is made and queued for upload: gameplay on top, your facecam below. A Windows dashboard
provides setup, clipping controls, upload status, and a preview-first Shorts scheduler.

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

**Windows release (no Python or FFmpeg install needed).** From the
[Releases page](https://github.com/shad0w7en/shortlark/releases), either download the
portable ZIP and extract it, or run the Windows installer. Open `Shortlark.exe`. A setup
wizard connects OBS, your Google project, your YouTube channel and your AI key. The window has
a Dashboard, Upcoming schedule, Needs review, Logs and Settings, in light or dark. The
Dashboard's **Today** card shows uploads left today, clips waiting to upload, unlisted
Shorts not scheduled yet and how many are scheduled; **Your Shorts** shows live progress
(making a Short, upload percentage, which Short scheduling is on, paused uploads with
**Try uploads now**) and each recent Short's step, from upload to scheduled. One Google
sign-in is used for uploads and scheduling. OBS Studio
is still required for replay capture; each user also needs their own Google Desktop OAuth
client and AI provider key for AI metadata.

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
2. **YouTube:** create your own Google OAuth client (see [YouTube setup](#youtube-setup),
   about 10 minutes, once).
3. Run the wizard:
   ```powershell
   shortlark setup        # or: ShortlarkCLI.exe setup
   ```
   It installs FFmpeg with winget if needed, connects to OBS, reads OBS's Recording Path,
   lets you pick the facecam source from a list, copies your `client_secret.json` and
   logs you in to YouTube.
4. Check everything:
   ```powershell
   shortlark doctor
   ```
5. Start it before you go live:
   ```powershell
   shortlark run          # or double-click ShortlarkTray.exe
   ```
   Press the Save Replay hotkey. A toast appears when the Short is ready, and another when
   it's on YouTube (unlisted by default).

Running `shortlark` (or double-clicking `ShortlarkCLI.exe`) with no arguments shows
a menu.

## Windows release (maintainers)

The [release workflow](.github/workflows/release.yml) runs when a `v*` version tag is pushed
(an ordinary branch push does not publish a release). It builds the dashboard, CLI, and tray
executables, bundles Python dependencies and FFmpeg 9.1, then publishes a portable ZIP and a
Windows installer. Releases target Windows 10/11 x64. OBS, per-user OAuth files, and AI keys are
not bundled. The smoke test checks that `Shortlark.exe` contains its window (pywebview,
pythonnet and the WebView2 library; exit code 2 if not) and FFmpeg. pywebview and pythonnet
ship their own PyInstaller hooks, so no extra build flags are needed. FFmpeg's license, build README, and source notice ship with the packages. The
executables are unsigned, so Windows SmartScreen may show a warning.

---

## YouTube setup

Everyone who uses Shortlark needs **their own** Google OAuth client. It's free.

1. Go to <https://console.cloud.google.com/>, then create a project (e.g. "Shortlark").
2. **APIs & Services > Library**: search **YouTube Data API v3** and click **Enable**.
3. **Google Auth Platform** (formerly "OAuth consent screen"):
   - *Branding*: app name "Shortlark", your email.
   - *Audience*: User type **External**. While it's in **Testing**, add your Google account
     under *Test users*.
   - *Data access*: add the scopes `.../auth/youtube.upload`, `.../auth/youtube.readonly`,
     and `.../auth/youtube.force-ssl`. The last scope is needed to read captions and update
     existing video details/schedules; Google grants it broad edit/delete access to YouTube
     videos, captions, ratings and comments.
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
   - If you already had a saved login before adding `youtube.force-ssl`, run
     `shortlark youtube-login` again; a refresh token does not gain newly requested
     scopes by itself.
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
| **API quota** | `videos.insert` has a dedicated bucket of **100 uploads/day** (1 unit per call). Other API methods share a **10,000-unit/day** bucket. `captions.list` costs 50 units, caption download 200, `videos.update` 50; quota resets at midnight Pacific Time. | Discovery checks all eligible videos; the scheduler handles every due Shorts job each run unless you set a cap. When the upload bucket is used up (YouTube reports `quotaExceeded`, or 429 `rateLimitExceeded` for "Video Uploads per day"), uploads pause until midnight Pacific Time without using up attempts. The Dashboard's **Today** card shows uploads left by this app's own count; YouTube has no API for remaining quota. For more, use Google's YouTube API quota extension form; the developer policies allow one API project per app, so don't spread uploads over extra projects. |
| **Channel daily upload limit** | Separate from API quota. YouTube doesn't publish a number. Verifying the channel's phone number in *YouTube Studio > Settings > Channel > Feature eligibility* gives a higher daily limit. | On `uploadLimitExceeded`, pauses for `limit_pause_hours` (default 6) and tries again. **Try uploads now** on the Dashboard (or signing in again, or `queue retry --now`) tries at once. |
| **API compliance audit** | Google's current upload guide says uploads from unverified API projects are not restricted to private and an API Compliance Audit is not required to upload public or unlisted videos. Channel/account restrictions can still affect publishing. | Uploads use your `youtube.privacy` setting (default `unlisted`); the uploader warns if YouTube reports another privacy. |
| **Testing-mode login** | Refresh tokens expire after **7 days**. | Pauses uploads (AUTH), shows a toast explaining the fix, and resumes when you log in again. |
| **Shorts length** | Vertical or square videos up to **3 minutes** count as Shorts. | Clips longer than `max_seconds` (180) keep the last 3 minutes. |

After `schedule-shorts`, the CLI reports this app's locally tracked API units for the current
Pacific-time quota day and `videos.insert` calls separately from the default 100-call upload
bucket. It does not infer project-wide remaining quota from that local count. If Google returns
`quotaExceeded`, the CLI reports that the applicable project quota is exhausted. Tracking starts
when this version first makes API calls; it cannot recover earlier usage or count calls from other
apps using the same Google Cloud project. For authoritative project-wide usage, check the
YouTube Data API v3 quota page in Google Cloud Console.

Transcript lookup tries yt-dlp first (subtitles only, no cookies, only the original-language
auto caption, never a machine translation), then the official YouTube Data API. The order is
set by `youtube.shorts_transcript_sources`. yt-dlp requests are at least 20 seconds apart,
even across runs. An HTTP 429 or a "confirm you're not a bot" check stops yt-dlp for 1 hour,
doubling while it repeats (up to 24 hours). API caption lookups cost about 250 units per
video, so they stop once the app's own count for the day would leave less than 1,000 units
for scheduling. Found transcripts are saved and never fetched again. Per-Short job state,
transcripts, generated text, attempts, next retry time and event history live in
`%APPDATA%\StreamClipper\shorts-scheduler.sqlite3`; view them with `shortlark shorts list`,
`shortlark schedule-shorts --history [VIDEO_ID]`, or in the window's **Upcoming schedule**,
**Needs review** and **Logs** pages. These read the local queue and do not contact YouTube.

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
| `shortlark youtube-login [--no-browser]` | Sign in to YouTube (used for uploads and scheduling) |
| `shortlark schedule-shorts [--apply] [--max-videos N] [--video VIDEO_ID] [--history [VIDEO_ID]]` | Preview/schedule eligible unlisted Shorts or inspect persistent job history. `--video` handles only that Short (repeatable) and reuses its previewed text |
| `shortlark shorts list [--status S]` | Every Short in the scheduler queue: status, attempts, next try, publish time, last error |
| `shortlark shorts retry VIDEO_ID... \| --all` | Retry waiting or failed Shorts now (skips backoff and the attempt limit) |
| `shortlark shorts skip VIDEO_ID` / `shorts remove VIDEO_ID` | Leave a Short alone / forget it and its history |
| `shortlark shorts automation on [--time HH:MM] \| off \| status` | Daily automatic scheduling with Windows Task Scheduler |
| `shortlark clip FILE [--no-obs] [--upload/--no-upload] [--output DIR]` | Make a Short from any file |
| `shortlark queue list [--status S]` | Show uploads |
| `shortlark queue retry [ID] [--now]` | Retry failed uploads (`--now` also lifts limit/login pauses) |
| `shortlark queue add FILE [--title T] [--scene S]` | Queue an existing video |
| `shortlark queue clear [done\|failed\|pending\|all]` | Tidy the list (never deletes video files) |
| `shortlark config` | Shows every setting and where it came from (password masked) |
| `Shortlark.exe` | Windows dashboard for clipper setup, upload queue, and Shorts scheduling |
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
| `youtube.privacy` | `unlisted` | `private`, `unlisted` or `public` |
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
| `youtube.client_secret_file` / `token_file` | `""` | Google OAuth client and sign-in, used for uploads and scheduling; default `%APPDATA%\StreamClipper\...` |
| `general.timezone` | `Asia/Calcutta` | For `{time}` in titles |
| `general.notifications` | `true` | Windows toasts |
| `general.log_level` | `INFO` | Logs: `%APPDATA%\StreamClipper\logs` (5 files of 1 MB, plus `failures.log` for Shorts needing review). Keys, tokens and passwords are removed from logs. |

### Retitle and schedule Shorts

The independent `schedule-shorts` job checks only **unlisted** videos on your selected
channel, uploaded after `youtube.shorts_cutoff_date`, no longer than 180 seconds, and
portrait or square. Private videos are never candidates, and a video is never updated twice:
once it is private with a publish time it is no longer eligible.

**Order of work.** New Shorts that were never tried go first, oldest first. Then Shorts whose
text is ready, then manual retries, and automatic retries last, only after their wait has
passed. The channel is checked for new uploads again before each retry, so a waiting or failed
video never blocks others.

**Retries.** A failed attempt (network or server error, an invalid AI reply) is retried after
60 seconds, then 120, 240 and so on (plus up to 25% random jitter, at most 6 hours, longer if
a `Retry-After` says so). After `youtube.shorts_max_attempts` (3) attempts it goes to **needs
manual review**. Rate limits, quota limits and captions that are not ready yet do not count as
attempts: the video just waits. If captions are still missing `shorts_caption_wait_hours` (48)
after upload, or YouTube refuses an update permanently, it goes to manual review straight away.
Each Short in review is written to `%APPDATA%\StreamClipper\logs\failures.log` with its title,
link and every error, and Windows shows a notification.

**Manual retry.** `shortlark shorts retry VIDEO_ID` (or `--all`) retries any waiting or
failed Short on the next run without waiting for its backoff or the attempt limit. It runs
after new Shorts and still respects the 20-second yt-dlp gap, any yt-dlp cooldown and the API
quota; the run prints why it has to wait. `shorts skip` leaves a Short alone (undo with
`shorts retry`); `shorts remove` forgets it, and a still-eligible Short is then found again as
new.

The run summary reports per-video lookup counts for both sources and any API limit reason or
yt-dlp HTTP 429. These are video lookups, not individual HTTP request counts; YouTube does not
publish a fixed yt-dlp request allowance or return an exact remaining API quota in these errors.
`schedule-shorts --history [VIDEO_ID]` shows per-video events. Only one scheduler run can
happen at a time (app, command line or daily task); a second one stops with a message.

The transcript is sent to the configured AI provider to generate a title (under 90 characters)
and a short, transcript-grounded description with hashtags. The prompt treats transcript text
as data, not instructions. Every description sent to YouTube ends with a short note: it was
scheduled with Shortlark, a free tool for streamers, and viewers who want to use it or need
help can reach Shadow7en on [Insta](https://www.instagram.com/shadow7en/) or
[YT](https://www.youtube.com/@Shadow7eN). The note is added once and the AI text is
shortened if needed to stay within YouTube's 5000-byte limit. Preview is the default:

```powershell
shortlark schedule-shorts
shortlark schedule-shorts --apply
```

The preview still sends transcripts to the AI API, but makes no YouTube changes. `--apply`
performs one `videos.update` for each video, setting title, description, private visibility
and future `publishAt` together while retaining existing tags/category and other writable
video settings. It starts no earlier than the next day, uses Asia/Kolkata, defaults to a
10:00-22:00 window, and keeps the configured gap from already-scheduled private videos.
Each run discovers all eligible videos and handles every due job by default (Shortlark sets
no cap of its own; YouTube's quota still applies). One failed item is logged and does not stop the
rest. `--max-videos N` or `youtube.shorts_max_videos` changes the per-run cap; `0` means
unlimited. Each Short is scheduled as soon as its text is ready, so a stopped run loses
nothing. If YouTube's API quota or rate limit is reached while scheduling, the run ends
straight away; Shorts whose text is ready stay ready, and the next run schedules them. To carry
on the same day, choose another Google client for scheduling and press **Run now** again.
If the AI key, model or account is wrong (for example no credits left), the
run stops before touching any Short and tells you what to fix; the configured model is
checked once per run. The regular uploader/clip hotkey path remains separate.

Settings are under `[youtube]` in `config.toml` or the user's app-data `.env`:

| Key | Default | Meaning |
|---|---|---|
| `youtube.shorts_cutoff_date` | `2026-01-01` | ISO date (`YYYY-MM-DD`); only videos uploaded strictly after it are eligible. For example, `2026-01-01` excludes Jan 1 and earlier. |
| `youtube.shorts_max_videos` | `0` | Most due jobs per run (Settings: **Most Shorts per run**); `0` means all of them |
| `youtube.shorts_window_enabled` | `true` | Set `false` to remove the daily time window |
| `youtube.shorts_window_start` / `shorts_window_end` | `10:00` / `22:00` | Asia/Kolkata scheduling window |
| `youtube.shorts_gap_hours` | `2.0` | Minimum gap between scheduled Shorts |
| `youtube.shorts_transcript_sources` | `["yt-dlp", "youtube_api"]` | Transcript sources, in the order to try them; leave one out to turn it off |
| `youtube.shorts_max_attempts` | `3` | Failed attempts (limits and missing captions not counted) before manual review |
| `youtube.shorts_caption_wait_hours` | `48` | Send a Short to manual review if captions are still missing this long after upload |
| `youtube.ai_provider` | `gemini` | `gemini`, `claude` or `gpt` |
| `youtube.ai_model` | `gemini-3.5-flash-lite` | Provider model ID |
| `youtube.ai_api_key` | `""` | Secret; set in `%APPDATA%\StreamClipper\.env` as `STREAMCLIPPER_YOUTUBE_AI_API_KEY` |
| `youtube.ai_min_interval_seconds` | `4.0` | Minimum time between AI requests; 429 responses are retried using `Retry-After` |
| `youtube.dry_run` | `auto` | `on`: never upload or change anything on YouTube; uploads and scheduling are only logged. `auto` is on only for a development copy (`STREAMCLIPPER_DEV=1`), otherwise off |

Google's current Gemini pricing page lists **`gemini-3.5-flash-lite`** as free on the standard
Gemini API tier. On the free tier, Google may use submitted content to improve its products;
review its current terms before sending transcripts. Claude and GPT providers are configurable
but their API usage is billed or requires available credits. Keep the provider key in the
per-user `.env`, never in the repository or a committed config file.

In the Shortlark window, open **Settings**. Set the provider, model and key under **AI for
titles and descriptions** (**Test key and model** checks them), and the cutoff, times, gap and
maximum videos per run under **When Shorts go public**, then press **Save**. On the Dashboard,
press **Preview next run** and inspect the proposed metadata and times before **Run now**.

Scheduling uses the same Google client and sign-in as uploads. Up to 1.3.1 it could use a
second Google project; that setting is now ignored (its files are left alone), so scheduling
uses the upload sign-in. YouTube's developer policies allow one Google project per app, so
don't swap projects to get more quota; ask Google for more instead (see Limits above).

For a CLI first run, open the per-user `.env` with
`notepad "$env:APPDATA\StreamClipper\.env"` and add
`STREAMCLIPPER_YOUTUBE_AI_API_KEY=your-key-here` (replace the placeholder with your key).
Then set `youtube.shorts_cutoff_date` in `%APPDATA%\StreamClipper\config.toml`. Run
`shortlark schedule-shorts` to preview. Inspect the proposed metadata and times before
running `shortlark schedule-shorts --apply`. The preview calls the configured AI provider
and sends it the transcripts, but it does not change YouTube.

The local quota meter is an estimate from this app only; Google Cloud Console remains
authoritative for the project's total quota.

Official references checked for this feature: [YouTube upload/audit guidance](https://developers.google.com/youtube/data/guides/uploading_a_video),
[videos.update](https://developers.google.com/youtube/data/reference/rest/v3/videos/update),
[caption listing](https://developers.google.com/youtube/data/reference/rest/v3/captions/list),
[caption download](https://developers.google.com/youtube/data/reference/rest/v3/captions/download),
[quota costs](https://developers.google.com/youtube/data/determine_quota_cost),
[OAuth refresh-token expiry](https://developers.google.com/identity/protocols/oauth2#expiration),
[Shorts length/aspect ratio](https://support.google.com/youtube/answer/15424877),
and [Gemini models/pricing](https://ai.google.dev/gemini-api/docs/models) /
[pricing](https://ai.google.dev/gemini-api/docs/pricing).

After you have reviewed a preview and want unattended changes, turn on daily automation with
the **Automatic scheduling** switch on the Dashboard (or in Settings), or from the command line:

```powershell
shortlark shorts automation on            # or: ShortlarkCLI.exe shorts automation on
shortlark shorts automation on --time 08:30
shortlark shorts automation off
```

This creates a Windows Task Scheduler task, "Shortlark Shorts", that schedules new Shorts
every day at 09:00 (or the time you give) as your Windows user, with no window: it runs
`Shortlark.exe --run-shorts` (or `pythonw -m stream_clipper.background` from source). If the
PC was off or asleep at that time, it runs as soon as it can; it never starts a second copy
while one is running. Nothing on YouTube changes automatically until you turn this on. Opening
the Shortlark window updates an older task (one that opened a console window, or points at a
folder the app has moved from) and keeps its time. Sign in to Windows; the task writes to the app's rotating log
at `%APPDATA%\StreamClipper\logs\stream-clipper.log` and notifies you of failures, an expired
YouTube sign-in and Shorts that need review.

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

### AI Shorts (preview, off by default)

Turn it on in **Settings > AI Shorts** (or `[ai_shorts] enabled = true`). Then each OBS
replay becomes a finished, scheduled Short with no extra clicks:

1. **Save Replay** in OBS. The replay is saved as a job at once, with the OBS scene and
   facecam position, so nothing is lost if the PC restarts.
2. By default the work waits until OBS stops streaming and recording (or is closed), so the
   game keeps the GPU. **Make Shorts during the stream** works at once instead, on a few CPU
   threads and at low priority.
3. Speech is recognised on this PC (faster-whisper, `large-v3-turbo`, NVIDIA GPU if
   available, otherwise CPU), with the time of every word.
4. The AI (your provider and key from the scheduler settings) picks the best part, writes a
   short hook, the title, description and hashtags. Hindi words are written in Roman letters
   (Hinglish) for captions.
5. Shortlark checks everything the AI sent back. Pauses are cut only where both your mic and
   the game are quiet, so action is never cut. One render makes the tall video with
   word-by-word captions above the facecam and the hook at the top.
6. The Short is uploaded as **private** and given the next free publish time: inside the
   window (default 10:00-22:00 India time), at least the gap apart from every other Short
   (AI or scheduler; the larger gap wins), never sooner than 30 minutes ahead. A full day
   carries over to the next day.

**What goes to the AI:** only the transcript words, their timings, loudness numbers per
second and the game name. Never the video, audio, your keys or file names. The transcript
is treated as untrusted text: the AI only returns data, which is checked, and it can never
run anything.

**When something goes wrong:**

| Situation | What happens |
|---|---|
| No speech | No captions and no speech-based cuts; a title from your title template; the AI is not asked. |
| AI unavailable | Retried with growing waits; after 5 tries the Short waits for you (**Retry**). |
| AI plan invalid or extreme | The whole clip is used instead. |
| Publish time already passed | A new time is picked. A Short is never published straight away. |
| YouTube quota or upload limit | The Short waits and continues after the limit resets (the project's daily uploads: midnight Pacific Time; the channel limit: `limit_pause_hours`). **Try uploads now** on the Dashboard tries at once. |
| PC crash or power cut | It continues from the last finished step. An upload that was cut off is continued, or checked on your channel. If it is still unclear, it waits for you: check YouTube Studio, then press **Upload again** only if it is not there. |
| Review before upload on | The Short waits for **Approve upload** on the Dashboard (**Watch** opens it). |

The replay is kept until the Short is made (and deleted after that only if
`clip.delete_source_after_clip` is on). The Shorts scheduler leaves AI Shorts alone and
plans around their times. With AI Shorts off, Shortlark works exactly as in v1.4.0.

Settings (`[ai_shorts]`): `enabled`, `process_when` (`after_stream` or `live`),
`review_before_upload`, `gap_hours`, `window_start`, `window_end`, `min_lead_minutes`,
`whisper_model`, `whisper_device` (`auto`, `cuda`, `cpu`), `language` (`hi` by default for
Hindi + English speech; `en` if you only speak English; empty = detect, which can translate
Hinglish into English),
`mic_track` and `game_track` (OBS tracks; 0 = use `clip.audio_tracks` / none), `quiet_db`,
`silence_seconds`, `captions`, `hook`, `max_attempts`, `output_dir` (empty = a
`Shortlark AI Shorts` folder on your Desktop, apart from the clipper's Shorts folder).

*Speech recognition in the installed app:* it is a separate program,
`speech\ShortlarkSpeech.exe` (about 285 MB, installed with Shortlark), started only while a
Short is being made, so the main programs stay quick to start. Two things are downloaded
once, on first use:

| Download | Size | When |
|---|---|---|
| Speech model (`large-v3-turbo`, from Hugging Face) | about 1.6 GB | first AI Short |
| NVIDIA GPU files (cuBLAS 12.9, NVIDIA's own wheel from PyPI, exact file and SHA-256 pinned) | about 553 MB download, 0.74 GB kept | first AI Short, only with an NVIDIA GPU |

Without the GPU files (no NVIDIA GPU, or the download failed) the CPU is used; a failed
download is tried again a day later. On an RTX 4070 Laptop GPU a 15-second replay took
about 7 seconds, including loading the model. Running from source, install the libraries
with `pip install -e ".[gui,captions]"` instead.

The same helper also looks for faces (twice a second, about 1 second per replay on the CPU)
with the YuNet face model from OpenCV's model zoo (227 KB, MIT licence, shipped in
`data/models` with its licence). Only positions are kept; no picture leaves the PC.

---

## Extras

- **Tray app:** `pip install -e ".[gui]"` then `shortlark tray`, or use
  `ShortlarkTray.exe` from the release zip. It has Start/Stop, Open clips folder,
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
| *OBS rejected the WebSocket password* | `shortlark setup` again, or fix `STREAMCLIPPER_OBS_PASSWORD` in `%APPDATA%\StreamClipper\.env`. |
| Facecam WARN in doctor | The live scene doesn't show a source with that exact name. Run `shortlark sources` and copy the name. |
| Every clip is a centre crop | The cam was hidden or OBS was unreachable when you pressed the hotkey. Set `clip.fallback_facecam` to your usual cam box. |
| *Replay buffer NOT running* | Click *Start Replay Buffer*, or enable auto-start in OBS's Output settings. |
| *FFmpeg was not found* | `winget install Gyan.FFmpeg`, then open a **new** terminal. |
| *...is for a 'Web application' OAuth client* | Create a **Desktop app** client and download that JSON. |
| *invalid_grant ... 'Testing' mode* | Publish the OAuth app (step 6 of YouTube setup), then `shortlark youtube-login`. |
| Uploaded to the wrong channel | `shortlark youtube-login` and pick the brand account on the second screen. |
| *daily upload limit* / *uploads for today are used up* | Nothing to do: uploads resume automatically, and each waiting Short says until when. Phone-verify the channel for a higher limit, then press **Try uploads now**. |
| *The Shorts scheduler is already running* | A run (in the app or the 9:00 daily task) is still going. Wait for it to finish, then press **Run now** again. A run that hits YouTube's quota ends by itself within about a minute. |
| Upload failed for good | `shortlark queue list` shows the reason. Fix it, then `queue retry`. |
| A replay was skipped | Pressed twice within 5 s, the file was tiny/corrupt, or it existed before `run` started. See the log. |
| Captions stopped downloading for every Short | YouTube changed something. **Settings > Caption downloader > Check for update** downloads the newest yt-dlp from PyPI (hash-checked) into `%APPDATA%\StreamClipper\yt-dlp`, used from the next run. **Use built-in version** undoes it; a download that will not load is dropped automatically. |
| The window looks plain and old | WebView2 is missing; install Microsoft's Evergreen Bootstrapper from <https://developer.microsoft.com/microsoft-edge/webview2/consumer/>. |
| Someone is helping you | **Logs > Copy for help** copies recent log lines. Keys and passwords are never in the logs. |
| Logs | `%APPDATA%\StreamClipper\logs\stream-clipper.log` (also the **Logs** page) |

---

## Sharing with someone else

Give them the release zip (or this repo), **not** your files from
`%APPDATA%\StreamClipper`. Each person must:

1. create **their own** Google Cloud project and **Desktop app** OAuth client (YouTube
   setup above). Never share your `client_secret.json` or `token.json`: anyone with them can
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

**Development copy.** Run from source with `.\scripts\dev.ps1 window` (or
`.\scripts\dev.ps1 <command>`), using a Python 3.12 venv beside the project folder
(`py -V:3.12 -m venv ..\shortlark-dev-py312`). The script sets `STREAMCLIPPER_HOME` to
`%LOCALAPPDATA%\ShortlarkDev` and `STREAMCLIPPER_DEV=1`. A development copy then:
- never uses `%APPDATA%\StreamClipper` (development mode refuses to start without its own
  `STREAMCLIPPER_HOME`),
- never creates, removes or repoints the "Shortlark Shorts" Windows task (it may read it), and
  a copy run from source never takes over a task that runs the installed `Shortlark.exe`,
- needs `paths.replay_dir` set to a test folder that is not OBS's Recording Path, so it never
  makes Shorts from the replays your installed app is watching,
- uploads nothing and changes nothing on YouTube (`youtube.dry_run = "auto"`).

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

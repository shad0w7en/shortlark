# Changelog

All notable changes to this project are documented here. Format: Keep a Changelog,
versions follow SemVer.

## [Unreleased]

## [1.8.2] - 2026-12-13

### Added
- **Write AI titles for all** on the Review page: asks for an AI title and description for
  every Short in Review that has none yet (or whose last try failed), one at a time, with no
  pop-up for each. When the day's AI titles run out it stops and marks the rest, so you can
  press it again tomorrow. Approved Shorts and Shorts that already have an AI title are left
  alone.

## [1.8.1] - 2026-12-13

### Changed
- **New window look**, the same as Shortlark AI: a dark sidebar, a pipeline strip on the
  Dashboard, and a step tracker on each Short (made, review, approved, uploading, on YouTube).

### Added
- **Delete** on every Short: removes the clip file and its entry. A Short already on
  YouTube stays there.
- A discarded Short can go **Back to Review**, and a failed upload has
  **Retry upload**.

## [1.8.0] - 2026-12-13

### Added
- The Dashboard shows a **notice from Shortlark** when there is one, for example when AI
  titles are paused for maintenance. The app reads it from shortlark.in every 10 minutes,
  without sending anything about you or your channel.
- Before each upload the app asks shortlark.in whether your channel has uploads left today,
  in case Shortlark set a daily upload limit. If not, uploads pause until midnight UTC and
  start again by themselves. If shortlark.in can't be reached, the upload goes ahead.

### Changed
- When your facecam fills the screen, the Short keeps the whole frame in the middle with a
  blurred copy above and below, instead of cutting a tall strip out of it.

## [1.7.0] - 2026-12-11

### Added
- **Status and controls** on the Dashboard: what the clipper and uploads are doing right
  now, the upload progress bar, and how many Shorts are in review, waiting, uploading,
  uploaded or failed. **Pause uploads** stops new uploads until you press **Resume uploads**
  (an upload already running finishes).
- A **Shorts** page: every clip Shortlark made, with filters (in review, waiting to upload,
  uploading, uploaded, failed, discarded) and search. From each clip you can watch it,
  upload it now or try a failed one again, send an approved or failed clip back to Review,
  remove a failed clip from the list (the file is kept), or open an uploaded one in Studio.

### Changed
- Upload now while you paused uploads says so, instead of looking like it started.
## [1.6.3] - 2026-12-11

### Fixed
- A Short can no longer upload twice when Shortlark can't save "uploaded" right away (the
  database busy for a moment): it tries again before giving up, and clearing the progress
  bar can no longer lose a finished upload.
- Upload retries after a temporary YouTube error are spread out a little and wait as long
  as YouTube asks (Retry-After).
- Moving the app folder (1.6.2) while an older Shortlark still had it open: the copy is now
  made beside the new folder and renamed into place in one step, so a second Shortlark
  starting at the same moment never opens a half-copied folder.

## [1.6.2] - 2026-12-10

### Changed
- Shortlark's folder is now `%APPDATA%\Shortlark` (was `%APPDATA%\StreamClipper`). The first
  time 1.6.2 starts, the old folder is moved there with your settings, sign-in, upload list
  and logs, so there's nothing to set up again. If an older Shortlark still has the folder
  open, it is copied instead and the old copy of your sign-in is deleted, so your sign-in is
  only ever kept in one place.

## [1.6.1] - 2026-12-10

### Fixed
- The **Review** page showed rows of "[object HTMLElement]" instead of your Shorts.
  It now shows each Short with its title, description and Approve & upload button.

## [1.6.0] - 2026-12-10

### Changed
- **You approve every Short before it goes to YouTube.** A new Short now waits on the
  **Review** page. Watch it, check or edit the title, description and tags, and choose who
  can see it: scheduled to go public at a time (a time is suggested), unlisted, private or
  public. Nothing is uploaded until you press **Approve & upload**, and the upload uses
  exactly what you approved. Clips that an earlier version had queued also wait for review.
- **AI titles are written from the clip's sound**, while the Short waits for review. The
  sound goes to shortlark.in, which uses Google's Gemini and keeps neither the sound nor
  the text. Turn it off in Settings. Free, up to 10 Shorts per channel a day.
- **Less access to your channel.** Shortlark now asks Google only to upload videos and to
  see your channel's name. It never edits or deletes videos you already have. Sign in once
  more after updating; the old, wider sign-in is withdrawn when you do.
- A scheduled Short is uploaded as private with its publish time in one step, so it goes
  public at that time by itself.

### Added
- **Disconnect and delete my data** (Settings > YouTube, or `shortlark delete-my-data`):
  signs out, asks Google to withdraw Shortlark's access, deletes the sign-in from this PC,
  removes uploaded Shorts and their YouTube IDs from Shortlark's list, and asks shortlark.in
  to delete your channel's name and usage counts. Nothing on YouTube is changed.
- `shortlark queue review`, `queue approve ID` and `queue discard ID` for the command line.
- Uploaded, failed and discarded Shorts are forgotten 30 days after they finish (the clip
  files stay). The channel name saved with the sign-in is checked again, or forgotten,
  after 30 days.

### Removed
- The scheduler for Shorts already on YouTube (it changed their titles, descriptions and
  visibility), the daily automatic run and its Windows task, the **Needs review** page for
  it, and `schedule-shorts` / `shorts` commands. Updating removes the old daily task and the
  scheduler's saved data.
- Caption downloads and yt-dlp. Shortlark no longer reads anything from YouTube pages.
- The line about Shortlark that was added to the end of scheduled Shorts' descriptions.
- Settings for the old scheduler and own AI keys (`shorts_cutoff_date`, `shorts_max_videos`,
  `shorts_transcript_sources`, `shorts_max_attempts`, `shorts_caption_wait_hours`,
  `ai_provider`, `ai_model`, `ai_api_key`, `ai_min_interval_seconds`). Old config files
  still load; these are ignored.

## [1.5.1] - 2026-12-07

### Added
- **Upload now** in **Your Shorts** for a clip that is waiting or whose upload failed. It
  works while the Clipper is stopped too, and never gets around a YouTube pause. When clips
  are waiting but nothing is uploading them, Your Shorts says so, with **Upload now** for
  all of them.

### Fixed
- Clips sat at "Waiting to upload" with nothing to press when the Clipper was stopped or
  waiting for OBS.
- The tray app and the window could upload the same clip twice: starting one reset a clip
  the other was uploading, and both could pick the same clip at once. Now one app uploads
  at a time and the other takes over when it closes.
- `queue retry <id>` no longer resets a clip that is uploading right now.

## [1.5.0] - 2026-12-07

### Changed
- **No Google project or AI key to set up.** Shortlark now signs in to YouTube through its
  own Google app, and writes AI titles and descriptions through shortlark.in, free, up to 10
  Shorts per channel a day. Past that, the next Shorts wait until the next day.
- The setup wizard has four steps: welcome, OBS, YouTube and when Shorts go public.
- **Settings** no longer has AI provider, model and key fields, or the Google client file
  button. Old AI settings are kept on your PC but not used.
- If you signed in with an earlier version, Shortlark asks you to sign in once more.

### Privacy
- To write an AI title, the app sends the Short's captions and caption language to
  shortlark.in, which passes them to Google's Gemini and doesn't keep them.
- After each upload the app tells shortlark.in, so the daily counts per channel can be
  shown. It doesn't send the video, its title or its ID. Every request carries your
  short-lived YouTube access token, which shortlark.in checks with Google and never stores.
  See https://shortlark.in/legal/privacy.

## [1.4.0] - 2026-12-06

### Added
- **Today** card on the Dashboard: uploads left today (Shortlark's own count, as YouTube
  doesn't tell apps), clips waiting to upload, unlisted Shorts not scheduled yet (and any
  needing review) and how many are scheduled.
- **Your Shorts** also says which Short a scheduling run is working on and its step
  (getting captions, writing the title, setting the time), for runs from the window or
  the daily task.
- **Try uploads now** when uploads are paused, for example after phone-verifying the
  channel. Signing in again does the same. If YouTube still says no, they pause again.

### Changed
- One Google sign-in for uploads and scheduling. The separate scheduling client and its
  **Sign in for scheduling** button are gone; an old setting for it is ignored (its files
  are left alone). YouTube's developer policies allow one Google project per app.
- **Most Shorts per run** now defaults to all of them (0). A number you set is kept.
- Each waiting Short says that uploads are paused, until when and why.

### Fixed
- When a Google project's 100 uploads for the day were used up, YouTube's reply looked like
  a short-lived error, so Shortlark kept retrying and used up each clip's 10 attempts. Now
  uploads pause until midnight Pacific Time without using attempts.

## [1.3.1] - 2026-12-06

### Fixed
- When YouTube's quota runs out while scheduling Shorts, the run now ends straight away
  instead of fetching captions and titles for every other Short first. **Run now** used to
  say "already running" for many minutes, even after switching to another Google client;
  now it can start again within about a minute. The "already running" message also says
  what to do.

## [1.3.0] - 2026-12-06

### Added
- Scheduled Shorts get a short note at the end of the description: they were scheduled
  with Shortlark, a free tool for streamers, and viewers can reach Shadow7en on Insta or YT
  if they want to use it or need help. It is added once, and never pushes a description
  past YouTube's limit.
- **Your Shorts** on the Dashboard: what is happening right now (making a Short from a
  replay, uploading with a percentage, uploads paused and why) and where each recent Short
  has got to, from uploading to scheduled, with a Studio link. It also shows what the tray
  app is doing, and refreshes every 2 seconds while something is happening.
- **Browse…** and **Use OBS's folder** buttons for the replay folder in Settings.

### Fixed
- The Clipper tile no longer spills a long replay folder path out of its box; it shows
  the folder's name, with the full path on hover.

### Changed
- The GitHub repository is now `shad0w7en/shortlark`. Old `stream-clipper` links
  redirect; the app's Help link and the docs point to the new address.

## [1.2.0] - 2026-12-06

### Added
- **A new Shortlark window** with a Dashboard, Upcoming schedule, Needs review (Retry, Retry
  all, Skip, with plain-English reasons and advice), Logs (friendly view, problem filter,
  Copy for help) and Settings, in light, dark or matching Windows. A setup wizard opens on
  first use for OBS, your Google project, YouTube sign-in, your AI key and the schedule. It
  uses Microsoft Edge WebView2; without it, the classic window opens (`--classic` forces it).
- Turn daily automatic scheduling on or off, and pick its time, from the window.
- **Update yt-dlp without a new Shortlark**: Settings > Caption downloader > Check for update
  downloads the newest yt-dlp from PyPI, checks its hash and uses it from the next run.
  **Use built-in version** undoes it, and a download that will not load is dropped by itself.
- The installer offers Microsoft's WebView2 download page when WebView2 is missing.
- Settings shows separate **Sign in for uploads** and **Sign in for scheduling** buttons when
  scheduling uses its own Google project.
- The getting-started guide has screenshots of every screen and each setup step.
- Credits for the maker in the app, README and guide: Insta Shadow7en, YT Shadow7en.
- `shortlark shorts list | retry | skip | remove` to see and manage every Short in the
  scheduler queue. Manual retry (one, several or `--all`) skips the backoff wait and attempt
  limit, runs after new Shorts and explains any wait.
- `shortlark schedule-shorts --video VIDEO_ID` handles only the Shorts you name, using the
  title and description saved by the preview.
- `shortlark shorts automation on | off | status`: a daily Windows task that catches up
  after a missed run and never runs twice at once.
- Notifications for scheduler failures, expired YouTube sign-in and Shorts that need review.
- `logs\failures.log` with the title, link and full error history of each Short in review.
- Settings `shorts_transcript_sources`, `shorts_max_attempts` and `shorts_caption_wait_hours`.

### Changed
- The daily task runs without opening a console window. Opening Shortlark updates a task made
  by an earlier version, keeping its time.
- The release smoke test now really waits for `Shortlark.exe` and checks its window files.
- Releases: the tag must match the app version, the release notes are this changelog's
  section, and a push of packaging changes to a branch makes a test build without
  publishing. GitHub Actions updated to their current versions.
- **The app is now called Shortlark** (formerly Stream Clipper). The programs are
  `Shortlark.exe` (dashboard), `ShortlarkTray.exe` (tray) and `ShortlarkCLI.exe` (command
  line); the command is `shortlark`, and `stream-clipper` still works. The installer upgrades
  the old app in place and removes the old program files and shortcuts. Your settings,
  sign-in, keys, queue and logs stay in `%APPDATA%\StreamClipper` and keep working. If you
  made your own Startup-folder shortcut to `StreamClipperTray.exe`, point it to
  `ShortlarkTray.exe`.
- Retries: at most 3 counted attempts, backoff from 60 seconds doubling with jitter up to 6
  hours (honouring Retry-After), then manual review. Rate limits, quota and captions not ready
  do not count. Captions missing 48 hours after upload, permanent errors and unconfirmed
  updates go straight to review. Existing retry counts are reset once on upgrade.
- yt-dlp cools down for at least 1 hour after HTTP 429 or a bot check, longer if repeated.
- New Shorts always go first; uploads are re-checked before each retry.
- Transcripts are saved and not fetched again; YouTube API caption lookups stop before using
  the quota needed for scheduling.
- The AI model is checked before use. A bad key, unknown model or empty account stops the run
  without touching any Short. Devanagari titles are rejected (Hinglish uses Roman letters).
- Each Short is scheduled as soon as its text is ready; only one scheduler run at a time.
- Keys, tokens, passwords and authorization headers are removed from all logs.

### Fixed
- YouTube API captions were never used: the `ASR` track kind is now matched in any case.
- yt-dlp could fetch a machine translation instead of the original speech (and hit YouTube's
  stricter limit for translations); only the original-language caption is requested now.
- A video that kept failing could be retried forever.
- Quota errors in the scheduler said "Uploads will resume"; they now say when scheduling
  can continue.

## [1.1.5] - 2026-12-06

### Added
- Persistent Shorts scheduler queue and per-video event history, with new jobs prioritized
  ahead of retries and captionless videos moved to manual review after bounded retries.
- Optional separate Google OAuth project for scheduler API calls, with its own token and
  quota tracking; the upload credentials remain unchanged and are used as fallback.
- Dashboard controls for scheduler OAuth setup and sign-in.

### Changed
- Pace yt-dlp transcript requests and persist exponential backoff after transient failures;
  fall back to YouTube API captions when yt-dlp has no usable transcript.
- Limit scheduler runs to 10 queued videos by default; `0` remains unlimited.

## [1.1.4] - 2026-12-05

### Fixed
- Direct yt-dlp's default and subtitle output templates to the temporary transcript directory
  so downloaded captions can be recovered after a later request is rate-limited.

## [1.1.3] - 2026-12-05

### Fixed
- Preserve a transcript yt-dlp already downloaded if a subsequent subtitle request is
  rate-limited, while deferring further yt-dlp requests for that run.

## [1.1.2] - 2026-12-05

### Fixed
- Resolve Windows installer inputs relative to the repository root and place its output where
  the release workflow can upload it.

## [1.1.1] - 2026-12-05

### Fixed
- Clear the build-only FFmpeg path before validating the frozen CLI configuration during
  the Windows release smoke test.

## [1.1.0] - 2026-12-05

### Added
- Preview-first Shorts retitling and scheduling in the CLI and desktop dashboard, with
  transcript retrieval, configurable AI metadata, publishing windows, spacing, and run limits.
- YouTube API quota diagnostics and tests for scheduler planning and metadata updates.
- Windows portable ZIP and installer release builds with bundled FFmpeg and its notices.

### Changed
- New clips upload as unlisted by default.

## [1.0.1] - 2026-12-01

### Changed
- Display creator credit in the dashboard header and tray menu.

## [1.0.0] - 2026-12-01

### Added
- **Replay watcher:** polls OBS's recording folder, ignores files that existed at startup,
  waits for a stable file size, skips double-presses (within 5 s), tiny or corrupt files
  and files that never finish.
- **OBS snapshot at detection time** over WebSocket v5 (obsws-python): canvas and output
  size, live scene, facecam position. Handles alignment bits, mirrored (negative-scale)
  items, crop, rotation, bounding boxes, groups, nested scenes, and items partly off the
  canvas.
- **Layouts:** stacked (gameplay 1080x1152 over cam 1080x768 by default), single 9:16 when
  the cam covers 50% or more, a configurable fallback crop when the cam is hidden or OBS
  is unreachable, and an optional blurred-background layout.
- **FFmpeg encode:** H.264 (`-preset veryfast`) and AAC, `.part` file then an atomic rename,
  last-N-seconds trimming capped at the 3-minute Shorts limit, audio track choice or mix,
  recordings scaled from the canvas handled.
- **YouTube upload:** OAuth installed-app flow with account/brand-channel chooser, prints the
  chosen channel, token saved with owner-only permissions, plain-language
  `client_secret.json` type checks, a SQLite queue that survives crashes, LIMIT / AUTH /
  TRANSIENT / PERMANENT error handling with automatic pause and resume, warnings when
  YouTube reports a different privacy than requested, Testing-mode (7-day) login detection,
  optional deletion of the clip after a confirmed upload, optional deletion of the source
  replay.
- **CLI:** menu, `setup` wizard (winget FFmpeg install, OBS Recording Path, facecam picker,
  writes `.env`), `doctor`, `run`, `sources`, `youtube-login`, `clip`,
  `queue list/retry/add/clear`, `config`, `tray`.
- **Config:** `config.toml` + `.env` + environment variables (env > .env > toml > defaults),
  with every problem reported at once.
- Windows toast notifications; rotating logs (5 x 1 MB); obsws-python's traceback logging
  silenced (it also printed the WebSocket password).
- **Extras:** tray app (pystray), optional burned-in captions (faster-whisper), smarter
  titles (scene-to-game mapping, rotating hooks, daily counter, YouTube length/character
  limits), blur layout, and a researched plan for Instagram Reels and TikTok
  (`docs/PLATFORMS.md`).
- pytest suite (fake OBS with real scene numbers, real FFmpeg runs, end-to-end pipeline),
  ruff, secret scanner, GitHub Actions CI on Windows and Linux, and a release workflow that
  builds the CLI, desktop dashboard, and tray apps with PyInstaller and attaches a versioned
  ZIP to a GitHub Release. FFmpeg is not bundled.
- Windows desktop dashboard for OBS and YouTube setup, layout selection, replay watching,
  setup checks, and upload queue actions.
- Configurable 9:16 and 1:1 output canvases, with a preview and gameplay/facecam split
  control. Existing 9:16 and 60/40 defaults are unchanged.
- Versioned Windows release ZIP includes the dashboard executable and streamer guide.
  FFmpeg and personal OAuth credentials remain outside the package.

### Notes
- Google reversed the "unverified projects upload as private" rule on 2 Nov 2026. Uploads
  now follow `youtube.privacy` (default `private`), and the app warns if YouTube reports
  something else.

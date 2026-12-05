# Shortlark: getting started for streamers

Shortlark watches for OBS replay saves, makes a clip, and adds it to the YouTube
upload queue. New clips are **unlisted by default**. (Shortlark used to be called Stream
Clipper; if you used it before, your settings carry over.)

You need OBS Studio, an internet connection, and your own Google Desktop OAuth client.
FFmpeg and the Python dependencies are included in the Windows release. You do not need
Python, pip, Git, or a separate FFmpeg install.

## 1. Download and open the Windows app

1. Open the [Shortlark Releases page](https://github.com/shad0w7en/stream-clipper/releases).
   If neither Windows download is listed yet, an official release has not been published; the
   source download requires Python and is not the no-install option.
2. Download the Windows portable ZIP and extract it to a permanent folder such as
   `Documents\StreamClipper`, or download and run the Windows installer.
3. If you chose the ZIP, open the extracted folder. Double-click **Shortlark.exe**.
   If Windows shows a SmartScreen warning, check that you downloaded the ZIP or installer
   from the project Releases page before choosing **More info > Run anyway**.

No Python or FFmpeg installation is needed. Keep the extracted folder in place if you chose
the portable ZIP; you can make a desktop shortcut to `Shortlark.exe`. The app targets
Windows 10/11 x64. OBS Studio remains a separate required application.

## 2. Prepare OBS

1. Open **Tools > WebSocket Server Settings**, enable the WebSocket server, and note its
   password. The usual port is `4455`.
2. Open **Settings > Output > Replay Buffer**, enable it, and choose the replay length.
3. Start the replay buffer, or enable **Automatically start replay buffer when streaming**.
4. In **Settings > Hotkeys**, assign a key to **Save Replay**.
5. Make sure your facecam source appears in the OBS scene you use while streaming.

Leave OBS open while Shortlark is watching. Use **Check setup** in the app to test the
OBS connection, replay buffer, facecam, FFmpeg, Google OAuth file/login, and upload queue.
The report says what needs attention.

## 3. Configure the app

In the Shortlark window:

1. Enter the OBS WebSocket password. It is masked and saved only in your Windows user
   app-data folder. You can leave the field blank later to keep the saved password.
2. Choose the folder where OBS saves replays, or leave it blank to follow OBS's Recording
   Path automatically.
3. Check the facecam source name. It must match the source name in OBS.
4. Select **9:16** (the default) or **1:1**. Square clips may not be recognized as YouTube
   Shorts. The preview shows the selected canvas and split.
5. Adjust **Gameplay on top** if you want. The default is 60% gameplay and 40% facecam. This
   slider only applies when the app detects a stacked gameplay/facecam layout; it does not
   stretch the source. The chosen canvas and panel shapes can crop the source to fill them;
   the preview shows the split and the app never stretches video to fit.
6. Choose **Save settings**.

The settings, OBS password, OAuth client copy, and YouTube login are stored in
`%APPDATA%\StreamClipper`, outside the extracted release folder. Never send these private
files to anyone or put them in the project repository.

## 4. Set up your own YouTube login

You must create and use your own Google OAuth **Desktop app** client. Shortlark does not
ship with anyone else's client secret, token, or Google login.

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project and enable
   **YouTube Data API v3**.
2. In **Google Auth Platform**, complete the app details. If the app is in Testing mode, add
   your Google account as a test user.
3. Add the YouTube upload and read-only scopes:
   - `https://www.googleapis.com/auth/youtube.upload`
   - `https://www.googleapis.com/auth/youtube.readonly`
4. Under **Clients**, create an OAuth client of type **Desktop app**, then download its JSON
   file. A correct file has an `"installed"` section; a `"web"` section is the wrong type.
5. In Shortlark, choose **Choose file…** next to Google Desktop OAuth JSON. The app
   checks it and stores a private copy under your Windows app-data folder.
6. Choose **Log in to YouTube**, select your Google account and the channel to upload to,
   then approve the request. The app confirms the selected channel.

For more detail, see [YouTube setup in the README](../README.md#youtube-setup). In Google's
Testing mode, logins can expire after 7 days; publishing your OAuth app to Production avoids
that for your account.

## 5. Set up Shorts retitling and scheduling (optional)

The **Schedule Shorts** tab finds eligible unlisted Shorts uploaded after the cutoff date,
uses their transcript to propose a title and description, and lets you preview or apply a
publishing schedule. The regular clip-upload flow does not require an AI key.

1. In the **Schedule Shorts** tab, set the cutoff date and choose an AI provider and model.
2. Enter your own AI provider API key. It is saved in your Windows user settings, not in the
   application folder. Gemini has a free tier; check the provider's current terms and limits.
3. Choose **Save scheduler settings**, then **Sign in to YouTube** if you have not already.
   The sign-in asks for upload, read-only, and `youtube.force-ssl` access. Google uses the
   last scope for reading captions and updating existing video details and schedules; review
   the scope warning in [YouTube setup](../README.md#youtube-setup).
4. Choose **Preview** first. Review each proposed title, description, and publish time.
   Preview sends transcript text to the selected AI provider but does not change YouTube.
5. Choose **Apply schedule** only when the preview looks right. Applying updates the metadata
   and schedules the videos to become public at their scheduled times. YouTube's API project
   eligibility can restrict public publishing; see the compliance note in
   [YouTube setup](../README.md#youtube-setup).

The default schedule starts the next day, spaces Shorts two hours apart, and uses a
10:00-22:00 Asia/Kolkata window. The tab lets you change the cutoff, window, gap, and maximum
videos per run (`0` means unlimited).

**Daily automation.** When the preview looks right, open a terminal in the app folder and run
`ShortlarkCLI.exe shorts automation on`. Every day at 09:00 (or as soon as your PC is on, if
it was off then) Shortlark schedules new unlisted Shorts by itself. Turn it off again with
`ShortlarkCLI.exe shorts automation off`. Keep the app folder in the same place.

**If a Short needs review.** Windows shows a notification. Run
`ShortlarkCLI.exe shorts list --status manual_review` to see why (the reason is in plain
English), fix it if needed, then `ShortlarkCLI.exe shorts retry VIDEO_ID` (or `--all`). The
full history of each one is in `%APPDATA%\StreamClipper\logs\failures.log`. Common reasons:

- *No captions 48 hours after upload*: YouTube made no captions, usually because the clip has
  no speech. Set a title yourself in YouTube Studio, then `shorts skip VIDEO_ID`.
- *3 of 3 attempts used*: something kept failing (network, AI reply). Retry it.
- *Shorts scheduler needs attention*: your AI key, model or credits need fixing. No video was
  changed; fix it in the scheduler settings and run again.

## 6. Check and start

1. Choose **Check setup** and resolve any **FAIL** items. OBS must be running for its
   connection and replay buffer checks. FFmpeg is included in the Windows release.
2. Choose **Start watching**. The status shows which replay folder is being watched.
3. During your stream, press the OBS **Save Replay** hotkey.
4. Use **Open clips folder** to view the result, or **View upload queue** to see upload
   progress. Uploads are unlisted by default. **Retry failed uploads** retries failed jobs.
5. Choose **Stop watching** when you are done.

The default video is 1080x1920 (9:16), gameplay on top at 60%, facecam below at 40%. The
square option renders at 1080x1080. Audio is preserved. Clips are placed in a `Shorts` folder
beside the replay folder unless you have an output folder configured.

## Troubleshooting

- **OBS connection failed:** keep OBS open, confirm the WebSocket server is enabled, and
  recheck the host, port, and password.
- **Replay buffer is not running:** start it in OBS or enable automatic start when streaming.
- **Facecam not found:** check the exact OBS source name and make sure it is visible in the
  live scene. The app reports when a scene uses a fallback crop.
- **FFmpeg not found:** reinstall or re-extract the Windows release package. If you use a
  source install, install FFmpeg separately or select `ffmpeg.exe`.
- **YouTube setup failed:** choose a Desktop app OAuth JSON, ensure YouTube Data API v3 is
  enabled, and confirm the Google account has a YouTube channel.
- **Logs:** `%APPDATA%\StreamClipper\logs\stream-clipper.log`.

Advanced users can still use the CLI documented in the project README; all CLI commands and
existing configuration files continue to work.

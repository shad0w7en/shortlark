# Stream Clipper: getting started for streamers

Stream Clipper watches for OBS replay saves, makes a clip, and adds it to the YouTube
upload queue. Uploads are **private by default**.

You need OBS Studio, an internet connection for YouTube uploads, and your own Google
Desktop OAuth client. FFmpeg is a separate install; it is not included in the app or ZIP.
You do not need Python, pip, Git, or project dependencies when using a Windows release ZIP.

## 1. Download and open the Windows app

1. Open the [Stream Clipper Releases page](https://github.com/shad0w7en/stream-clipper/releases).
   If there is no Windows ZIP listed yet, an official ZIP has not been published; the source
   download requires Python and is not the no-install option.
2. Download `StreamClipper-vX.Y.Z-windows.zip`.
3. In File Explorer, right-click the ZIP, choose **Extract All**, and extract it to a
   permanent folder such as `Documents\StreamClipper`.
4. Open that folder and double-click **StreamClipperGUI.exe**. If Windows shows a SmartScreen
   warning, check that you downloaded the ZIP from the project Releases page before choosing
   **More info > Run anyway**.

No installation or administrator access is normally needed. Keep the extracted folder in
place; you can make a desktop shortcut to `StreamClipperGUI.exe`.

## 2. Prepare OBS

1. Open **Tools > WebSocket Server Settings**, enable the WebSocket server, and note its
   password. The usual port is `4455`.
2. Open **Settings > Output > Replay Buffer**, enable it, and choose the replay length.
3. Start the replay buffer, or enable **Automatically start replay buffer when streaming**.
4. In **Settings > Hotkeys**, assign a key to **Save Replay**.
5. Make sure your facecam source appears in the OBS scene you use while streaming.

Leave OBS open while Stream Clipper is watching. Use **Check setup** in the app to test the
OBS connection, replay buffer, facecam, FFmpeg, Google OAuth file/login, and upload queue.
The report says what needs attention.

## 3. Configure the app

In the Stream Clipper window:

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

You must create and use your own Google OAuth **Desktop app** client. Stream Clipper does not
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
5. In Stream Clipper, choose **Choose file…** next to Google Desktop OAuth JSON. The app
   checks it and stores a private copy under your Windows app-data folder.
6. Choose **Log in to YouTube**, select your Google account and the channel to upload to,
   then approve the request. The app confirms the selected channel.

For more detail, see [YouTube setup in the README](../README.md#youtube-setup). In Google's
Testing mode, logins can expire after 7 days; publishing your OAuth app to Production avoids
that for your account.

## 5. Install FFmpeg separately

FFmpeg is a separate program and is not bundled. In Stream Clipper choose **Install FFmpeg
(winget)** and confirm, or install FFmpeg separately and select `ffmpeg.exe` in the settings.
If you install it manually, use a Windows FFmpeg build that includes `ffprobe` and the
`libx264` encoder. Restart Stream Clipper after installing, then choose **Check setup**.

## 6. Check and start

1. Choose **Check setup** and resolve any **FAIL** items. OBS must be running for its
   connection and replay buffer checks.
2. Choose **Start watching**. The status shows which replay folder is being watched.
3. During your stream, press the OBS **Save Replay** hotkey.
4. Use **Open clips folder** to view the result, or **View upload queue** to see upload
   progress. Uploads are private by default. **Retry failed uploads** retries failed jobs.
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
- **FFmpeg not found:** install it separately, restart the app, or select `ffmpeg.exe`.
- **YouTube setup failed:** choose a Desktop app OAuth JSON, ensure YouTube Data API v3 is
  enabled, and confirm the Google account has a YouTube channel.
- **Logs:** `%APPDATA%\StreamClipper\logs\stream-clipper.log`.

Advanced users can still use the CLI documented in the project README; all CLI commands and
existing configuration files continue to work.

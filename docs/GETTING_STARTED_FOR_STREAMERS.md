# Stream Clipper: a beginner's guide for streamers

This guide is for streamers who want to use Stream Clipper without writing code. It turns
an OBS replay-buffer save into a vertical YouTube Short. You press your OBS **Save Replay**
hotkey; Stream Clipper makes the clip and queues it for upload. Uploads are **private by
default**.

You will need a Windows PC with OBS Studio, a YouTube channel, and an internet connection.
YouTube uploads also require a one-time Google OAuth setup.

## 1. Install Stream Clipper

Open the [Releases page](https://github.com/shad0w7en/stream-clipper/releases).

### If you see a Windows ZIP release

Download `StreamClipper-vX.Y.Z-windows.zip` and extract it to a permanent folder, such as
`Documents\StreamClipper`. Double-click `StreamClipper.exe` to open the menu. Choose
**Setup** to start the guided setup.

### If there is no Windows ZIP release yet

Download the source with **Code > Download ZIP** from the
[project page](https://github.com/shad0w7en/stream-clipper), then extract the ZIP. Install
[Python 3.11 or newer](https://www.python.org/downloads/windows/).

Open PowerShell in the extracted project folder (usually named `stream-clipper-main`). Run
each line below separately, waiting for it to finish before entering the next one:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[gui]"
.\.venv\Scripts\stream-clipper.exe setup
```

The last command opens the guided setup. You do not need to activate the virtual environment
or write any code.

## 2. Prepare OBS

Do these steps in OBS before running the wizard:

1. Open **Tools > WebSocket Server Settings** and enable the WebSocket server. Note its
   password. The default port is `4455`.
2. Open **Settings > Output > Replay Buffer**, enable the replay buffer, and choose how many
   seconds of recent gameplay each replay should contain.
3. Start the replay buffer.
4. Open **Settings > Hotkeys** and assign a key to **Save Replay**.
5. Make sure your facecam source is present in the OBS scene you use while streaming.

## 3. Set up YouTube uploads

You need your own Google OAuth **Desktop app** client. This is a one-time setup; each
streamer must use their own Google account and client.

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project and enable
   **YouTube Data API v3**.
2. In **Google Auth Platform**, set up the app details and add your Google account as a test
   user if the app is in Testing mode.
3. Add these YouTube scopes under **Data access**:
   - `https://www.googleapis.com/auth/youtube.upload`
   - `https://www.googleapis.com/auth/youtube.readonly`
4. Under **Clients**, create an OAuth client of type **Desktop app** and download its JSON
   file. A correct file has an `"installed"` section; a `"web"` section means it is the wrong
   client type.

For detailed Google Cloud Console steps, see [YouTube setup in the main README](../README.md#youtube-setup).

## 4. Complete the guided setup

Answer the prompts in the setup wizard:

- **FFmpeg:** allow the wizard to install it with winget if it is missing.
- **OBS host and port:** if OBS is on this PC, accept `localhost` and port `4455`.
- **OBS password:** enter the password from WebSocket Server Settings. It will not be shown
  while you type.
- **Replay folder:** if the wizard finds OBS's Recording Path, accept it to follow OBS
  automatically.
- **Facecam source:** choose the camera source used in your live scene.
- **Google client JSON:** provide the path to the downloaded Desktop app JSON file.
- **YouTube login:** sign in and choose the channel you want clips uploaded to. Confirm the
  channel name printed by the app.

Your OAuth JSON and login token are stored in your Windows user account's
`%APPDATA%\StreamClipper` folder, not in the project folder. Never send these files to
anyone.

## 5. Check setup and make your first clip

Run the doctor check:

Open PowerShell in the folder containing `StreamClipper.exe`, then run:

```powershell
.\StreamClipper.exe doctor
```

With the Python source install, use:

```powershell
.\.venv\Scripts\stream-clipper.exe doctor
```

Fix any **FAIL** items before streaming. Warnings will explain what to check. Then start
watching for saved replays. With the packaged app, use that same PowerShell window:

```powershell
.\StreamClipper.exe run
```

With the Python source install:

```powershell
.\.venv\Scripts\stream-clipper.exe run
```

Leave the window open while you stream. Press your OBS **Save Replay** hotkey. When the
replay file is finished, Stream Clipper creates a vertical 1080x1920 Short and places it by
default in a `Shorts` folder beside your replay recordings. It then uploads the clip
privately and shows a notification. Press **Ctrl+C** in the window to stop after the current
clip.

## Useful things to know

- The replay-buffer duration in OBS determines how much recent footage is saved.
- The default upload privacy is **private**. Review a clip on YouTube before changing this
  setting to public.
- If Google says the login expires in 7 days, the OAuth app is still in Testing mode. Follow
  the main README's YouTube setup instructions to publish your app.
- If something does not work, run the same doctor command again. The log is at
  `%APPDATA%\StreamClipper\logs\stream-clipper.log`.
- Keep `client_secret.json`, `token.json`, and any `.env` file private. Do not include them
  when sharing the project.
- For advanced options such as changing the gameplay/facecam split, see
  [Configuration in the main README](../README.md#configuration).

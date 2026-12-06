# Shortlark: getting started for streamers

![Shortlark logo](images/logo.png)

Made by Shadow7en: [Insta: Shadow7en](https://www.instagram.com/shadow7en/) · [YT: Shadow7en](https://www.youtube.com/@Shadow7eN)

Shortlark watches for OBS replay saves, makes a clip, and adds it to the YouTube
upload queue. New clips are **unlisted by default**. (Shortlark used to be called Stream
Clipper; if you used it before, your settings carry over.)

You need OBS Studio, an internet connection, and your own Google Desktop OAuth client.
FFmpeg and the Python dependencies are included in the Windows release. You do not need
Python, pip, Git, or a separate FFmpeg install.

## 1. Download and open the Windows app

1. Open the [Shortlark Releases page](https://github.com/shad0w7en/shortlark/releases).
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

Leave OBS open while Shortlark is watching.

## 3. Run the setup wizard

The first time you open Shortlark, a setup wizard opens by itself. It takes about 10
minutes. You can close it and come back with **Settings > Run setup again**.

![The setup wizard's welcome step](images/wizard-1-welcome.png)

1. **Connect OBS:** type the port and password from OBS's WebSocket settings and the exact
   name of your camera source, then press **Test connection**.

   ![Wizard step: connect OBS](images/wizard-2-obs.png)

2. **Your Google project:** follow the four steps on screen (details in section 4), then
   press **Choose the downloaded file** and pick the JSON file Google gave you.

   ![Wizard step: your Google project](images/wizard-3-google.png)

3. **Sign in to YouTube:** press **Sign in**. Your browser opens; pick your Google account
   and then the channel your Shorts are on. If Google says the app is not verified, press
   **Advanced > Go to (unsafe)**: it is your own project.

   ![Wizard step: sign in to YouTube](images/wizard-4-youtube.png)

4. **Your AI key:** pick a provider (Gemini has a free tier; get a key at
   aistudio.google.com), paste your key and press **Test key**.

   ![Wizard step: your AI key](images/wizard-5-ai.png)

5. **When Shorts go public:** the times of day and hours between Shorts, and whether to
   schedule new Shorts automatically every day.

   ![Wizard step: when Shorts go public](images/wizard-6-schedule.png)

6. Press **Finish**.

Your keys, password and sign-in are saved only in `%APPDATA%\StreamClipper` on this PC,
outside the app folder. They are never shown again in the app (you see "Saved"). Never send
these files to anyone.

## 4. Your own Google project (details)

You must create and use your own Google OAuth **Desktop app** client. Shortlark does not
ship with anyone else's client secret, token, or Google login.

1. In [Google Cloud Console](https://console.cloud.google.com/), create a project and enable
   **YouTube Data API v3**.
2. In **Google Auth Platform**, complete the app details and add your Google account as a
   test user.
3. Under **Clients**, create an OAuth client of type **Desktop app**, then download its JSON
   file. A correct file has an `"installed"` section; a `"web"` section is the wrong type.
4. Choose the file in Shortlark and sign in (wizard steps 2 and 3, or **Settings > YouTube**).
   The sign-in asks for upload, read-only and `youtube.force-ssl` access. Google uses the
   last one for reading captions and changing your Shorts' titles and schedules; see
   [YouTube setup](../README.md#youtube-setup).

**Signing in again every 7 days.** While your Google project is in Testing mode, Google ends
the sign-in after 7 days. Shortlark tells you when this happens; press **Sign in to YouTube**
in Settings. Publishing your project to Production avoids this (see the README).

For more detail, see [YouTube setup in the README](../README.md#youtube-setup).

## 5. Retitle and schedule your Shorts

Shortlark finds your unlisted Shorts, reads their captions, asks your AI for a title and
description, and schedules them to go public at good times.

![The Dashboard: automatic scheduling, sign-in, what is scheduled and recent activity](images/dashboard.png)

- **Dashboard > Preview next run** shows what it would do without changing anything on
  YouTube. The preview sends caption text to your AI provider.
- **Dashboard > Run now** does it for real. It asks you first. If YouTube's daily quota
  runs out, the run stops by itself and the rest wait for the next run (the quota resets
  at midnight Pacific Time, about 1:30 PM in India).
- **Automatic scheduling** (the switch on the Dashboard, or in Settings) does it every day
  at the time you chose, or as soon as your PC is on if it was off then. No window opens.
- **Upcoming schedule** lists when each Short goes public, with a link to it in YouTube
  Studio, where you can still change anything.

![Upcoming schedule: when each Short goes public](images/upcoming-schedule.png)

The default schedule spaces Shorts two hours apart between 10:00 and 22:00 India time,
starting the next day. Change it in **Settings > When Shorts go public**. **Most Shorts per
run** `0` means all of them.

Each description ends with a short note saying the Short was scheduled with Shortlark, a
free tool for streamers, and that viewers can reach Shadow7en on Insta or YT if they want
to use it or need help.

**If a Short needs review**, Windows shows a notification and the **Needs review** page
explains what happened and what to do. Press **Retry**, **Retry all**, or **Skip** (for a
Short you will title yourself). Common reasons:

![Needs review: what happened to each Short and what to do](images/needs-review.png)


- *No captions 48 hours after upload*: YouTube made no captions, usually because the clip has
  no speech. Set a title yourself in YouTube Studio, then press **Skip**.
- *All automatic attempts used*: something kept failing (network, AI reply). Press **Retry**.
- *The AI key, model or credits need fixing*: no video was changed. Fix it in **Settings >
  AI for titles and descriptions**, press **Test key and model**, then **Retry all**.

## 6. Make clips while you stream

1. In **Settings > OBS and clips**, check the replay folder. Press **Browse…** to pick it,
   or **Use OBS's folder** to leave it empty and follow OBS. Then check the shape (**Tall 9:16** or **Square 1:1**) and the gameplay share (60% by default), then
   press **Save**. **Run setup check** tests OBS, FFmpeg, your Google file and sign-in.

   ![Settings](images/settings.png)

2. On the Dashboard, press **Start** on the **Clipper** card. The tray icon
   (`ShortlarkTray.exe`) can also watch OBS while the window is closed.
3. During your stream, press the OBS **Save Replay** hotkey. A notification appears when the
   Short is made, and another when it is uploaded (unlisted by default).
4. The **Today** card on the Dashboard shows how many uploads are left today, clips
   waiting to upload, unlisted Shorts not scheduled yet (and any that need review) and how
   many are scheduled. "Uploads left" is Shortlark's own count on this PC, because YouTube
   doesn't tell apps how much is left.
5. The **Your Shorts** card shows what is happening right now (making a Short, uploading
   with a percentage, which Short scheduling is working on, or uploads paused, until when
   and why) and where each recent Short has got to: uploading, trying again later,
   uploaded, title written, scheduled (with when it goes public) or needs review.
   **Studio** opens a Short in YouTube Studio.

The default video is 1080x1920 (9:16), gameplay on top at 60%, facecam below at 40%. The
square option renders at 1080x1080. Clips are placed in a `Shorts` folder beside the replay
folder unless you set another output folder.

Shortlark follows your Windows light or dark setting; choose one in **Settings > Appearance**.

![The Dashboard in dark mode](images/dashboard-dark.png)

## 7. AI Shorts (preview)

AI Shorts turns each replay into a finished Short: it listens to what you said, lets your
AI pick the best part and write the title, cuts the pauses, adds word-by-word captions and a
hook, uploads it as private and gives it a publish time. It is off until you turn it on.

1. Open **Settings > AI Shorts** and turn on **Make, upload and schedule each replay with
   AI**. Your AI key from section 3 is used.
2. Choose when Shorts may go public (default 10:00 to 22:00, one hour apart).
3. If OBS records your mic and the game on separate tracks, pick them under **Microphone
   track** and **Game audio track**. Then pauses are only cut when the game is quiet too.
   For example, if OBS track 1 is everything mixed, track 2 your mic and track 3 the game,
   pick 2 and 3. The Short itself keeps the same sound as your normal clips (track 1).
   OBS sends every source to every track until you change it: in OBS open **Edit >
   Advanced Audio Properties**, tick only your mic on track 2 and only desktop/game audio
   on track 3 (keep both on track 1). Shortlark tells you if the two tracks still sound
   the same.
   Shortlark listens for Hindi and English and writes captions in Roman letters.
4. Optional: **Let me approve each Short before it is uploaded**. AI Shorts are saved in
   their own folder, **Shortlark AI Shorts** on your Desktop; press **Browse…** under
   **Save AI Shorts in** to pick another folder.
5. Press **Save**, then **Stop** and **Start** on the Dashboard's Clipper card.

The first AI Short takes longer: Shortlark downloads its speech model once (about 1.6 GB)
and, if your PC has an NVIDIA graphics card, NVIDIA's GPU files (about 0.55 GB). After that
each Short takes only seconds to understand.

During the stream just press **Save Replay**. The **AI Shorts** card on the Dashboard shows
each one: saved, being made, waiting for you, or scheduled with its time. Shorts are made
after you stop streaming, unless you turn on **Make Shorts during the stream**.

If a Short says **Needs you**, read the message. **Retry** tries again. **Upload again**
appears only when Shortlark cannot tell whether an upload finished: first look in YouTube
Studio, and press it only if the Short is not there.

Only the words you said, their timings, loudness numbers and the game name are sent to your
AI. Never the video or your keys.

## Troubleshooting

![Logs: plain sentences, a problems filter and Copy for help](images/logs.png)

- **Something went wrong and you need help:** open **Logs**, press **Copy for help** and
  paste it in a message to whoever is helping you. Keys and passwords are never in the logs.
- **OBS connection failed:** keep OBS open, confirm the WebSocket server is enabled, and
  recheck the host, port, and password.
- **Replay buffer is not running:** start it in OBS or enable automatic start when streaming.
- **Facecam not found:** check the exact OBS source name and make sure it is visible in the
  live scene.
- **Captions stopped downloading for every Short:** YouTube may have changed something. Press
  **Settings > Caption downloader > Check for update**. If a new version causes trouble,
  press **Use built-in version**.

  ![Settings: Caption downloader (yt-dlp)](images/settings-caption-downloader.png)

- **YouTube sign-in expired:** press **Sign in to YouTube** in Settings (see section 4).
  One sign-in is used for both uploads and scheduling.
- **Uploads are paused:** YouTube allows each Google project 100 uploads a day, and each
  channel has its own daily upload limit. Uploads start again by themselves. After
  phone-verifying your channel in YouTube Studio (which raises the channel limit), press
  **Try uploads now** on the Dashboard. To upload more than 100 a day, ask Google for more
  quota with its YouTube API quota extension form; don't use extra Google projects, which
  YouTube's rules forbid.
- **The app opens a plain, older-looking window:** Microsoft Edge WebView2 is missing (rare
  on Windows 10, included in Windows 11). Install the free "Evergreen Bootstrapper" from
  Microsoft's [WebView2 page](https://developer.microsoft.com/microsoft-edge/webview2/consumer/),
  then open Shortlark again. Everything still works in the older window meanwhile.
- **Logs folder:** `%APPDATA%\StreamClipper\logs`.

Advanced users can still use the CLI documented in the project README; all CLI commands and
existing configuration files continue to work.

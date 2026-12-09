# Shortlark: getting started for streamers

![Shortlark logo](images/logo.png)

Made by Shadow7en: [Insta: Shadow7en](https://www.instagram.com/shadow7en/) · [YT: Shadow7en](https://www.youtube.com/@Shadow7eN)

Shortlark watches for OBS replay saves and makes a Short. Each Short waits for you on the
**Review** page: nothing goes to YouTube until you approve that Short. (Shortlark used to be called Stream
Clipper; if you used it before, your settings carry over.)

You need OBS Studio, an internet connection and a YouTube channel.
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

The first time you open Shortlark, a setup wizard opens by itself. It takes about 3
minutes. You can close it and come back with **Settings > Run setup again**.

![The setup wizard's welcome step](images/wizard-1-welcome.png)

1. **Connect OBS:** type the port and password from OBS's WebSocket settings and the exact
   name of your camera source, then press **Test connection**.

   ![Wizard step: connect OBS](images/wizard-2-obs.png)

2. **Sign in to YouTube:** press **Sign in**. Your browser opens; pick your Google account
   and then the channel your Shorts are on, and allow Shortlark to upload videos and see
   your channel.

   ![Wizard step: sign in to YouTube](images/wizard-4-youtube.png)

3. **Your Shorts:** turn AI titles on or off, and choose the times of day and hours between
   Shorts that Review suggests when you schedule one.

4. Press **Finish**.

Your OBS password and sign-in are saved only in `%APPDATA%\StreamClipper` on this PC,
outside the app folder. They are never shown again in the app (you see "Saved"). Never send
these files to anyone.

## 4. Signing in and AI titles

From version 1.5 you don't need a Google Cloud project or an AI key.

- **Sign-in.** Shortlark signs in to YouTube through its own Google app. It asks only to
  upload videos and to see your channel; it cannot edit or delete videos already on YouTube.
  Your sign-in stays on this PC. If you signed in with version 1.5 or earlier, sign in once
  more: the older sign-in had wider access, and Shortlark asks Google to withdraw it.
- **AI titles.** Shortlark can suggest a title and description for each Short, free, up to
  10 Shorts per channel a day. To write them, it sends the Short's sound (no video) to
  shortlark.in, which uses Google's Gemini and doesn't keep the sound or the text. Turn this
  off in **Settings** if you'd rather write every title yourself. See the
  [privacy policy](https://shortlark.in/legal/privacy).
- **What shortlark.in keeps.** Your channel's ID and name and how many AI titles it had each
  day, for at most 30 days. Never your videos, sound or sign-in.
- **Delete my data.** **Settings > Disconnect and delete my data** asks shortlark.in to delete your
  channel's data, withdraws Shortlark's access to your channel, deletes the sign-in from this
  PC and clears the uploaded Shorts from Shortlark's list. Your videos on YouTube are not
  touched. You can also remove access at
  [Google's permissions page](https://myaccount.google.com/permissions).

For more detail, see [YouTube setup in the README](../README.md#youtube-setup).

## 5. Review and approve your Shorts

![The Dashboard: what to review, what is scheduled and recent activity](images/dashboard.png)

When a Short is made, Windows shows "Short ready — review it in Shortlark" and the **Review**
badge counts it. On the **Review** page, for each Short:

1. Press **Watch clip** to check it.
2. Check the **title**, **description** and **tags**. With AI titles on, a suggestion
   appears after a moment; **Write with AI again** asks for another one. You can change any
   of it.
3. Choose when it goes public:
   - **Schedule** (a suggested time is filled in, at least 15 minutes ahead): it is
     uploaded now as private and YouTube makes it public at that time.
   - **Unlisted**, **Private** or **Public**: uploaded straight away like that.
4. Press **Approve & upload**. Or press **Discard** to never upload it (the file is kept).

Every Short is marked *Not made for kids* in the *Gaming* category; Review shows this.
Suggested times are two hours apart between 10:00 and 22:00 India time by default; change
them in **Settings**. **Upcoming** lists Shorts you scheduled and when each goes public.

If you used Shortlark 1.5 or earlier: the old automatic scheduler and its daily task are
removed, clips that were waiting to upload now wait in Review, and Shorts it already
scheduled on YouTube stay as they are.

## 6. Make clips while you stream

1. In **Settings > OBS and clips**, check the replay folder. Press **Browse…** to pick it,
   or **Use OBS's folder** to leave it empty and follow OBS. Then check the shape (**Tall 9:16** or **Square 1:1**) and the gameplay share (60% by default), then
   press **Save**. **Run setup check** tests OBS, FFmpeg, your Google file and sign-in.

   ![Settings](images/settings.png)

2. On the Dashboard, press **Start** on the **Clipper** card. The tray icon
   (`ShortlarkTray.exe`) can also watch OBS while the window is closed.
3. During your stream, press the OBS **Save Replay** hotkey. A notification appears when the
   Short is ready for review, and another when it is uploaded after you approve it.
4. The **Today** card on the Dashboard shows how many uploads are left today, Shorts waiting
   for your review and how many are scheduled. "Uploads left" is Shortlark's own count on this PC, because YouTube
   doesn't tell apps how much is left.
5. The **Your Shorts** card shows what is happening right now (making a Short, uploading
   with a percentage, writing an AI title, or uploads paused, until when and why) and where
   each recent Short has got to: waiting for review, approved, uploading, trying again
   later, uploaded or scheduled (with when it goes public).
   **Studio** opens a Short in YouTube Studio. A clip that is waiting or whose upload failed
   has **Upload now**, which sends it to YouTube straight away.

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
- **YouTube sign-in expired, or "Sign in to YouTube once more":** press **Sign in to
  YouTube** in Settings (see section 4).
- **A Short isn't uploading:** it is waiting on the **Review** page until you approve it.
- **"AI titles for today are used":** the channel's 10 free AI titles for the day are
  used. Write the title yourself, or try **Write with AI again** tomorrow.
- **Uploads are paused:** YouTube allows each Google project 100 uploads a day, and each
  channel has its own daily upload limit. Uploads start again by themselves. After
  phone-verifying your channel in YouTube Studio (which raises the channel limit), press
  **Try uploads now** on the Dashboard. To upload more than 100 a day, ask Google for more
  quota with its YouTube API quota extension form; don't use extra Google projects, which
  YouTube's rules forbid.
- **Approved clips sit at "Waiting to upload":** Shortlark uploads only while the **Clipper** is on
  (in the window or the tray app). Press **Start**, or press **Upload now** in **Your
  Shorts** to upload them without watching OBS.
- **An upload failed:** **Your Shorts** says why in red. Fix the cause if it names one (for
  example a deleted clip file), then press **Upload now** on that clip.
- **The app opens a plain, older-looking window:** Microsoft Edge WebView2 is missing (rare
  on Windows 10, included in Windows 11). Install the free "Evergreen Bootstrapper" from
  Microsoft's [WebView2 page](https://developer.microsoft.com/microsoft-edge/webview2/consumer/),
  then open Shortlark again. Everything still works in the older window meanwhile.
- **Logs folder:** `%APPDATA%\StreamClipper\logs`.

Advanced users can still use the CLI documented in the project README; all CLI commands and
existing configuration files continue to work.

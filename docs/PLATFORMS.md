# Instagram Reels and TikTok: a realistic plan

**Status: planned, not built.** You asked for the API limits to be explained before
building, so here they are. Stream Clipper is already structured for more platforms: the
upload queue has a `platform` column, and `UploadWorker` only needs an object with an
`upload()` method.

The 1080x1920 H.264/AAC MP4 that Stream Clipper makes already suits both platforms.

## Instagram Reels (Meta Graph API)

What Meta's Content Publishing docs say (checked Nov 2026):

| Topic | What it means for you |
|---|---|
| Account type | Must be an Instagram **professional** account (Business or Creator). Personal accounts can't publish through the API. |
| Developer setup | You need a Meta developer app with `instagram_business_basic` + `instagram_business_content_publish` (Instagram Login) or `instagram_basic` + `instagram_content_publish` + `pages_read_engagement` (Facebook Login). Other people using your app need **Advanced Access**, which goes through Meta App Review. Testing on your own account works with Standard Access. |
| Getting the video to Meta | Either the file sits at a **public URL** that Meta downloads, or you use the resumable upload to `rupload.facebook.com`. The docs say resumable upload sessions are only for apps using **Facebook Login for Business**. |
| Rate limit | The page contradicts itself: one section says 100 API-published posts per rolling 24 h, another says 50. Ask `GET /<IG_ID>/content_publishing_limit` before each post and trust what it returns. |
| Tokens | Long-lived user tokens last about 60 days and must be refreshed, otherwise uploads stop. |
| Flow | Create a media container (`media_type=REELS`), upload, poll `status_code` until `FINISHED`, then call `media_publish`. Containers expire after 24 h. |

**Plan (about 1 to 2 days of work):**
1. Add `stream_clipper/instagram.py` with `upload()` (Facebook Login for Business, then
   container, then rupload, then poll, then publish), plus a small local OAuth helper like
   the YouTube one.
2. Add `[instagram] enabled, caption_template` to the config, and enqueue a second job
   (`platform='instagram'`) per clip.
3. Map errors to the same LIMIT/AUTH/TRANSIENT/PERMANENT classes. Rate-limit subcode
   2207042 becomes LIMIT, and an expired token becomes AUTH.
4. Doctor checks for the token's age and `content_publishing_limit`.

The main hurdle is Meta's app setup and review, not the code.

## TikTok (Content Posting API)

What TikTok's developer docs say (checked Nov 2026):

| Topic | What it means for you |
|---|---|
| Direct Post, unaudited app | Every post is **private (SELF_ONLY)**. At most **5 users** can post in 24 h, and their **accounts must be set to private** when posting. A public account gets `unaudited_client_can_only_post_to_private_accounts`. |
| Audit | Lifts those limits, but TikTok checks for a required posting UX: query `creator_info` first, a privacy dropdown **with no default**, explicit consent before upload, and so on. A command-line tool that posts with no one watching does not fit that UX. |
| Per-creator cap | About 15 posts per day per creator account, shared across all apps. |
| Upload mode (inbox) | Needs the `video.upload` scope. The video lands in your TikTok **inbox** and you finish posting in the TikTok app. The docs list no private-only restriction for this mode. |

**Recommended plan:** use **Upload (inbox) mode**. After each clip, Stream Clipper sends it
to your TikTok inbox, and you tap the notification on your phone to add a caption and post.
That avoids the audit and the private-only rule, and keeps you in control of what goes
public. About 1 day of work: OAuth (Login Kit, `video.upload`), init, chunked PUT of the
file, then status polling. Direct Post can come later if you pass TikTok's audit, and it
would need the tray GUI to show the required confirmation screen.

## What I'd build first

1. TikTok inbox upload (the cheapest win, with no audit).
2. Instagram Reels on your own professional account (Standard Access is enough for one
   account you manage).

Sources: Meta Instagram Platform "Content Publishing" and "IG User Content Publishing
Limit" docs, TikTok "Content Sharing Guidelines", "Direct Post" reference and "Upload
Content" guide.

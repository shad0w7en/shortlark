# AI Shorts worklog

Branch `dev/ai-shorts`. Newest first.

## 2026-12-10: merge 1.6.1, hand AI Shorts to Review, zooms, caption styles, face-following crop

### Merge of `free` (1.6.1)
- `free` is the base for everything YouTube-facing. Its versions were taken for the
  uploader, YouTube client, Review, desktop API, window UI, CLI, automation, docs and
  config examples, then AI Shorts was added back on top.
- Kept from 1.6: scopes `youtube.upload` + `youtube.readonly` only; no `videos.update`,
  `set_publish_time` or `upload_status`; a scheduled Short is `videos.insert` as private
  with `publishAt`; no yt-dlp, no old scheduler, no daily task, no help line; per-item
  **Approve & upload**; delete-my-data; 30-day retention; legacy clean-up.
- Removed from this branch: `shorts_metadata.py`, `shorts_runner.py`,
  `shorts_scheduler.py`, `publish_slots.py` and their tests; AI Shorts' own approve,
  upload, upload-again, resume-on-sign-in, publish window and scheduling.
- Kept from this branch: dev mode (`STREAMCLIPPER_DEV`, own home, own replay folder
  check), `youtube.dry_run` (auto in dev: the uploader marks approved items done without
  contacting YouTube), and the AI modules.

### Decisions
- **One Review list.** `ai_jobs` steps are now saved -> transcribed -> planned -> rendered,
  then a handoff adds ONE `uploads` row in REVIEW with `ai_job_id` and the job becomes
  `done`. The handoff checks `review_for_ai_job` first, so a crash between "added" and
  "done" never adds a second item.
- **queue.sqlite3 schema 2** adds `uploads.ai_job_id`. The migration is stepwise:
  moving pending/uploading rows to Review happens only when coming from version 0, so
  Shorts the user already approved under 1.6 are not sent back to Review.
- **Old test-build jobs** (status `review`, or waiting to upload at step `rendered`) go
  back to waiting for the handoff. Jobs with an upload session in flight stay held for
  the user; jobs already uploaded or scheduled become `done` and are never uploaded again.
- **Retired settings** `ai_shorts.review_before_upload`, `gap_hours`, `window_start`,
  `window_end`, `min_lead_minutes` are read and ignored (Review suggests times from the
  `youtube.shorts_*` window).
- **The edit plan comes from shortlark.in**, `POST /api/v1/ai/edit-plan`, through the same
  `ask_shortlark` helper as AI titles (Bearer YouTube access token, retries with
  Retry-After, 401/403 -> AIConfigError, 400 -> AIError, quota/long Retry-After ->
  LimitedError). The prompt lives on the server; the app sends only the contract body
  and clamps it to the documented limits (400 phrases, 300 chars each, 12,000 chars,
  600 loudness rows in -120..0, 200 quiet stretches, game <= 100 chars).
- **Errors in the worker:** not signed in yet -> wait 15 min without counting an attempt;
  sign-in refused or speech engine missing -> held with the reason and Retry; daily
  AI limit -> wait for Retry-After; network / bad replies -> backoff 60 s doubling to 6 h
  with jitter, then held after `max_attempts`.
- **Replays are kept while the Short is in Review**, so **Make the edit again** can
  re-plan and re-render. With `clip.delete_source_after_clip`, the worker deletes the
  replay once its Short leaves Review (approved or discarded).
- **Make the edit again** = discard the Review item, reset the job to `transcribed`
  (transcript kept, plan cleared). The new Short is a new Review item.
- **Retention:** finished AI jobs (and their events) are purged after 30 days at engine
  start; delete-my-data forgets every finished job and clears any video ID / publish time
  an old test build stored.
- **"Waiting for the stream to end"** is shown only when the worker actually found OBS
  busy (`ai.gated` state), not guessed from the setting.

### Zoom punch-ins
- Spans come from the AI (`zooms`, 0-3, 0.5-3 s, inside a kept part) or, if none are
  usable, from up to 2 loudest game peaks (>= -20 dBFS, at least 1.5 s apart).
  `[ai_shorts] zooms = false` turns them off.
- Rendered with `zoompan` driven by input time: `z = 1 + 0.15 * smoothstep(ramp)` with
  0.25 s eased ramps in and out, centred. An `fps` filter before `zoompan` keeps one
  frame out per frame in (otherwise a 60 fps replay doubled in length).
- In a stacked layout only the gameplay panel zooms; the cam panel is untouched. In a
  single crop (including the face-following crop) the zoom is applied after the crop, so
  it sits on top of the reframing.
- Zoom times are moved from replay time to Short time (`output_zooms`), cut at part
  boundaries, then split per piece (`piece_zooms`) when the layout changes mid-Short.

### Caption styles
- `caption_style` = `bold` (as before: Arial bold, outline 6, yellow word), `clean`
  (regular weight, outline 3, soft shadow, warm highlight, 92% size) or `boxed` (ASS
  BorderStyle 3: words on a translucent dark box). Validated in config; selectable in
  Settings. An unknown name in old data renders as bold.

### Full-screen cam reframing (camera operator)
- When the cam covers the screen (a "Talking" scene) the layout is `single`: the whole
  cam, cropped to 9:16, never the stacked split.
- `cam_track.camera_path` now produces **hold points and eased glides** instead of a
  per-sample linear chase:
  - face x is clamped so a crop `crop_share` wide stays inside the picture, then
    median-smoothed over 5 samples (one bad detection never moves the camera);
  - the camera holds while the face stays within the 4% dead zone;
  - when it leaves, the camera glides to recentre on the face; the glide lasts at least
    0.6 s and long enough that its peak speed (1.5x the average for smoothstep) stays
    under 25% of the width per second; no new glide starts until the last one ends;
  - between points `ffmpeg.pan_expression` uses smoothstep, so every glide starts and
    stops at zero speed and never overshoots; equal neighbouring points are a hold.
- Scene changes are hard cuts: `cam_runs` splits runs at scene changes, each run gets
  its own path, and the render lays out each piece separately and joins them at the
  switch. Corner-cam parts stay stacked.
- Tests: one bad detection, dead zone, eased start/stop and the speed limit sampled at
  30 fps from the real expression, clamping at both edges (and a face moving along the
  edge not moving the crop), crop width passed through `cam_runs`, scene switch =
  corner -> full -> corner with cuts at the run boundaries and a path of its own.

### Checked
- Real renders (FFmpeg) of a 60 fps replay with a stacked->single layout change, eased
  pan, two zooms and each caption style: correct length (6.0 s from 6 s kept) and size
  (1080x1920); frames inspected by eye.
- Window pages rendered with Playwright on a copy of the real data, plus AI Shorts in
  every state added to the copy: no JS errors, no "undefined"/"[object ...]" text.

### Not verified
- A real shortlark.in `/api/v1/ai/edit-plan` endpoint (owned by the website repo); tests
  use fakes that follow the contract.
- A real OBS stream end-to-end with faster-whisper on this PC.
- The classic (Tk) window shows AI items as ordinary Review items, without the AI label
  or "Make the edit again".

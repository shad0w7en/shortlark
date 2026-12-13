"use strict";
// Shortlark window. Talks to Python through window.pywebview.api (desktop_api.DesktopApi).
// All text from YouTube, the AI or logs is inserted as text, never as HTML.

const page = document.getElementById("page");
let api = null;
let current = "";
let param = "";          // e.g. the Short in #review/12 or the list in #shorts/failed
let refreshTimer = null;
let logFilter = "everything";
let showTechnical = false;

// ---------------------------------------------------------------- tiny DOM helper
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === false || value == null) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "class") el.className = value;
    else if (key === "style") el.style.cssText = value;   // CSSOM: allowed by the page's CSP
    else el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function toast(text) {
  const el = h("div", { class: "toast", role: "status" }, text);
  document.body.append(el);
  setTimeout(() => el.remove(), 4500);
}

function confirmDialog(title, text, okLabel) {
  return new Promise((resolve) => {
    const close = (answer) => { overlay.remove(); resolve(answer); };
    const overlay = h("div", { class: "overlay" },
      h("div", { class: "dialog", role: "dialog", "aria-modal": "true", "aria-label": title },
        h("h2", {}, title), h("p", { class: "muted" }, text),
        h("div", { class: "row" },
          h("button", { onclick: () => close(false) }, "Cancel"),
          h("button", { class: "primary", onclick: () => close(true) }, okLabel))));
    document.body.append(overlay);
    overlay.querySelector("button.primary").focus();
  });
}

// Delete one Short from the list; resolves to null (cancelled) or { deleteFile }.
function deleteDialog(item) {
  return new Promise((resolve) => {
    const close = (answer) => { overlay.remove(); resolve(answer); };
    const alsoFile = h("input", { type: "checkbox", id: "delete-file" });
    const overlay = h("div", { class: "overlay" },
      h("div", { class: "dialog", role: "dialog", "aria-modal": "true", "aria-label": "Delete this Short?" },
        h("h2", {}, "Delete this Short?"),
        h("p", { class: "muted" }, item.video_id
          ? "It leaves Shortlark's list. The video already on YouTube is not touched."
          : "It leaves Shortlark's list and won't be uploaded."),
        item.file_exists === false ? null
          : h("label", { class: "check", for: "delete-file" }, alsoFile, "Also delete the video file from this PC"),
        h("div", { class: "row" },
          h("button", { onclick: () => close(null) }, "Cancel"),
          h("button", { class: "danger solid", onclick: () => close({ deleteFile: alsoFile.checked }) }, "Delete"))));
    document.body.append(overlay);
    overlay.querySelector("button.danger").focus();
  });
}

async function deleteShort(item) {
  const answer = await deleteDialog(item);
  if (answer) return act(api.clip_action(item.job_id, "delete", answer.deleteFile));
  return null;
}

// Where something has got to: names of the stages, the stage it is at (names.length when
// all are done) and how that stage looks (now, need, stop).
function tracker(names, at, mark = "now", off = false) {
  const parts = [];
  names.forEach((name, k) => {
    if (k) parts.push(h("span", { class: `bar ${k <= at ? "done" : ""}` }));
    const cls = k < at ? "done" : k === at ? mark : "";
    parts.push(h("span", { class: `st ${cls}` }, h("i", {}), h("span", {}, name)));
  });
  return h("div", { class: `tracker ${off ? "off" : ""}`, role: "img",
    "aria-label": at >= names.length ? `${names[names.length - 1]}: done` : `Now: ${names[at] || ""}` }, parts);
}

function uploadTracker(i) {
  const names = ["Made", "Review", "Approved", "Uploading", i.publish_at ? "Scheduled" : "On YouTube"];
  const at = { review: 1, pending: 2, uploading: 3, done: 5, failed: 3, discarded: 1 }[i.status] ?? 0;
  if (i.status === "failed") names[3] = "Upload failed";
  if (i.status === "discarded") names[1] = "Discarded";
  const mark = i.status === "failed" ? "stop" : i.status === "review" ? "need" : "now";
  return tracker(names, at, mark, i.status === "discarded");
}

function textDialog(title, text) {
  const overlay = h("div", { class: "overlay", onclick: (e) => { if (e.target === overlay) overlay.remove(); } },
    h("div", { class: "dialog", role: "dialog", "aria-modal": "true", "aria-label": title },
      h("h2", {}, title), h("pre", { class: "output" }, text),
      h("div", { class: "row" }, h("button", { onclick: () => overlay.remove() }, "Close"))));
  document.body.append(overlay);
}

// Poll a background task until it finishes; `onUpdate(state)` gets each state.
async function follow(name, onUpdate) {
  for (;;) {
    const state = await api.task(name);
    onUpdate(state);
    if (!state.running) return state;
    await new Promise((r) => setTimeout(r, 1500));
  }
}

// ---------------------------------------------------------------------- theme
function applyTheme(theme) {
  const dark = theme === "dark" ||
    (theme === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  document.documentElement.dataset.choice = theme;
}
window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () =>
  applyTheme(document.documentElement.dataset.choice || "system"));

// --------------------------------------------------------------------- router
const pages = { dashboard, upcoming, review, shorts, logs, settings };

async function show(hash) {
  let [name, arg = ""] = String(hash || "").split("/");
  if (!pages[name]) name = "dashboard";
  current = name; param = arg;
  for (const link of document.querySelectorAll("nav.side a")) {
    link.classList.toggle("active", link.dataset.page === name);
    if (link.dataset.page === name) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  clearInterval(refreshTimer);
  await render();
  if (name === "dashboard" || name === "logs") refreshTimer = setInterval(render, 15000);
  if (name === "shorts") refreshTimer = setInterval(() => {
    const typing = /INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName || "");
    if (!typing && !document.querySelector(".overlay")) render();
  }, 5000);
}

async function render() {
  const name = current;
  try {
    const content = await pages[name]();
    if (name !== current) return;           // user moved on while this loaded
    // Pages may return nested lists (e.g. one element per Short); draw every element.
    page.replaceChildren(...[].concat(content).flat(Infinity).filter((part) => part != null && part !== false));
  } catch (err) {
    page.replaceChildren(h("div", { class: "card" }, h("h2", {}, "Something went wrong"),
      h("p", { class: "muted" }, String(err && err.message || err)),
      h("div", {}, h("button", { onclick: render }, "Try again"))));
  }
  updateBadge();
}

async function updateBadge() {
  const d = await api.dashboard();
  const badge = document.getElementById("review-badge");
  badge.hidden = d.review === 0;
  badge.textContent = d.review;
}

// Run an action, show its message, then draw the page again.
async function act(promise) {
  const r = await promise;
  if (r && r.message) toast(r.message);
  render();
  return r;
}

function pageHeader(title, subtitle, ...actions) {
  return h("header", { class: "page" },
    h("div", {}, h("h1", {}, title), subtitle ? h("p", {}, subtitle) : null),
    h("div", { class: "row" }, actions));
}

// ------------------------------------------------------------------ dashboard
// What the clipper is doing now and where each recent Short has got to. Refreshes itself:
// every 2 seconds while something is happening, every 10 seconds otherwise.
function clipsCard(c) {
  const card = h("section", { class: "card", "aria-label": "Your Shorts" });
  const uploadNow = async (jobId) => {      // one approved clip, or every waiting one (null)
    const r = await api.upload_now(jobId); toast(r.message); fill(await api.clips()); };
  const fill = (c) => card.replaceChildren(
    h("div", { class: "row between" }, h("h2", {}, "Your Shorts"),
      h("div", { class: "row" }, h("a", { href: "#shorts" }, "See all"),
        h("a", { onclick: () => api.open("clips") }, "Open clips folder"))),
    h("div", { class: "now" }, c.now.length
      ? c.now.map((n) => h("div", { class: `now-line ${n.level}` },
          n.level === "busy" ? h("span", { class: "spinner" }) : null, h("span", { class: "grow" }, n.text),
          n.action === "resume_uploads" ? h("button", { onclick: async () => {
            const r = await api.resume_uploads(); toast(r.message); fill(await api.clips()); } }, "Try uploads now")
          : n.action === "upload_now" ? h("button", { onclick: () => uploadNow(null) }, "Upload now")
          : n.action === "unpause_uploads" ? h("button", { onclick: async () => {
            const r = await api.pause_uploads(false); toast(r.message); fill(await api.clips()); } }, "Resume uploads") : null))
      : h("p", { class: "muted" }, "Nothing happening right now. Press your OBS Save Replay hotkey to make a Short.")),
    c.items.length ? h("div", { class: "list" }, c.items.map((i) =>
      h("div", {}, h("span", { class: "when" }, i.when),
        h("span", { class: "grow" }, h("div", { class: "strong" }, i.title),
          h("div", { class: `small step ${i.level}` }, i.step)),
        i.can_review ? h("a", { href: `#review/${i.job_id}` }, "Review") : null,
        i.can_upload ? h("button", { onclick: () => uploadNow(i.job_id) }, "Upload now") : null,
        i.video_id ? h("a", { onclick: () => api.open("studio", i.video_id) }, "Studio") : null)))
      : h("p", { class: "empty" }, "No Shorts made yet."));
  fill(c);
  const poll = async (wait) => {
    await new Promise((done) => setTimeout(done, wait));
    if (!card.isConnected) return;               // the page moved on
    let next;
    try { next = await api.clips(); } catch { poll(10000); return; }
    if (!card.isConnected) return;
    fill(next);
    poll(next.busy ? 2000 : 10000);
  };
  poll(c.busy ? 2000 : 10000);
  return card;
}

// Today's numbers. "Uploads left" is Shortlark's own count: YouTube doesn't tell apps.
function todayCard(t) {
  const stat = (label, value, note, href) => h(href ? "a" : "div", href ? { class: "tile", href } : { class: "tile" },
    h("div", { class: "label" }, label), h("div", { class: "value" }, value),
    note ? h("div", { class: "muted small" }, note) : null);
  return h("section", { class: "card", "aria-label": "Today" }, h("h2", {}, "Today"),
    h("div", { class: "grid" },
      stat("Waiting for your review", plural(t.review, "Short"), "Nothing uploads until you approve it.", "#review"),
      stat("Approved, waiting to upload", plural(t.waiting_upload, "Short")),
      stat("Scheduled to go public", plural(t.scheduled, "Short"), "", "#upcoming"),
      stat("Uploads left today", t.uploads_left === null ? "Sign in to see" : `${t.uploads_left} of ${t.uploads_limit}`,
        `Counted by Shortlark on this PC. Resets ${t.resets}.`)));
}

// Every Short by where it is, left to right; anything that needs you is marked. Each
// stage opens the list of those Shorts.
function pipelineStrip(s) {
  const u = s.uploads.counts;
  const stage = (n, label, href, attn, onclick) => h("a", { href, onclick,
    class: `${n ? "" : "zero"} ${n && attn ? "attn" : ""}` }, h("span", { class: "n" }, String(n || 0)),
    h("span", { class: "l" }, label));
  return h("nav", { class: "pipeline", "aria-label": "Where your Shorts are" },
    stage(u.review, "To review", "#review", true),
    stage(u.pending, "Waiting to upload", "#shorts/pending"),
    stage(u.uploading, "Uploading", "#shorts/uploading"),
    stage(u.done, "Uploaded", "#shorts/done"),
    stage(u.failed, "Upload failed", "#shorts/failed", true));
}

// Status of every moving part, with the hand switches.
function statusCard(s) {
  const line = (label, text, level, button) => h("div", { class: "status-line" },
    h("span", { class: "label" }, label), h("span", { class: `pill ${level}` }, text), h("span", { class: "grow" }), button);
  return h("section", { class: "card", "aria-label": "Status and controls" },
    h("div", { class: "row between" }, h("h2", {}, "Status and controls"), h("a", { href: "#logs" }, "Logs")),
    line("Clipper", s.clipper.text, s.clipper.on ? "good" : "idle"),
    line("Uploads", s.uploads.text, s.uploads.level,
      h("button", { onclick: () => act(api.pause_uploads(!s.uploads.paused_by_you)) },
        s.uploads.paused_by_you ? "Resume uploads" : "Pause uploads")),
    s.uploads.progress ? h("div", { class: "progress", role: "progressbar", "aria-valuenow": s.uploads.progress.percent,
      "aria-valuemin": "0", "aria-valuemax": "100" }, h("span", { style: `width:${s.uploads.progress.percent}%` })) : null,
    null);
}

async function dashboard() {
  const [d, c, s] = await Promise.all([api.dashboard(), api.clips(), api.status()]);
  const watchButton = h("button", { onclick: async () => { await api.toggle_watching(); setTimeout(render, 600); } },
    d.watching.active || /Starting|Waiting/.test(d.watching.status) ? "Stop" : "Start");
  return [
    pageHeader("Dashboard", d.headline,
      d.review ? h("a", { class: "button primary", href: "#review" }, `Review ${plural(d.review, "Short")}`) : null),
    // The owner's notice from shortlark.in (text only, never HTML).
    d.notice ? h("div", { class: "note", role: "status" },
      h("span", {}, h("strong", {}, "Notice from Shortlark: "), d.notice.text)) : null,
    h("div", { class: "grid" },
      h("div", { class: "tile" }, h("div", { class: "label" }, "Clipper"),
        h("div", { class: "value" }, h("span", { class: `dot ${d.watching.active ? "on" : ""}` }),
          h("span", { class: "grow" }, d.watching.status), watchButton),
        d.watching.folder ? h("div", { class: "muted small clip-text", title: d.watching.folder },
          `in ${d.watching.folder_short}`) : null),
      h("a", { class: "tile", href: "#settings" }, h("div", { class: "label" }, "YouTube"),
        h("div", { class: "value" }, h("span", { class: `dot ${d.youtube.ok ? "on" : "off"}` }), d.youtube.text)),
      h("a", { class: "tile", href: "#review" }, h("div", { class: "label" }, "Review"),
        h("div", { class: `value ${d.review ? "warn" : ""}` }, d.review ? `${plural(d.review, "Short")} to check` : "Nothing waiting"))),
    pipelineStrip(s),
    statusCard(s),
    todayCard(d.today),
    clipsCard(c),
    h("section", { class: "card" },
      h("div", { class: "row between" }, h("h2", {}, "Coming up"), h("a", { href: "#upcoming" }, "See all")),
      d.upcoming.length ? h("div", { class: "list" }, d.upcoming.map((u) =>
        h("div", {}, h("span", { class: "when" }, u.when), h("span", { class: "grow" }, u.title))))
        : h("p", { class: "empty" }, "Nothing scheduled yet.")),
  ];
}

// ------------------------------------------------------------------- upcoming
async function upcoming() {
  const d = await api.upcoming();
  return [
    pageHeader("Upcoming", "Shorts you approved with a publish time. To change one after it uploads, use YouTube Studio."),
    h("section", { class: "card" }, h("h2", {}, `Scheduled (${d.scheduled.length})`),
      d.scheduled.length ? h("div", { class: "list" }, d.scheduled.map((u) => h("div", {},
        h("span", { class: "when" }, u.when),
        h("span", { class: "grow" }, h("div", { class: "strong" }, u.title), h("div", { class: "muted small" }, u.status)),
        u.video_id ? h("a", { onclick: () => api.open("studio", u.video_id) }, "Studio") : null)))
        : h("p", { class: "empty" }, "Nothing scheduled yet.")),
  ];
}

// --------------------------------------------------------------------- review
// Nothing goes to YouTube until the user approves that one Short, with exactly what is
// shown here. The upload adds nothing to the title or description.
function isoToLocalInput(iso) {
  const d = new Date(iso);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function reviewItem(item, signedIn, aiTitles, focused) {
  const title = h("input", { type: "text", value: item.title, maxlength: "100", "aria-label": "Title" });
  const description = h("textarea", { rows: "6", "aria-label": "Description" }, item.description);
  const tags = h("input", { type: "text", value: item.tags, "aria-label": "Tags" });
  const when = h("input", { type: "datetime-local", value: isoToLocalInput(item.suggested_publish_at), "aria-label": "Publish time" });
  const visibility = h("select", { "aria-label": "Who can see it",
    onchange: () => { whenField.hidden = visibility.value !== "schedule"; } },
    [["schedule", "Schedule: private, then public at this time"], ["unlisted", "Unlisted"],
     ["private", "Private"], ["public", "Public now"]].map(([value, label]) => h("option", { value }, label)));
  const whenField = field("Goes public at (your PC's time)", when, `Suggested: ${item.suggested_text}.`);
  const counter = h("span", { class: "muted small" });
  const count = () => { counter.textContent = `${title.value.length}/100`; };
  title.addEventListener("input", count); count();
  const message = h("p", { class: "message", role: "status" });
  const draftLine = item.draft === "writing" || item.draft === "waiting"
    ? h("p", { class: "muted" }, h("span", { class: "spinner" }), " The AI is writing a title from the clip's sound…")
    : item.draft === "ready" ? h("p", { class: "muted small" }, "Written by AI from the clip's sound. Check it before approving.")
    : item.draft === "failed" ? h("p", { class: "warn small" }, `No AI title this time: ${item.draft_error} The template title is used; edit it as you like.`)
    : null;

  async function approve() {
    const values = { title: title.value, description: description.value, tags: tags.value,
      visibility: visibility.value, publish_at: when.value ? new Date(when.value).toISOString() : "" };
    const r = await api.approve(item.job_id, values);
    message.className = `message ${r.ok ? "good" : "bad"}`; message.textContent = r.message;
    if (r.ok) { toast(r.message); render(); }
  }
  return h("article", { class: `card review-item ${focused ? "focus" : ""}`, "aria-label": item.file_name,
    id: `review-${item.job_id}` },
    h("div", { class: "row between" },
      h("div", { class: "grow" }, h("div", { class: "strong" }, item.file_name), h("div", { class: "muted small" }, `Made ${item.made}`),
        uploadTracker({ status: "review" })),
      h("button", { onclick: async () => { const r = await api.open_clip(item.job_id); if (!r.ok) toast(r.message); } }, "▶ Watch clip")),
    draftLine,
    h("label", { class: "field" }, h("span", {}, "Title ", counter), title),
    field("Description", description),
    field("Tags (comma separated)", tags),
    field("Who can see it", visibility),
    whenField,
    h("p", { class: "muted small" }, item.settings_line, ". Change these in config.toml if they are wrong for your channel."),
    message,
    h("div", { class: "row between" },
      h("div", { class: "row" },
        h("button", { onclick: async () => {
          if (!await confirmDialog("Discard this Short?", "It won't be uploaded. The clip file stays in your clips folder.", "Discard")) return;
          const r = await api.discard(item.job_id); toast(r.message); render(); } }, "Discard"),
        h("button", { class: "danger", onclick: () => deleteShort({ job_id: item.job_id }) }, "Delete"),
        aiTitles ? h("button", { disabled: !signedIn || item.draft === "writing", onclick: async () => {
          const r = await api.redraft(item.job_id); toast(r.message);
          if (r.started) { await follow("draft", () => {}); }
          render(); } }, "Write with AI again") : null),
      h("button", { class: "primary", disabled: !signedIn, onclick: approve }, "Approve & upload")));
}

// #review shows every Short waiting; #review/12 shows just that one, with a way back.
async function review() {
  const d = await api.review();
  const one = param ? d.items.filter((i) => String(i.job_id) === param) : [];
  const items = one.length ? one : d.items;
  const noAiTitle = d.items.filter((i) => i.draft === "none" || i.draft === "failed").length;
  const writeAll = d.ai_titles && !one.length && noAiTitle > 0
    ? h("button", { disabled: !d.signed_in, onclick: async () => {
        const r = await api.redraft_all(); toast(r.message);
        render();
        if (r.started) {
          const done = await follow("draft", () => {});
          toast(done.output || done.error || "Finished writing AI titles.");
          if (location.hash.startsWith("#review")) render();
        } } }, `Write AI titles for all (${noAiTitle})`)
    : null;
  return [
    pageHeader(one.length ? "Review this Short" : "Review",
      one.length ? `${plural(d.items.length, "Short")} waiting in all.` : "Check each Short before it goes to YouTube. Nothing is uploaded until you approve it.",
      one.length && d.items.length > 1 ? h("a", { class: "button", href: "#review" }, `See all ${d.items.length}`) : writeAll),
    param && !one.length ? h("div", { class: "note calm", role: "note" }, "That Short isn't waiting for review any more. Here is everything that is.") : null,
    d.signed_in ? null : h("div", { class: "note", role: "note" }, "Sign in to YouTube in Settings to approve and upload Shorts."),
    items.length ? items.map((item) => reviewItem(item, d.signed_in, d.ai_titles, one.length > 0))
      : h("section", { class: "card" }, h("p", { class: "empty" }, "Nothing to review. New Shorts appear here after you press your OBS Save Replay hotkey.")),
  ];
}

// --------------------------------------------------------------------- shorts
// Every clip and where it is, with the hand controls each one allows. #shorts/failed etc.
// opens the list filtered to that status.
let shortsQuery = "";
const STATUS_WORDS = { review: "In review", pending: "Waiting to upload", uploading: "Uploading",
  done: "Uploaded", failed: "Failed", discarded: "Discarded" };

async function shorts() {
  const filter = STATUS_WORDS[param] ? param : "";
  const d = await api.history(filter, shortsQuery, 300);
  const total = Object.values(d.counts).reduce((a, b) => a + b, 0);
  const chip = (value, label, n) => h("button", { class: "chip", "aria-pressed": String(filter === value),
    onclick: () => { location.hash = value ? `#shorts/${value}` : "#shorts"; } }, `${label} `, h("span", { class: "n" }, String(n)));
  const search = h("input", { type: "search", value: shortsQuery, placeholder: "Search titles and files",
    "aria-label": "Search", oninput: (e) => { shortsQuery = e.target.value; clearTimeout(search.t);
      search.t = setTimeout(async () => { await render(); const box = page.querySelector("input[type=search]");
        if (box) { box.focus(); box.setSelectionRange(box.value.length, box.value.length); } }, 300); } });
  const confirmAct = async (title, text, ok, promise) => { if (await confirmDialog(title, text, ok)) act(promise()); };
  const row = (i) => h("div", { class: "short-row" },
    h("div", { class: "grow" },
      h("div", { class: "row" }, h("span", { class: `pill ${i.status}` }, STATUS_WORDS[i.status] || i.status),
        h("span", { class: "strong" }, i.title)),
      h("div", { class: `small step ${i.level}` }, i.step),
      uploadTracker(i),
      h("div", { class: "muted small" }, `${i.file_name}${i.file_exists ? "" : " (file gone)"} · made ${i.made}` +
        (i.publish_at ? ` · goes public ${i.publish_at}` : "") + (i.attempts ? ` · ${i.attempts} ${i.attempts === 1 ? "try" : "tries"}` : ""))),
    h("div", { class: "row actions" },
      i.can.review ? h("a", { class: "button hot", href: `#review/${i.job_id}` }, "Review") : null,
      i.status === "failed" ? h("button", { class: "hot", onclick: () => act(api.clip_action(i.job_id, "upload_now")) }, "Retry upload")
        : i.can.upload_now ? h("button", { onclick: () => act(api.clip_action(i.job_id, "upload_now")) }, "Upload now") : null,
      i.file_exists ? h("button", { onclick: () => act(api.clip_action(i.job_id, "watch")) }, "▶ Watch") : null,
      i.can.back_to_review ? h("button", { onclick: () => confirmAct(
        i.status === "discarded" ? "Bring it back to Review?" : "Back to Review?",
        "It won't upload until you approve it again. You can change its title and time there.", "Back to Review",
        () => api.clip_action(i.job_id, "back_to_review")) }, i.status === "discarded" ? "Restore" : "Back to Review") : null,
      i.can.studio ? h("a", { class: "button", onclick: () => api.open("studio", i.video_id) }, "Studio") : null,
      i.can.delete ? h("button", { class: "danger", onclick: () => deleteShort(i) }, "Delete") : null));
  return [
    pageHeader("Shorts", "Every clip Shortlark made and where it is. Nothing uploads until you approve it.",
      h("button", { onclick: () => api.open("clips") }, "Open clips folder")),
    h("div", { class: "toolbar" },
      h("div", { class: "row", role: "group", "aria-label": "Show" },
        chip("", "All", total), ...Object.entries(STATUS_WORDS).map(([k, label]) => chip(k, label, d.counts[k] || 0))),
      search),
    h("section", { class: "card list", "aria-label": "Shorts" },
      d.items.length ? d.items.map(row) : h("p", { class: "empty" }, shortsQuery || filter ? "Nothing matches." : "No Shorts made yet.")),
  ];
}

// ----------------------------------------------------------------------- logs
async function logs() {
  const d = await api.logs(logFilter, 200);
  const shown = showTechnical ? d.entries : d.entries.filter((e) => !e.detail);
  const chip = (value, label) => h("button", { class: "chip", "aria-pressed": String(logFilter === value),
    onclick: () => { logFilter = value; render(); } }, label);
  return [
    pageHeader("Logs", "What the app did, newest first. Keys and passwords are never written here.",
      h("button", { onclick: async () => { await navigator.clipboard.writeText(await api.copy_for_help()); toast("Copied. Paste it in a message to whoever is helping you."); } }, "Copy for help"),
      h("button", { onclick: () => api.open("logs") }, "Open log folder")),
    h("div", { class: "row between" },
      h("div", { class: "row", role: "group", "aria-label": "Show" },
        chip("everything", "Everything"), chip("problems", "Problems only"),
        chip("review", "Review and AI titles"), chip("clips", "Clips and uploads")),
      h("label", { class: "row muted" }, h("input", { type: "checkbox", checked: showTechnical,
        onchange: (e) => { showTechnical = e.target.checked; render(); } }), "Show technical details")),
    h("section", { class: "card list", "aria-label": "Log entries" },
      shown.length ? shown.map((e) => h("div", { class: `log-entry ${/WARN|ERR|CRIT/.test(e.level) ? "problem" : ""}` },
        h("span", { class: "when" }, `${e.day.slice(5)} ${e.time}`),
        h("span", { class: "grow" }, showTechnical ? h("pre", { class: "output" }, e.technical) : e.message)))
        : h("p", { class: "empty" }, "Nothing to show.")),
  ];
}

// ------------------------------------------------------------------- settings
function field(label, input, hint) {
  return h("label", { class: "field" }, h("span", {}, label), input, hint ? h("span", { class: "muted small" }, hint) : null);
}

async function settings() {
  const s = await api.settings();
  const f = s.form;
  const message = h("p", { class: "message", role: "status" });
  const inputs = {};
  const text = (name, attrs = {}) => (inputs[name] = h("input", { type: "text", value: f[name] ?? "", ...attrs }));
  const select = (name, options) => (inputs[name] = h("select", {},
    options.map(([value, label]) => h("option", { value, selected: String(f[name]) === value }, label))));

  const windowToggle = h("input", { type: "checkbox", class: "toggle", checked: f.shorts_window_enabled });
  const aiToggle = h("input", { type: "checkbox", class: "toggle", checked: f.ai_titles });
  const obsPassword = h("input", { type: "password", placeholder: s.obs_password_saved ? "Saved (type to replace)" : "OBS WebSocket password", autocomplete: "off" });
  const obsMessage = h("span", { role: "status" });
  const signInMessage = h("span", { role: "status", class: "muted" });
  const deleteMessage = h("p", { role: "status", class: "muted" });
  const signInButton = h("button", { onclick: async () => {
    const r = await api.sign_in(); if (!r.started) { toast(r.message); return; }
    signInMessage.className = "muted"; signInMessage.textContent = "Finish signing in in your browser…";
    const end = await follow("sign_in", () => {});
    signInMessage.className = end.ok ? "good" : "bad"; signInMessage.textContent = end.output; } }, "Sign in to YouTube");
  const deleteButton = h("button", { class: "danger", onclick: async () => {
    if (!await confirmDialog("Disconnect YouTube and delete my data?",
        "Shortlark signs out of your channel, asks Google to withdraw its access, deletes your sign-in from this PC, " +
        "removes uploaded Shorts and their YouTube IDs from its list, and asks shortlark.in to delete your channel's " +
        "name and usage counts. Nothing on YouTube is changed or deleted. Your clip files stay.", "Disconnect and delete")) return;
    const r = await api.delete_my_data(); if (!r.started) { toast(r.message); return; }
    deleteMessage.textContent = "Deleting…";
    const end = await follow("delete_data", () => {});
    deleteMessage.className = end.ok ? "good" : "bad"; deleteMessage.textContent = end.output; } }, "Disconnect and delete my data");

  function values() {
    const v = {};
    for (const [name, el] of Object.entries(inputs)) v[name] = el.value;
    v.shorts_window_enabled = windowToggle.checked;
    v.ai_titles = aiToggle.checked;
    v.split = Number(inputs.split.value);
    if (obsPassword.value) v.password = obsPassword.value;
    return v;
  }

  async function save() {
    const result = await api.save_settings(values());
    if (result.ok) obsPassword.value = "";
    message.className = `message ${result.ok ? "good" : "bad"}`;
    message.textContent = result.message;
  }

  const themeRadios = ["system", "light", "dark"].map((value) => h("label", { class: "row" },
    h("input", { type: "radio", name: "theme", value, checked: s.theme === value,
      onchange: async () => { await api.set_theme(value); applyTheme(value); } }),
    { system: "Match Windows", light: "Light", dark: "Dark" }[value]));

  return [
    pageHeader("Settings", "Changes are saved when you press Save.",
      h("button", { onclick: () => openWizard() }, "Run setup again"),
      h("button", { class: "primary", onclick: save }, "Save")),
    s.problem ? h("div", { class: "note" }, s.problem) : null,
    message,
    h("div", { class: "settings-grid" },
      h("section", { class: "card" }, h("h2", {}, "Suggested publish times"),
        h("p", { class: "muted small" }, "When you review a Short, Shortlark suggests a time for it to go public. You can change it on each Short."),
        h("label", { class: "switch" }, h("span", {}, "Only between these times (India time)"), windowToggle),
        h("div", { class: "row" },
          field("From", text("shorts_window_start", { type: "time" })),
          field("Until", text("shorts_window_end", { type: "time" })),
          field("Hours apart", text("shorts_gap_hours", { type: "number", min: "0.5", step: "0.5" })))),
      h("section", { class: "card" }, h("h2", {}, "AI titles and descriptions"),
        h("label", { class: "switch" }, h("span", {}, "Suggest a title and description for each new Short"), aiToggle),
        h("p", { class: "muted small" }, "Free, up to 10 Shorts per channel a day. To write them, Shortlark sends the clip's sound to shortlark.in, which uses Google's Gemini and doesn't keep it. You always check and edit the text before anything is uploaded. Details: shortlark.in/legal/privacy.")),
      h("section", { class: "card" }, h("h2", {}, "YouTube"),
        h("p", {}, s.signed_in ? "Signed in to YouTube." : "Not signed in. Sign in to upload the Shorts you approve."),
        h("div", { class: "row" }, signInButton),
        h("p", { class: "muted small" }, "Shortlark asks only to upload videos and to see your channel's name. It never edits or deletes your existing videos."),
        signInMessage,
        h("h3", {}, "Your data"),
        h("p", { class: "muted small" }, "Disconnect Shortlark from your channel and delete the data it keeps, on this PC and on shortlark.in. This doesn't change or delete anything on YouTube."),
        h("div", { class: "row" }, deleteButton,
          h("a", { onclick: () => api.open("google_permissions") }, "Google account permissions")),
        deleteMessage),
      h("section", { class: "card" }, h("h2", {}, "OBS and clips"),
        h("div", { class: "row" }, field("OBS host", text("host")), field("Port", text("port", { type: "number" }))),
        field("OBS WebSocket password", obsPassword),
        field("Facecam source name", text("facecam")),
        field("Replay folder", text("replay_dir", { placeholder: "The folder OBS records to" }),
          "Leave empty to use the folder OBS records to. Press Save after changing it."),
        h("div", { class: "row" },
          h("button", { onclick: async () => {
            const r = await api.choose_replay_folder(inputs.replay_dir.value);
            if (r.ok) inputs.replay_dir.value = r.path; else if (r.message) toast(r.message); } }, "Browse…"),
          h("button", { onclick: () => { inputs.replay_dir.value = ""; } }, "Use OBS's folder")),
        h("div", { class: "row" },
          field("Shape", select("aspect", [["9:16", "Tall (9:16)"], ["1:1", "Square (1:1)"]])),
          field("Gameplay share (%)", (inputs.split = h("input", { type: "number", min: "20", max: "90", value: Math.round(f.split) })))),
        h("div", { class: "row" },
          h("button", { onclick: async () => {
            obsMessage.className = ""; obsMessage.textContent = "Connecting…";
            const r = await api.test_obs({ host: inputs.host.value, port: inputs.port.value, password: obsPassword.value });
            obsMessage.className = r.ok ? "good" : "bad"; obsMessage.textContent = r.message; } }, "Test OBS connection"),
          h("button", { onclick: async () => {
            const r = await api.check_setup(); if (!r.started) { toast(r.message); return; }
            const end = await follow("doctor", () => {}); textDialog("Setup check", end.output); } }, "Run setup check")),
        obsMessage),
      h("section", { class: "card" }, h("h2", {}, "Appearance"),
        h("div", { class: "row", role: "radiogroup", "aria-label": "Theme" }, themeRadios),
        h("p", { class: "muted small" }, "The tray icon (ShortlarkTray) keeps watching OBS when this window is closed."))),
  ];
}

// --------------------------------------------------------------------- wizard
async function openWizard() {
  const s = await api.settings();
  const f = s.form;
  const steps = ["Welcome", "OBS", "YouTube", "Your Shorts"];
  let step = 0;
  const state = { host: f.host, port: f.port, facecam: f.facecam, password: "", ai: f.ai_titles,
    start: f.shorts_window_start, end: f.shorts_window_end, gap: f.shorts_gap_hours };
  const overlay = h("div", { class: "overlay" });
  const box = h("div", { class: "dialog wizard", role: "dialog", "aria-modal": "true", "aria-label": "Setup" });
  overlay.append(box);
  document.body.append(overlay);

  const bind = (key, attrs = {}) => h("input", { type: "text", value: state[key] ?? "", ...attrs,
    oninput: (e) => { state[key] = e.target.type === "checkbox" ? e.target.checked : e.target.value; } });
  const status = () => h("p", { class: "message", role: "status" });

  function body() {
    const msg = status();
    const say = (r) => { msg.className = `message ${r.ok ? "good" : "bad"}`; msg.textContent = r.message || r.output || ""; };
    switch (steps[step]) {
      case "Welcome": return [h("h1", {}, "Welcome to Shortlark"),
        h("p", {}, "This takes about 3 minutes. You will connect OBS, sign in to YouTube and choose how your Shorts are prepared."),
        h("p", { class: "muted" }, "Your clips and your sign-in stay on this PC. Nothing goes to YouTube until you approve it.")];
      case "OBS": return [h("h1", {}, "Connect OBS"),
        h("p", { class: "muted" }, "In OBS: Tools → WebSocket Server Settings → Enable. Copy the port and password here."),
        h("div", { class: "row" }, field("Host", bind("host")), field("Port", bind("port", { type: "number" }))),
        field("Password", bind("password", { type: "password", placeholder: s.obs_password_saved ? "Saved" : "" })),
        field("Facecam source name", bind("facecam"), "The exact name of your camera source in OBS."),
        h("div", { class: "row" }, h("button", { onclick: async () => { msg.textContent = "Connecting…";
          say(await api.test_obs({ host: state.host, port: state.port, password: state.password })); } }, "Test connection")), msg];
      case "YouTube": return [h("h1", {}, "Sign in to YouTube"),
        h("p", {}, "Your browser opens. Pick your Google account, then the channel your Shorts are on."),
        h("p", { class: "muted" }, "Google asks you to allow Shortlark to upload videos and see your channel. It never edits or deletes your existing videos. If you signed in with an earlier version, sign in once more."),
        h("div", { class: "row" }, h("button", { class: "primary", onclick: async () => {
          const r = await api.sign_in(); if (!r.started) { say({ ok: false, message: r.message }); return; }
          msg.textContent = "Waiting for you to finish in the browser…";
          say(await follow("sign_in", () => {})); } }, "Sign in")), msg];
      case "Your Shorts": return [h("h1", {}, "You approve every Short"),
        h("p", {}, "Each new Short waits on the Review page. You check the title, description and when it goes public, then press Approve & upload. Nothing goes to YouTube until you do."),
        h("label", { class: "switch" }, h("span", {}, "Suggest AI titles and descriptions"),
          h("input", { type: "checkbox", class: "toggle", checked: state.ai, onchange: (e) => { state.ai = e.target.checked; } })),
        h("p", { class: "muted small" }, "To write them, Shortlark sends the clip's sound to shortlark.in, which uses Google's Gemini and doesn't keep it. Free, up to 10 Shorts per channel a day."),
        h("p", {}, "Suggested publish times (India time):"),
        h("div", { class: "row" }, field("From", bind("start", { type: "time" })), field("Until", bind("end", { type: "time" })),
          field("Hours apart", bind("gap", { type: "number", min: "0.5", step: "0.5" }))),
        msg];
    }
    return [];
  }

  async function finish() {
    const values = { host: state.host, port: state.port, facecam: state.facecam, shorts_window_start: state.start,
      shorts_window_end: state.end, shorts_gap_hours: state.gap, ai_titles: state.ai };
    if (state.password) values.password = state.password;
    const r = await api.save_settings(values);
    if (!r.ok) { toast(r.message); return; }
    overlay.remove();
    toast("Setup finished.");
    render();
  }

  function draw() {
    box.replaceChildren(
      h("div", { class: "steps", "aria-hidden": "true" }, steps.map((_, i) => h("span", { class: i <= step ? "done" : "" }))),
      h("p", { class: "muted small" }, `Step ${step + 1} of ${steps.length}`),
      ...body(),
      h("div", { class: "row between" },
        h("button", { onclick: () => overlay.remove() }, "Close"),
        h("div", { class: "row" },
          step > 0 ? h("button", { onclick: () => { step--; draw(); } }, "Back") : null,
          step < steps.length - 1
            ? h("button", { class: "primary", onclick: () => { step++; draw(); } }, step === 0 ? "Start" : "Next")
            : h("button", { class: "primary", onclick: finish }, "Finish"))));
  }
  draw();
}

// ----------------------------------------------------------------------- boot
async function boot() {
  api = window.pywebview.api;
  const info = await api.app_info();
  applyTheme(info.theme);
  document.getElementById("side-foot").textContent = `Version ${info.version}`;
  document.querySelectorAll("[data-open]").forEach((el) => el.addEventListener("click", () => api.open(el.dataset.open)));
  window.addEventListener("hashchange", () => show(location.hash.slice(1)));
  await show(location.hash.slice(1) || "dashboard");
  if (info.needs_setup) openWizard();
}
if (window.pywebview && window.pywebview.api) boot();
else window.addEventListener("pywebviewready", boot);

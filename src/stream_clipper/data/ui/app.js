"use strict";
// Shortlark window. Talks to Python through window.pywebview.api (desktop_api.DesktopApi).
// All text from YouTube, the AI or logs is inserted as text, never as HTML.

const page = document.getElementById("page");
let api = null;
let current = "";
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
const pages = { dashboard, upcoming, review, logs, settings };

async function show(name) {
  if (!pages[name]) name = "dashboard";
  current = name;
  for (const link of document.querySelectorAll("nav.side a")) {
    link.classList.toggle("active", link.dataset.page === name);
    if (link.dataset.page === name) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  clearInterval(refreshTimer);
  await render();
  if (name === "dashboard" || name === "logs") refreshTimer = setInterval(render, 15000);
}

async function render() {
  const name = current;
  try {
    const content = await pages[name]();
    if (name !== current) return;           // user moved on while this loaded
    page.replaceChildren(...[].concat(content).filter((part) => part != null && part !== false));
  } catch (err) {
    page.replaceChildren(h("div", { class: "card" }, h("h2", {}, "Something went wrong"),
      h("p", { class: "muted" }, String(err && err.message || err)),
      h("div", {}, h("button", { onclick: render }, "Try again"))));
  }
  updateBadge();
}

async function updateBadge() {
  const d = await api.review();
  const badge = document.getElementById("review-badge");
  badge.hidden = d.items.length === 0;
  badge.textContent = d.items.length;
}

function pageHeader(title, subtitle, ...actions) {
  return h("header", { class: "page" },
    h("div", {}, h("h1", {}, title), subtitle ? h("p", {}, subtitle) : null),
    h("div", { class: "row" }, actions));
}

// ------------------------------------------------------------------ dashboard
let schedulerOutput = "";

// What the clipper is doing now and where each recent Short has got to. Refreshes itself:
// every 2 seconds while something is happening, every 10 seconds otherwise.
// One "what is happening now" line: a spinner while busy, and Try uploads now when paused.
// `refresh` redraws the card it is in.
function nowLine(n, refresh) {
  return h("div", { class: `now-line ${n.level}` },
    n.level === "busy" ? h("span", { class: "spinner" }) : null, h("span", { class: "grow" }, n.text),
    n.action === "resume_uploads" ? h("button", { onclick: async () => {
      const r = await api.resume_uploads(); toast(r.message); refresh(); } }, "Try uploads now") : null);
}

function clipsCard(c) {
  const card = h("section", { class: "card", "aria-label": "Your Shorts" });
  const fill = (c) => card.replaceChildren(
    h("div", { class: "row between" }, h("h2", {}, "Your Shorts"),
      h("a", { onclick: () => api.open("clips") }, "Open clips folder")),
    h("div", { class: "now" }, c.now.length
      ? c.now.map((n) => nowLine(n, async () => fill(await api.clips())))
      : h("p", { class: "muted" }, "Nothing happening right now. Press your OBS Save Replay hotkey to make a Short.")),
    c.items.length ? h("div", { class: "list" }, c.items.map((i) =>
      h("div", {}, h("span", { class: "when" }, i.when),
        h("span", { class: "grow" }, h("div", { class: "strong" }, i.title),
          h("div", { class: `small step ${i.level}` }, i.step)),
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

// AI Shorts: what is being made now and where each one has got to, with the user's actions.
// Refreshes itself like the clips card. Hidden until AI Shorts is turned on or used.
function aiCard(a) {
  const card = h("section", { class: "card", "aria-label": "AI Shorts" });
  const act = async (action, id) => {
    if (action === "open") { const r = await api.ai_open(id); if (!r.ok) toast(r.message); return; }
    if (action === "upload_again" && !await confirmDialog("Upload this Short again?",
        "Only do this if you checked YouTube Studio and the Short is not there. Otherwise it is uploaded twice.",
        "Upload again")) return;
    const r = await api.ai_action(action, id);
    toast(r.message);
    fill(await api.ai_shorts());
  };
  const labels = { open: "Watch", approve: "Approve upload", retry: "Retry", upload_again: "Upload again" };
  const fill = (a) => card.replaceChildren(
    h("div", { class: "row between" }, h("h2", {}, "AI Shorts"),
      h("span", { class: "muted small" }, a.enabled ? (a.live ? "Made during the stream" : "Made after the stream ends") : "Turned off in Settings")),
    a.now.length ? h("div", { class: "now" }, a.now.map((n) => nowLine(n, async () => fill(await api.ai_shorts())))) : "",
    a.items.length ? h("div", { class: "list" }, a.items.map((i) =>
      h("div", {}, h("span", { class: "when" }, i.when),
        h("span", { class: "grow" }, h("div", { class: "strong" }, i.title || i.name),
          h("div", { class: `small step ${i.level}` }, i.text)),
        h("span", { class: "row" },
          i.actions.map((x) => h("button", { class: x === "approve" ? "primary" : "", onclick: () => act(x, i.id) }, labels[x])),
          i.video_id ? h("a", { onclick: () => api.open("studio", i.video_id) }, "Studio") : null))))
      : h("p", { class: "empty" }, "No AI Shorts yet. Press your OBS Save Replay hotkey during a stream."));
  fill(a);
  const poll = async (wait) => {
    await new Promise((done) => setTimeout(done, wait));
    if (!card.isConnected) return;
    let next;
    try { next = await api.ai_shorts(); } catch { poll(10000); return; }
    if (!card.isConnected) return;
    fill(next);
    poll(next.busy ? 2000 : 10000);
  };
  poll(a.busy ? 2000 : 10000);
  return card;
}

// Today's numbers. "Uploads left" is Shortlark's own count: YouTube doesn't tell apps.
function todayCard(t) {
  const stat = (label, value, note, href) => h(href ? "a" : "div", href ? { class: "tile", href } : { class: "tile" },
    h("div", { class: "label" }, label), h("div", { class: "value" }, value),
    note ? h("div", { class: "muted small" }, note) : null);
  return h("section", { class: "card", "aria-label": "Today" }, h("h2", {}, "Today"),
    h("div", { class: "grid" },
      stat("Uploads left today", t.uploads_left === null ? "Sign in to see" : `${t.uploads_left} of ${t.uploads_limit}`,
        `Counted by Shortlark on this PC. Resets ${t.resets}.`),
      stat("Waiting to upload", plural(t.waiting_upload, "clip") + (t.waiting_ai ? `, ${plural(t.waiting_ai, "AI Short")}` : "")),
      stat("Unlisted, not scheduled yet", plural(t.unlisted, "Short"),
        t.review ? `${plural(t.review, "Short")} need${t.review === 1 ? "s" : ""} review` : "", t.review ? "#review" : null),
      stat("Scheduled", plural(t.scheduled, "Short"), "", "#upcoming")));
}

async function dashboard() {
  const [d, c, a] = await Promise.all([api.dashboard(), api.clips(), api.ai_shorts()]);
  const outputBox = h("pre", { class: "output", hidden: !schedulerOutput }, schedulerOutput);
  const runStatus = h("span", { class: "muted small" });

  async function runScheduler(apply) {
    if (apply && !await confirmDialog("Schedule Shorts now?",
        "This writes AI titles and descriptions to your new unlisted Shorts and sets when they " +
        "go public. Shorts that need review are left alone.", "Schedule now")) return;
    const started = await api.run_scheduler(apply);
    if (!started.started) { toast(started.message); return; }
    outputBox.hidden = false;
    outputBox.textContent = apply ? "Scheduling… this can take a while (20 seconds between caption downloads)."
      : "Previewing… nothing changes on YouTube.";
    const end = await follow("scheduler", (s) => {
      runStatus.replaceChildren(s.running ? h("span", { class: "spinner" }) : "", s.running ? " Running" : "");
    });
    schedulerOutput = end.output || "Finished.";
    outputBox.textContent = schedulerOutput;
    if (current === "dashboard") render();
  }

  const automationToggle = h("input", { type: "checkbox", class: "toggle", checked: d.automation.enabled,
    "aria-label": "Automatic scheduling",
    onchange: async (e) => {
      const result = await api.set_automation(e.target.checked, d.automation.time);
      if (!result.ok) { e.target.checked = !e.target.checked; toast(result.message); }
      render();
    } });

  const watchButton = h("button", { onclick: async () => { await api.toggle_watching(); setTimeout(render, 600); } },
    d.watching.active || /Starting|Waiting/.test(d.watching.status) ? "Stop" : "Start");

  return [
    pageHeader("Dashboard", d.headline,
      runStatus,
      h("button", { onclick: () => runScheduler(false) }, "Preview next run"),
      h("button", { class: "primary", onclick: () => runScheduler(true) }, "Run now")),
    h("section", { class: "card", "aria-label": "Automation" },
      h("label", { class: "switch" },
        h("div", {},
          h("h2", {}, `Automatic scheduling is ${d.automation.enabled ? "on" : "off"}`),
          h("p", { class: "muted" }, d.automation.enabled
            ? `Runs every day at ${d.automation.time}, or as soon as the PC is on.` +
              (d.last_activity ? ` Last activity ${d.last_activity}.` : "")
            : "Turn it on to schedule new unlisted Shorts every day without opening the app.")),
        automationToggle)),
    h("div", { class: "grid" },
      h("div", { class: "tile" }, h("div", { class: "label" }, "Clipper"),
        h("div", { class: "value" }, h("span", { class: `dot ${d.watching.active ? "on" : ""}` }),
          h("span", { class: "grow" }, d.watching.status), watchButton),
        d.watching.folder ? h("div", { class: "muted small clip-text", title: d.watching.folder },
          `in ${d.watching.folder_short}`) : null),
      h("a", { class: "tile", href: "#settings" }, h("div", { class: "label" }, "YouTube"),
        h("div", { class: "value" }, h("span", { class: `dot ${d.youtube.ok ? "on" : "off"}` }), d.youtube.text)),
      h("a", { class: "tile", href: "#review" }, h("div", { class: "label" }, "Needs review"),
        h("div", { class: `value ${d.review ? "bad" : ""}` }, d.review ? `${plural(d.review, "Short")} — see why` : "Nothing"))),
    todayCard(d.today),
    a.enabled || a.items.length ? aiCard(a) : null,
    a.enabled ? null : clipsCard(c),
    outputBox,
    h("div", { class: "cols" },
      h("section", { class: "card" },
        h("div", { class: "row between" }, h("h2", {}, "Coming up"),
          h("a", { href: "#upcoming" }, "See all")),
        d.upcoming.length ? h("div", { class: "list" }, d.upcoming.map((u) =>
          h("div", {}, h("span", { class: "when" }, u.when), h("span", { class: "grow" }, u.title))))
          : h("p", { class: "empty" }, "Nothing scheduled yet.")),
      h("section", { class: "card" },
        h("div", { class: "row between" }, h("h2", {}, "Recent activity"),
          h("a", { href: "#logs" }, "Open logs")),
        d.recent.length ? h("div", { class: "list" }, d.recent.map((e) =>
          h("div", {}, h("span", { class: "when" }, e.time), h("span", { class: `grow ${e.level === "bad" ? "bad" : ""}` }, e.text))))
          : h("p", { class: "empty" }, "No activity yet."))),
  ];
}

// ------------------------------------------------------------------- upcoming
async function upcoming() {
  const d = await api.upcoming();
  const row = (u) => h("div", {},
    h("span", { class: "when" }, u.when || "No time yet"),
    h("span", { class: "grow" }, u.title),
    h("a", { onclick: () => api.open("studio", u.video_id) }, "Studio"));
  return [
    pageHeader("Upcoming schedule", "When each Short goes public. You can still change any title in YouTube Studio."),
    h("section", { class: "card" }, h("h2", {}, `Scheduled (${d.scheduled.length})`),
      d.scheduled.length ? h("div", { class: "list" }, d.scheduled.map(row)) : h("p", { class: "empty" }, "Nothing scheduled yet.")),
    d.ready.length ? h("section", { class: "card" }, h("h2", {}, `Title written, waiting for a time (${d.ready.length})`),
      h("div", { class: "list" }, d.ready.map(row))) : null,
    d.waiting ? h("p", { class: "muted" }, `${plural(d.waiting, "Short")} still need captions or a title. The next run handles them.`) : null,
  ];
}

// --------------------------------------------------------------------- review
async function review() {
  const d = await api.review();
  const doRetry = async (ids) => { const r = await api.retry(ids); toast(r.message); render(); };
  const items = d.items.map((item) => {
    const details = h("pre", { class: "output", hidden: true }, item.details);
    return h("article", { class: "review-item" },
      h("img", { class: "thumb", alt: "", src: `https://i.ytimg.com/vi/${encodeURIComponent(item.video_id)}/default.jpg` }),
      h("div", { class: "info" },
        h("span", { class: "strong" }, item.title),
        h("span", { class: "muted small" }, item.uploaded ? `Uploaded ${item.uploaded}` : ""),
        h("span", { class: "bad" }, item.headline),
        h("span", { class: "muted" }, item.advice),
        h("span", { class: "row small" },
          h("a", { onclick: () => api.open("studio", item.video_id) }, "Open in YouTube Studio"),
          h("a", { onclick: () => { details.hidden = !details.hidden; } }, "Show details")),
        details),
      h("div", { class: "row" },
        h("button", { onclick: async () => { const r = await api.skip(item.video_id); toast(r.message); render(); } }, "Skip"),
        h("button", { class: "primary", onclick: () => doRetry([item.video_id]) }, "Retry")));
  });
  return [
    pageHeader("Needs review", "These Shorts were not scheduled. Each one says what happened and what you can do.",
      d.items.length ? h("button", { class: "primary", onclick: () => doRetry(null) }, `Retry all (${d.items.length})`) : null),
    h("div", { class: "note", role: "note" },
      h("span", {}, "A retry runs after any new Shorts. It still waits 20 seconds between caption requests, " +
        "and longer if YouTube has asked the app to slow down.")),
    h("section", { class: "card list" }, items.length ? items : h("p", { class: "empty" }, "Nothing needs review. 🎉")),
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
        chip("scheduler", "Scheduler"), chip("clips", "Clips and uploads")),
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

  const autoToggle = h("input", { type: "checkbox", class: "toggle", checked: s.automation.enabled });
  const autoTime = h("input", { type: "time", value: s.automation.time });
  const windowToggle = h("input", { type: "checkbox", class: "toggle", checked: f.shorts_window_enabled });
  const aiToggles = {};
  const aiCheck = (name) => (aiToggles[name] = h("input", { type: "checkbox", checked: f[name] }));
  const aiEnabled = (aiToggles.ai_shorts_enabled = h("input", { type: "checkbox", class: "toggle", checked: f.ai_shorts_enabled }));
  const tracks = [["0", "Same as clips"], ...[1, 2, 3, 4, 5, 6].map((n) => [String(n), `Track ${n}`])];
  const aiKey = h("input", { type: "password", placeholder: s.ai_key_saved ? "Saved (type to replace)" : "Paste your AI key", autocomplete: "off" });
  const obsPassword = h("input", { type: "password", placeholder: s.obs_password_saved ? "Saved (type to replace)" : "OBS WebSocket password", autocomplete: "off" });
  const aiMessage = h("span", { role: "status" });
  const obsMessage = h("span", { role: "status" });
  const signInMessage = h("span", { role: "status", class: "muted" });
  const ytdlpMessage = h("span", { role: "status" });
  const signInButton = h("button", { onclick: async () => {
    const r = await api.sign_in(); if (!r.started) { toast(r.message); return; }
    signInMessage.className = "muted"; signInMessage.textContent = "Finish signing in in your browser…";
    const end = await follow("sign_in", () => {});
    signInMessage.className = end.ok ? "good" : "bad"; signInMessage.textContent = end.output; } }, "Sign in to YouTube");

  function values() {
    const v = {};
    for (const [name, el] of Object.entries(inputs)) v[name] = el.value;
    v.shorts_window_enabled = windowToggle.checked;
    for (const [name, el] of Object.entries(aiToggles)) v[name] = el.checked;
    v.split = Number(inputs.split.value);
    if (aiKey.value.trim()) v.ai_api_key = aiKey.value.trim();
    if (obsPassword.value) v.password = obsPassword.value;
    return v;
  }

  async function save() {
    const result = await api.save_settings(values());
    if (result.ok) {
      const auto = await api.set_automation(autoToggle.checked, autoTime.value || "09:00");
      if (!auto.ok) { message.className = "message bad"; message.textContent = auto.message; return; }
      aiKey.value = ""; obsPassword.value = "";
    }
    message.className = `message ${result.ok ? "good" : "bad"}`;
    message.textContent = result.message;
  }

  const themeRadios = ["system", "light", "dark"].map((value) => h("label", { class: "row" },
    h("input", { type: "radio", name: "theme", value, checked: s.theme === value,
      onchange: async () => { await api.set_theme(value); applyTheme(value); } }),
    { system: "Match Windows", light: "Light", dark: "Dark" }[value]));

  return [
    pageHeader("Settings", "Changes are saved when you press Save. Keys stay on this PC.",
      h("button", { onclick: () => openWizard() }, "Run setup again"),
      h("button", { class: "primary", onclick: save }, "Save")),
    s.problem ? h("div", { class: "note" }, s.problem) : null,
    message,
    h("div", { class: "settings-grid" },
      h("section", { class: "card" }, h("h2", {}, "Automatic scheduling"),
        h("label", { class: "switch" }, h("span", {}, "Schedule new Shorts every day"), autoToggle),
        field("Daily run time", autoTime, "If the PC is off at that time, it runs as soon as you turn it on.")),
      h("section", { class: "card" }, h("h2", {}, "When Shorts go public"),
        h("label", { class: "switch" }, h("span", {}, "Only between these times (India time)"), windowToggle),
        h("div", { class: "row" },
          field("From", text("shorts_window_start", { type: "time" })),
          field("Until", text("shorts_window_end", { type: "time" })),
          field("Hours apart", text("shorts_gap_hours", { type: "number", min: "0.5", step: "0.5" }))),
        field("Only Shorts uploaded after", text("shorts_cutoff", { type: "date" })),
        field("Most Shorts per run", text("shorts_max_videos", { type: "number", min: "0" }), "0 means all of them.")),
      h("section", { class: "card" }, h("h2", {}, "AI for titles and descriptions"),
        field("Provider", select("ai_provider", [["gemini", "Gemini (free tier)"], ["claude", "Claude"], ["gpt", "OpenAI GPT"]])),
        field("Model", text("ai_model")),
        field("Your AI key", aiKey),
        h("div", { class: "row" }, h("button", { onclick: async () => {
          aiMessage.className = ""; aiMessage.textContent = "Checking…";
          const r = await api.test_ai(inputs.ai_provider.value, inputs.ai_model.value, aiKey.value);
          aiMessage.className = r.ok ? "good" : "bad"; aiMessage.textContent = r.message; } }, "Test key and model"), aiMessage),
        h("p", { class: "muted small" }, "Each description ends with a short note: scheduled with Shortlark, a free tool for streamers, and how to reach Shadow7en on Insta or YT for help.")),
      h("section", { class: "card" }, h("h2", {}, "YouTube"),
        h("p", {}, s.oauth_saved ? "Your Google client file is saved." : "No Google client file yet."),
        h("div", { class: "row" },
          h("button", { onclick: async () => { const r = await api.choose_google_file(); if (r.message) toast(r.message); } }, "Choose Google client file"),
          signInButton),
        h("p", { class: "muted small" }, "One sign-in is used for both uploads and scheduling."),
        signInMessage),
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
      h("section", { class: "card" }, h("h2", {}, "AI Shorts"),
        h("label", { class: "switch" }, h("span", {}, "Make, upload and schedule each replay with AI"), aiEnabled),
        h("p", { class: "muted small" }, "Each replay is listened to on this PC, the AI picks the best part and writes the title, " +
          "and it is uploaded as private with a publish time. Only the words, their timings, loudness numbers and the game name go to the AI. " +
          "Stop and start watching after saving to use the new settings."),
        h("label", { class: "row" }, aiCheck("ai_shorts_review"), "Let me approve each Short before it is uploaded"),
        h("label", { class: "row" }, aiCheck("ai_shorts_live"), "Make Shorts during the stream (uses some CPU while you play)"),
        h("label", { class: "row" }, aiCheck("ai_shorts_captions"), "Word-by-word captions"),
        h("label", { class: "row" }, aiCheck("ai_shorts_hook"), "Short hook text at the top"),
        h("div", { class: "row" },
          field("From", text("ai_shorts_window_start", { type: "time" })),
          field("Until", text("ai_shorts_window_end", { type: "time" })),
          field("Hours apart", text("ai_shorts_gap_hours", { type: "number", min: "0.25", step: "0.25" }))),
        h("div", { class: "row" },
          field("Microphone track", select("ai_shorts_mic_track", tracks)),
          field("Game audio track", select("ai_shorts_game_track", tracks))),
        field("Save AI Shorts in", text("ai_shorts_output_dir", { placeholder: s.ai_shorts_default_dir }),
          "Their own folder, apart from your normal clips. Leave empty for the folder shown."),
        h("div", { class: "row" },
          h("button", { onclick: async () => {
            const r = await api.choose_replay_folder(inputs.ai_shorts_output_dir.value);
            if (r.ok) inputs.ai_shorts_output_dir.value = r.path; else if (r.message) toast(r.message); } }, "Browse…"),
          h("button", { onclick: () => { inputs.ai_shorts_output_dir.value = ""; } }, "Use the Desktop folder")),
        h("p", { class: "muted small" }, "India time. Shorts never go public sooner than 30 minutes ahead. " +
          "The tracks are the OBS audio tracks in your replay; with separate tracks, silence is only cut when the game is quiet too.")),
      h("section", { class: "card" }, h("h2", {}, "Caption downloader (yt-dlp)"),
        h("p", {}, `Version ${s.ytdlp.version}${s.ytdlp.downloaded ? " (updated by you)" : " (built in)"}.`),
        h("p", { class: "muted small" }, "If captions stop downloading, YouTube may have changed something. Updating yt-dlp usually fixes it, without a new Shortlark."),
        h("div", { class: "row" },
          h("button", { onclick: async () => {
            const r = await api.update_ytdlp(); if (!r.started) { toast(r.message); return; }
            ytdlpMessage.className = ""; ytdlpMessage.textContent = "Checking…";
            const end = await follow("ytdlp", () => {});
            ytdlpMessage.className = end.ok ? "good" : "bad"; ytdlpMessage.textContent = end.output; } }, "Check for update"),
          s.ytdlp.downloaded ? h("button", { onclick: async () => {
            const r = await api.use_built_in_ytdlp(); toast(r.message); render(); } }, "Use built-in version") : null),
        ytdlpMessage),
      h("section", { class: "card" }, h("h2", {}, "Appearance"),
        h("div", { class: "row", role: "radiogroup", "aria-label": "Theme" }, themeRadios),
        h("p", { class: "muted small" }, "The tray icon (ShortlarkTray) keeps watching OBS when this window is closed."))),
  ];
}

// --------------------------------------------------------------------- wizard
async function openWizard() {
  const s = await api.settings();
  const f = s.form;
  const steps = ["Welcome", "OBS", "Google", "YouTube", "AI", "Schedule"];
  let step = 0;
  const state = { host: f.host, port: f.port, facecam: f.facecam, password: "", provider: f.ai_provider,
    model: f.ai_model, key: "", automation: true, time: s.automation.time,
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
        h("p", {}, "This takes about 10 minutes. You will connect OBS, your own Google project, your YouTube channel and your own AI key."),
        h("p", { class: "muted" }, "Everything stays on this PC. Nothing is shared with the app's makers.")];
      case "OBS": return [h("h1", {}, "Connect OBS"),
        h("p", { class: "muted" }, "In OBS: Tools → WebSocket Server Settings → Enable. Copy the port and password here."),
        h("div", { class: "row" }, field("Host", bind("host")), field("Port", bind("port", { type: "number" }))),
        field("Password", bind("password", { type: "password", placeholder: s.obs_password_saved ? "Saved" : "" })),
        field("Facecam source name", bind("facecam"), "The exact name of your camera source in OBS."),
        h("div", { class: "row" }, h("button", { onclick: async () => { msg.textContent = "Connecting…";
          say(await api.test_obs({ host: state.host, port: state.port, password: state.password })); } }, "Test connection")), msg];
      case "Google": return [h("h1", {}, "Your Google project"),
        h("p", {}, "Shortlark uses your own free Google Cloud project, so your quota and sign-in are yours alone."),
        h("ol", { class: "muted" },
          h("li", {}, "Open console.cloud.google.com and create a project."),
          h("li", {}, "APIs & Services → Library → enable YouTube Data API v3."),
          h("li", {}, "OAuth consent screen → External; add yourself as a test user."),
          h("li", {}, "Credentials → Create credentials → OAuth client ID → Desktop app → Download JSON.")),
        h("p", {}, s.oauth_saved ? "A Google client file is already saved. You can choose a new one." : ""),
        h("div", { class: "row" }, h("button", { class: "primary", onclick: async () => say(await api.choose_google_file()) }, "Choose the downloaded file")), msg];
      case "YouTube": return [h("h1", {}, "Sign in to YouTube"),
        h("p", {}, "Your browser opens. Pick your Google account, then the channel your Shorts are on."),
        h("p", { class: "muted" }, "If Google says the app is not verified, press Advanced → Go to (unsafe). It is your own project."),
        h("div", { class: "row" }, h("button", { class: "primary", onclick: async () => {
          const r = await api.sign_in(); if (!r.started) { say({ ok: false, message: r.message }); return; }
          msg.textContent = "Waiting for you to finish in the browser…";
          say(await follow("sign_in", () => {})); } }, "Sign in")), msg];
      case "AI": return [h("h1", {}, "Your AI key"),
        h("p", {}, "Titles and descriptions are written by AI. Gemini has a free tier: get a key at aistudio.google.com."),
        h("div", { class: "row" },
          field("Provider", (() => { const el = h("select", { onchange: (e) => { state.provider = e.target.value; } },
            [["gemini", "Gemini (free tier)"], ["claude", "Claude"], ["gpt", "OpenAI GPT"]].map(([v, l]) =>
              h("option", { value: v, selected: state.provider === v }, l))); return el; })()),
          field("Model", bind("model"))),
        field("Key", bind("key", { type: "password", placeholder: s.ai_key_saved ? "Saved" : "Paste your key" })),
        h("div", { class: "row" }, h("button", { onclick: async () => { msg.textContent = "Checking…";
          say(await api.test_ai(state.provider, state.model, state.key)); } }, "Test key")), msg];
      case "Schedule": return [h("h1", {}, "When should Shorts go public?"),
        h("div", { class: "row" }, field("From", bind("start", { type: "time" })), field("Until", bind("end", { type: "time" })),
          field("Hours apart", bind("gap", { type: "number", min: "0.5", step: "0.5" }))),
        h("label", { class: "switch" }, h("span", {}, "Schedule new Shorts automatically every day"),
          h("input", { type: "checkbox", class: "toggle", checked: state.automation, onchange: (e) => { state.automation = e.target.checked; } })),
        field("Daily run time", bind("time", { type: "time" })),
        h("p", { class: "muted small" }, "Each description ends with a short note: scheduled with Shortlark, a free tool for streamers, and how to reach Shadow7en for help."),
        msg];
    }
    return [];
  }

  async function finish() {
    const values = { host: state.host, port: state.port, facecam: state.facecam, ai_provider: state.provider,
      ai_model: state.model, shorts_window_start: state.start, shorts_window_end: state.end, shorts_gap_hours: state.gap };
    if (state.password) values.password = state.password;
    if (state.key) values.ai_api_key = state.key;
    const r = await api.save_settings(values);
    if (!r.ok) { toast(r.message); return; }
    const a = await api.set_automation(state.automation, state.time || "09:00");
    if (!a.ok) toast(a.message);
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

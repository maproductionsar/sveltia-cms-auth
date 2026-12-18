const $ = (s, el = document) => el.querySelector(s);
let TZ = "America/New_York", TZL = "ET";
const fmtTime = (ts, opts) => {
  try { return new Date(ts * 1000).toLocaleString("en-US", { timeZone: TZ, hour12: true, ...opts }); }
  catch { return new Date(ts * 1000).toLocaleString("en-US", { hour12: true, ...opts }); }
};
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const ago = (ts) => {
  if (!ts) return "never";
  const s = Math.round(Date.now() / 1000 - ts);
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return fmtTime(ts, { month: "short", day: "numeric" });
};

async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.body && !(opts.body instanceof FormData)) {
    init.body = JSON.stringify(opts.body);
    init.headers = { "Content-Type": "application/json" };
  }
  const r = await fetch(path, init);
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch {}
    toast(msg);
    throw new Error(msg);
  }
  return r.json();
}

function toast(msg) {
  const t = document.createElement("div");
  t.className = "toast";
  t.textContent = msg;
  document.body.append(t);
  setTimeout(() => t.remove(), 3500);
}

// ---------------- tabs ----------------
let tab = "streamers";
document.querySelectorAll("nav button").forEach((b) =>
  b.addEventListener("click", () => {
    document.querySelectorAll("nav button").forEach((x) => x.classList.toggle("active", x === b));
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x.id === `tab-${b.dataset.tab}`));
    tab = b.dataset.tab;
    refresh();
  }),
);

// ---------------- streamers ----------------
let streamers = [];

$("#add-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  await api("/api/streamers", {
    method: "POST",
    body: { platform: f.get("platform"), channel: f.get("channel"), categories: f.get("categories").split(",") },
  });
  e.target.reset();
  toast("Streamer added");
  loadStatus();
});

function streamerCard(s) {
  const el = document.createElement("div");
  el.className = "card streamer";
  el.dataset.id = s.id;
  el.innerHTML = `
    <label class="switch"><input type="checkbox" class="enabled" ${s.enabled ? "checked" : ""}/> on</label>
    <div class="top"><span class="dot"></span><span class="name">${esc(s.display_name || s.channel)}</span>
      <span class="tag">${esc(s.platform)}</span><span class="rec"></span></div>
    <div class="meta"></div>
    <div class="stats">
      <div class="stat"><b class="mpm">-</b><span>chat / min</span></div>
      <div class="stat"><b class="ratio">-</b><span>vs normal</span></div>
      <div class="stat"><b class="yield">-</b><span>clips passed</span></div>
    </div>
    <div class="meter"><i style="width:0"></i></div>
    <label class="field">Categories to clip (blank = anything)
      <input class="categories" value="${esc(s.categories.join(", "))}" placeholder="e.g. Just Chatting, Grand Theft Auto V, Valorant"/></label>
    <div class="field"><div>Sensitivity <b class="sens-val">${s.sensitivity}x</b> <span class="small muted">(higher = more clips)</span></div>
      <div class="sens-row"><button type="button" class="sens-step" data-step="-0.1" aria-label="Less sensitive">−</button>
        <input class="sensitivity" type="range" min="0.3" max="3" step="0.1" value="${s.sensitivity}" aria-label="Sensitivity"/>
        <button type="button" class="sens-step" data-step="0.1" aria-label="More sensitive">+</button></div></div>
    <div class="actions">
      <button class="save">Save</button>
      <button class="cam ghost">${s.cam ? "Edit cam box" : "Set cam box"}</button>
      <button class="clipnow ghost">Clip now</button>
      <button class="remove ghost danger">Remove</button>
    </div>`;
  const sens = $(".sensitivity", el);
  let sensTimer;
  const saveSens = () => {  // saves on its own, no need to press Save
    clearTimeout(sensTimer);
    sensTimer = setTimeout(async () => {
      await api(`/api/streamers/${s.id}`, { method: "PATCH", body: { sensitivity: +sens.value } });
      toast(`Sensitivity ${sens.value}x saved`);
    }, 700);
  };
  sens.addEventListener("input", () => ($(".sens-val", el).textContent = `${sens.value}x`));
  sens.addEventListener("change", saveSens);
  el.querySelectorAll(".sens-step").forEach((b) => b.addEventListener("click", () => {
    const v = Math.min(3, Math.max(0.3, Math.round((+sens.value + +b.dataset.step) * 10) / 10));
    sens.value = v;
    $(".sens-val", el).textContent = `${sens.value}x`;
    saveSens();
  }));
  $(".enabled", el).addEventListener("change", async (e) => {
    await api(`/api/streamers/${s.id}`, { method: "PATCH", body: { enabled: e.target.checked } });
    loadStatus();
  });
  $(".save", el).addEventListener("click", async () => {
    await api(`/api/streamers/${s.id}`, {
      method: "PATCH",
      body: { categories: $(".categories", el).value.split(","), sensitivity: +$(".sensitivity", el).value },
    });
    toast("Saved");
  });
  $(".remove", el).addEventListener("click", async () => {
    if (!confirm(`Stop tracking ${s.channel}?`)) return;
    await api(`/api/streamers/${s.id}`, { method: "DELETE" });
    el.remove();
    loadStatus();
  });
  $(".clipnow", el).addEventListener("click", async () => {
    const r = await api(`/api/streamers/${s.id}/clip-now`, { method: "POST" });
    toast(`Clip #${r.clip_id} started from the last minute`);
  });
  $(".cam", el).addEventListener("click", () => openCam(s));
  return el;
}

function updateCard(el, s) {
  el.classList.toggle("disabled", !s.enabled);
  const dot = $(".dot", el);
  dot.className = "dot " + (s.live === true ? "live" : s.live === null ? "unknown" : "");
  dot.title = s.live === true ? "live" : s.live === null ? "live status unknown (no Twitch API keys)" : "offline";
  $(".meta", el).textContent = s.live
    ? `${s.category || "?"} · ${s.viewers?.toLocaleString() ?? "?"} viewers · ${s.stream_title || ""}`
    : s.live === false || (s.live === null && !s.recording) ? "Offline — paused, no credits used" : "Watching chat";
  $(".rec", el).textContent = s.recording ? "● REC" : "";
  $(".mpm", el).textContent = s.msgs_per_min;
  $(".ratio", el).textContent = s.spike_ratio ? `${s.spike_ratio}x` : "-";
  $(".yield", el).textContent = s.stats ? `${s.stats.passed || 0}/${s.stats.clips || 0}` : "0/0";
  $(".meter i", el).style.width = `${Math.min(100, ((s.spike_ratio || 0) / 4) * 100)}%`;
  $(".cam", el).textContent = s.cam ? "Edit cam box" : "Set cam box";
}

function renderStreamers() {
  const grid = $("#streamers");
  const ids = new Set(streamers.map((s) => String(s.id)));
  [...grid.children].forEach((c) => !ids.has(c.dataset.id) && c.remove());
  if (!streamers.length) grid.innerHTML = `<p class="muted">No streamers yet - add one above. Any game or category works.</p>`;
  else grid.querySelector("p")?.remove();
  for (const s of streamers) {
    let el = grid.querySelector(`[data-id="${s.id}"]`);
    if (!el) { el = streamerCard(s); grid.append(el); }
    updateCard(el, s);
  }
  const sel = $("#upload-streamer");
  const cur = sel.value;
  sel.innerHTML = streamers.map((s) => `<option value="${s.id}">${esc(s.display_name || s.channel)}</option>`).join("");
  if (cur) sel.value = cur;
}

async function loadDiscovery() {
  const d = await api("/api/discovery");
  const box = $("#discovery");
  if (!d.twitch_api) { box.innerHTML = `<p class="muted small">Add your Twitch API keys to .env to get suggestions.</p>`; return; }
  if (!d.enabled) { box.innerHTML = `<p class="muted small">Discovery is off in Settings.</p>`; return; }
  box.innerHTML = d.suggestions.length ? `<div class="disc">${d.suggestions.map((s) => `<div class="disc-row" data-login="${esc(s.login)}">
      <div><a href="https://twitch.tv/${esc(s.login)}" target="_blank" rel="noopener"><b>${esc(s.display_name)}</b></a>
        ${s.rising ? `<span class="tag rising">🔥 rising</span>` : ""}
        <div class="small muted">${esc(s.category || "")} · ~${Math.round(s.avg_viewers).toLocaleString()} viewers (peak ${s.max_viewers.toLocaleString()}) · seen ${s.times_seen}×</div>
        <div class="small muted ell">${esc(s.sample_title || "")}</div></div>
      <div class="actions"><button class="primary" data-dact="add">Add</button><button class="ghost" data-dact="dismiss">Dismiss</button></div>
    </div>`).join("")}</div>` : `<p class="muted small">No suggestions yet - they appear after the first scan.</p>`;
}
$("#discovery").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-dact]"); if (!b) return;
  const login = b.closest(".disc-row").dataset.login;
  b.disabled = true;
  try {
    if (b.dataset.dact === "add") { await api("/api/streamers", { method: "POST", body: { channel: login } }); toast(`Now tracking ${login}`); loadStatus(); }
    else await api(`/api/discovery/${encodeURIComponent(login)}/dismiss`, { method: "POST" });
  } finally { loadDiscovery(); }
});
$("#disc-scan").addEventListener("click", async (e) => {
  e.target.disabled = true;
  try { const r = await api("/api/discovery/scan", { method: "POST" }); toast(`Looked at ${r.seen} live streamers`); loadDiscovery(); }
  finally { e.target.disabled = false; }
});

async function loadStatus() {
  const st = await api("/api/status");
  streamers = st.streamers;
  const i = st.integrations;
  $("#integrations").innerHTML = [
    ["Chat", i.chat_connected], ["Claude", i.anthropic], ["Twitch API", i.twitch_api], ["YouTube", i.youtube], ["TikTok", i.tiktok], ...(i.discord ? [["Discord", i.discord]] : []), ...(i.slack || !i.discord ? [["Slack", i.slack]] : []),
  ].map(([n, on]) => `<span class="pill ${on ? "on" : "off"}" title="${on ? "connected" : "not configured"}">${on ? "●" : "○"} ${n}</span>`).join("");
  const ready = st.counts.ready || 0;
  $("#ready-badge").textContent = ready;
  $("#ready-badge").classList.toggle("hidden", !ready);
  const nd = st.counts.draft || 0;
  $("#drafts-badge").textContent = nd;
  $("#drafts-badge").classList.toggle("hidden", !nd);
  renderStreamers();
  if (st.pause.timezone) { TZ = st.pause.timezone; TZL = st.pause.tz_label || TZL; }
  renderPause(st.pause);
  lastPause = st.pause;
  renderAlerts(st.alerts || []);
  if (tab === "schedule") renderSchedNow();
  renderSpend(st.spend);
}

const signinState = {};  // youtube/tiktok -> "running" while the sign-in window is open on the Mac
const SIGNIN_LABEL = { youtube: "YouTube", tiktok: "TikTok" };
function renderAlerts(alerts) {
  const box = $("#alerts");
  box.classList.toggle("hidden", !alerts.length);
  const signins = [...new Set(alerts.map((a) => a.key).filter((k) => SIGNIN_LABEL[k]))];
  box.innerHTML = alerts.map((a) => `<div class="alert ${a.level}">${a.level === "error" ? "⛔" : "⚠️"} ${esc(a.message)}
    <span class="muted small">since ${stamp(a.first_seen)}</span></div>`).join("")
    + (alerts.length ? `<div class="alert-actions"><button class="ghost small-btn" id="recheck">Check again</button>${signins.map((k) =>
        `<button class="primary small-btn" data-signin="${k}" ${signinState[k] ? "disabled" : ""}>${signinState[k]
          ? `Waiting - click Allow in the window on your Mac…` : `🔑 Sign in to ${SIGNIN_LABEL[k]}`}</button>`).join("")}</div>` : "");
}
async function signIn(which) {
  signinState[which] = "running";
  await api(`/api/signin/${which}`, { method: "POST" });
  toast(`A ${SIGNIN_LABEL[which]} sign-in window opened on your Mac - choose the channel's account and click Allow`);
  loadStatus();
  const until = Date.now() + 10.5 * 60 * 1000;
  while (Date.now() < until) {
    await new Promise((r) => setTimeout(r, 3000));
    const s = await api(`/api/signin/${which}`);
    if (s.state === "done") { delete signinState[which]; toast(`Signed back in to ${SIGNIN_LABEL[which]} ✓`); renderAlerts(await api("/api/health/check", { method: "POST" })); return; }
    if (s.state === "failed" || s.state === "idle") { delete signinState[which]; toast(`${SIGNIN_LABEL[which]} sign-in didn't finish: ${s.detail || "try again"}`); loadStatus(); return; }
  }
  delete signinState[which]; loadStatus();
}
$("#alerts").addEventListener("click", async (e) => {
  const si = e.target.closest("[data-signin]");
  if (si) { si.disabled = true; try { await signIn(si.dataset.signin); } catch { delete signinState[si.dataset.signin]; } return; }
  if (e.target.id !== "recheck") return;
  e.target.disabled = true;
  renderAlerts(await api("/api/health/check", { method: "POST" }));
});
const money = (v) => (v == null ? "-" : v < 1 ? `${(v * 100).toFixed(v < 0.1 ? 1 : 0)}¢` : `$${v.toFixed(2)}`);
function renderSpend(s) {
  if (!s) return;
  const el = $("#spend");
  el.textContent = `AI today ${money(s.today)} · month ${money(s.month)}` + (s.avg_per_clip_7d != null ? ` · ~${money(s.avg_per_clip_7d)}/clip` : "");
  const steps = Object.entries(s.by_step_month || {}).map(([k, v]) => `${k.replace("_", " ")}: ${money(v)}`).join("\n");
  el.title = `This month by step:\n${steps || "no AI calls yet"}\n\nCalculated from the token counts Claude reports.`;
}

function renderPause(p) {
  document.querySelectorAll("#pausebar [data-mode]").forEach((b) => b.classList.toggle("active", b.dataset.mode === p.mode));
  const bar = $("#pausebar");
  bar.classList.toggle("paused", !p.editing_allowed && p.mode !== "all");
  bar.classList.toggle("stopped", p.mode === "all" || p.scheduled_pause);
  const parts = [p.reason];
  if (p.editing_now) parts.push(`editing ${p.editing_now} now`);
  if (p.queued) parts.push(`${p.queued} moment${p.queued === 1 ? "" : "s"} queued`);
  if (p.work_hours && p.mode === "running" && !p.scheduled_pause) parts.push(`editing ${p.work_hours_label}`);
  if (p.pause_hours && !p.scheduled_pause) parts.push(`pauses ${p.pause_hours_label}`);
  $("#pause-reason").textContent = parts.join(" · ");
}
$("#pausebar").addEventListener("click", async (e) => {
  if (e.target.closest("#pause-schedule")) {
    document.querySelector('nav button[data-tab="schedule"]').click();
    return;
  }
  const b = e.target.closest("[data-mode]"); if (!b) return;
  await api("/api/settings", { method: "PUT", body: { pause_mode: b.dataset.mode } });
  toast({ running: "Resumed", editing: "Editing paused - still recording moments", all: "Paused everything" }[b.dataset.mode]);
  loadStatus();
});

// ---------------- cam picker ----------------
let camFor = null, camRect = null;
function openCam(s) {
  camFor = s;
  camRect = s.cam ? { ...s.cam } : null;
  const img = $("#cam-img");
  img.src = `/api/streamers/${s.id}/frame?t=${Date.now()}`;
  img.onerror = () => { toast("No live frame yet - the streamer must be live and recording"); $("#cam-dialog").close(); };
  img.onload = drawCam;
  $("#cam-dialog").showModal();
}
function drawCam() {
  const box = $("#cam-box");
  if (!camRect) { box.style.display = "none"; return; }
  Object.assign(box.style, { display: "block", left: `${camRect.x * 100}%`, top: `${camRect.y * 100}%`, width: `${camRect.w * 100}%`, height: `${camRect.h * 100}%` });
}
(() => {
  const wrap = $(".cam-wrap");
  let start = null;
  const pos = (e) => {
    const r = wrap.getBoundingClientRect();
    return { x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)) };
  };
  wrap.addEventListener("pointerdown", (e) => { start = pos(e); wrap.setPointerCapture(e.pointerId); e.preventDefault(); });
  wrap.addEventListener("pointermove", (e) => {
    if (!start) return;
    const p = pos(e);
    camRect = { x: Math.min(start.x, p.x), y: Math.min(start.y, p.y), w: Math.abs(p.x - start.x), h: Math.abs(p.y - start.y) };
    drawCam();
  });
  wrap.addEventListener("pointerup", () => (start = null));
})();
$("#cam-cancel").addEventListener("click", () => $("#cam-dialog").close());
$("#cam-clear").addEventListener("click", async () => {
  await api(`/api/streamers/${camFor.id}`, { method: "PATCH", body: { cam: null } });
  $("#cam-dialog").close(); toast("Using full-frame layout"); loadStatus();
});
$("#cam-save").addEventListener("click", async () => {
  if (!camRect || camRect.w < 0.02 || camRect.h < 0.02) return toast("Drag a box around the cam first");
  await api(`/api/streamers/${camFor.id}`, { method: "PATCH", body: { cam: camRect } });
  $("#cam-dialog").close(); toast("Cam box saved"); loadStatus();
});

// ---------------- clips ----------------
const FILTERS = ["", "ready", "draft", "queued", "processing", "scheduled", "published", "rejected", "failed"];
let clipFilter = "";
$("#clip-filters").innerHTML = FILTERS.map((f) => `<button data-f="${f}" class="${f === clipFilter ? "active" : ""}">${f || "all"}</button>`).join("");
$("#clip-filters").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  clipFilter = b.dataset.f;
  document.querySelectorAll("#clip-filters button").forEach((x) => x.classList.toggle("active", x === b));
  loadClips();
});

$("#upload-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const r = await api("/api/upload", { method: "POST", body: new FormData(e.target) });
  e.target.reset();
  toast(`Processing as clip #${r.clip_id}`);
  loadClips();
});

// ---------------- schedule menu (Ready clips + Drafts) ----------------
function closeSchedule() { document.querySelector(".sched-pop")?.remove(); }
function openSchedule(id, btn) {
  const open = document.querySelector(".sched-pop");
  closeSchedule();
  if (open && open.dataset.id === String(id)) return;  // second tap closes it
  const pop = document.createElement("div");
  pop.className = "sched-pop";
  pop.dataset.id = id;
  const pad = (n) => String(n).padStart(2, "0");
  const d = new Date(Date.now() + 3600e3);
  const local = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  pop.innerHTML = `<div class="sched-h">Schedule clip #${id}</div>
    <button class="primary" data-when="auto">⚡ Best time <span class="small">(let it decide)</span></button>
    <div class="small muted">or from right now:</div>
    <div class="sched-grid">${[[15, "15 min"], [60, "1 hr"], [180, "3 hr"], [360, "6 hr"], [720, "12 hr"], [1440, "24 hr"]]
      .map(([m, l]) => `<button data-when="delay" data-min="${m}">in ${l}</button>`).join("")}</div>
    <div class="sched-custom"><input type="number" min="1" step="1" value="2" aria-label="amount">
      <select aria-label="unit"><option value="1">minutes</option><option value="60" selected>hours</option><option value="1440">days</option></select>
      <button data-when="custom">Set</button></div>
    <div class="small muted">or an exact time:</div>
    <div class="sched-custom"><input type="datetime-local" value="${local}" min="${local.slice(0, 11)}00:00"><button data-when="exact">Set</button></div>
    <button class="ghost" data-when="cancel">Cancel</button>`;
  document.body.append(pop);
  const r = btn.getBoundingClientRect(), w = Math.min(300, window.innerWidth - 24);
  pop.style.width = w + "px";
  pop.style.left = Math.max(12, Math.min(r.left + window.scrollX, window.scrollX + window.innerWidth - w - 12)) + "px";
  pop.style.top = (r.bottom + window.scrollY + 6) + "px";
  pop.scrollIntoView({ block: "nearest", behavior: "smooth" });
  pop.addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-when]"); if (!b) return;
    const w = b.dataset.when;
    if (w === "cancel") return closeSchedule();
    let qs = "";
    if (w === "delay") qs = `?delay_minutes=${b.dataset.min}`;
    if (w === "custom") {
      const n = +pop.querySelector(".sched-custom input[type=number]").value, unit = +pop.querySelector("select").value;
      if (!(n > 0)) return toast("Enter how long to wait");
      qs = `?delay_minutes=${n * unit}`;
    }
    if (w === "exact") {
      const v = pop.querySelector("input[type=datetime-local]").value, t = new Date(v).getTime() / 1000;
      if (!v || !(t > Date.now() / 1000)) return toast("Pick a time in the future");
      qs = `?at=${t}`;
    }
    pop.querySelectorAll("button").forEach((x) => (x.disabled = true));
    b.textContent = "Uploading…";
    try {
      const c = await api(`/api/clips/${id}/approve${qs}`, { method: "POST" });
      const want = c.trigger?.want_at;
      toast(c.drafted ? (want ? `YouTube's upload limit is hit - kept in Drafts, it'll go live ${stamp(want)} (or the next good slot) once it uploads`
                              : "YouTube's upload limit is hit - kept in Drafts, it'll upload automatically")
                      : `Scheduled - goes live ${stamp(c.publish_at)}`);
      closeSchedule();
    } catch { pop.querySelectorAll("button").forEach((x) => (x.disabled = false)); b.textContent = "Try again"; return; }
    clipSig = ""; draftSig = ""; loadClips(); loadDrafts(); loadStatus();
  });
}
document.addEventListener("click", (e) => {
  const pop = document.querySelector(".sched-pop");
  if (pop && !pop.contains(e.target) && !e.target.closest('button[data-act="approve"]')) closeSchedule();
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeSchedule(); });

// Update a list of cards in place: only cards that changed are rebuilt, the rest (and their loaded
// videos) stay put, and the scroll position is held - so tapping a button doesn't throw you to the top.
function patchList(grid, items) {
  const y = window.scrollY;
  const old = new Map([...grid.children].filter((el) => el.dataset.key).map((el) => [el.dataset.key, el]));
  if (!old.size) grid.innerHTML = "";
  const tmp = document.createElement("div");
  let prev = null;
  for (const it of items) {
    let el = old.get(it.key);
    if (!el || el.dataset.sig !== it.sig) {
      tmp.innerHTML = it.html;
      const fresh = tmp.firstElementChild;
      fresh.dataset.key = it.key;
      fresh.dataset.sig = it.sig;
      if (el) el.replaceWith(fresh);
      el = fresh;
    }
    old.delete(it.key);
    const want = prev ? prev.nextElementSibling : grid.firstElementChild;
    if (want !== el) grid.insertBefore(el, want);
    prev = el;
  }
  old.forEach((el) => el.remove());
  [...grid.children].forEach((el) => { if (!el.dataset.key) el.remove(); });
  if (Math.abs(window.scrollY - y) > 2) window.scrollTo(0, y);
  requestAnimationFrame(() => { if (Math.abs(window.scrollY - y) > 2) window.scrollTo(0, y); });
}

let draftSig = "";
async function loadDrafts() {
  const d = await api("/api/drafts");
  const st = $("#drafts-status");
  st.innerHTML = !d.youtube ? `<span class="err">YouTube isn't connected - drafts can't upload.</span>`
    : d.blocked_until ? `⏳ YouTube is refusing uploads right now (upload limit). Next automatic try at <b>${stamp(d.blocked_until)}</b>.`
    : d.drafts.length ? (d.auto ? `✅ Uploading automatically as YouTube allows.` : `Automatic upload is off in Settings - use Try uploading now.`)
    : `No drafts.`;
  const sig = JSON.stringify(d.drafts.map((c) => [c.id, c.starred, c.updated_at]));
  if (sig === draftSig) return;
  draftSig = sig;
  if (!d.drafts.length) { $("#drafts").innerHTML = `<p class="muted">Nothing waiting. Use "Save to Drafts" on a Ready clip, or clips land here automatically when YouTube's upload limit is hit.</p>`; return; }
  patchList($("#drafts"), d.drafts.map((c, i) => ({ key: String(c.id), sig: JSON.stringify([i, c.starred, c.updated_at, c.error, c.trigger?.want_at, c.title]), html: `<div class="card clip" data-id="${c.id}">
      <video src="/api/clips/${c.id}/video?v=${c.updated_at}" controls preload="metadata" playsinline></video>
      <h3>${c.starred ? "⭐ " : ""}${esc(c.title || `Clip #${c.id}`)}</h3>
      <div class="small muted">#${i + 1} in line · ${esc(c.channel)} · ${(c.scores && c.scores.overall != null) ? c.scores.overall + "/10" : "no score"}</div>
      ${c.error ? `<div class="small muted">${esc(c.error)}</div>` : ""}
      ${c.trigger?.want_at > Date.now() / 1000 ? `<div class="small">🕒 Will go live ${stamp(c.trigger.want_at)} once it uploads</div>` : ""}
      <div class="actions" style="margin-top:8px">
        <button class="ghost star ${c.starred ? "on" : ""}" data-act="star">${c.starred ? "★ Starred" : "☆ Star"}</button>
        <button class="primary" data-act="approve">🗓 Schedule</button>
        <button data-act="approve-now">🚀 Try to post now</button>
        <button class="ghost" data-act="undraft">Back to Ready</button>
        <a href="/api/clips/${c.id}/video" download><button class="ghost">Download</button></a>
      </div></div>` })));
}
$("#drafts").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act]"); if (!b) return;
  const id = b.closest(".clip").dataset.id, act = b.dataset.act;
  if (act === "approve") { openSchedule(+id, b); return; }
  b.disabled = true;
  try {
    if (act === "star") await api(`/api/clips/${id}/star`, { method: "POST", body: { starred: !b.classList.contains("on") } });
    if (act === "undraft") await api(`/api/clips/${id}/undraft`, { method: "POST" });
    if (act === "approve-now") {
      const r = await api(`/api/clips/${id}/approve?now=true`, { method: "POST" });
      toast(r.drafted ? "YouTube's upload limit is still on - it stays in Drafts and uploads automatically when it lifts" : "Posted - it's live on YouTube now");
    }
  } finally { b.disabled = false; draftSig = ""; loadDrafts(); loadStatus(); }
});
$("#drafts-now").addEventListener("click", async (e) => {
  e.target.disabled = true;
  try { const r = await api("/api/drafts/upload-now", { method: "POST" }); toast(r.uploaded ? `Uploaded ${r.uploaded} draft(s)` : "YouTube isn't accepting uploads yet"); }
  finally { e.target.disabled = false; draftSig = ""; loadDrafts(); }
});

let clipSig = "";
const store = { get: (k) => { try { return localStorage.getItem(k); } catch { return null; } },
                set: (k, v) => { try { localStorage.setItem(k, v); } catch {} } };
$("#clip-score").value = store.get("clipScore") || "";
$("#clip-sort").value = store.get("clipSort") || "newest";
for (const id of ["clip-score", "clip-sort"]) {
  $(`#${id}`).addEventListener("change", (e) => {
    store.set(id === "clip-score" ? "clipScore" : "clipSort", e.target.value);
    clipSig = ""; loadClips();
  });
}
const stamp = (ts) => ts ? `${fmtTime(ts, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })} ${TZL}` : null;

let compSig = "";
async function loadComps() {
  const comps = await api("/api/compilations");
  const sig = JSON.stringify(comps.map((c) => [c.id, c.status]));
  if (sig === compSig) return;
  compSig = sig;
  $("#comps").innerHTML = comps.length ? comps.map((c) => `<div class="comp" data-id="${c.id}">
      ${c.status === "ready" || c.status === "scheduled" || c.status === "published"
        ? `<video src="/api/compilations/${c.id}/video" controls preload="metadata" playsinline></video>` : ""}
      <div><b>${esc(c.title || `Compilation #${c.id}`)}</b>
        <div class="small muted">${c.clip_ids.length} clips · built ${stamp(c.created)}${c.duration ? ` · ${Math.round(c.duration)}s` : ""}</div>
        <div style="margin:6px 0"><span class="status ${c.status === "building" ? "processing" : c.status}">${esc(c.status)}</span></div>
        ${c.error ? `<div class="err">${esc(c.error)}</div>` : ""}
        ${c.youtube_id ? `<a class="small" href="https://youtube.com/watch?v=${c.youtube_id}" target="_blank" rel="noopener">YouTube ↗</a>` : ""}
        <div class="actions">
          ${c.status === "ready" ? `<button class="primary" data-cact="schedule">Schedule</button><button data-cact="now">Post now</button>` : ""}
          ${c.path ? `<a href="/api/compilations/${c.id}/video" download><button class="ghost">Download</button></a>` : ""}
          ${c.status !== "building" ? `<button class="ghost danger" data-cact="delete">Delete</button>` : ""}
        </div></div></div>`).join("")
    : `<p class="muted small">None yet.</p>`;
}
$("#comp-build").addEventListener("click", async (e) => {
  e.target.disabled = true;
  try { await api("/api/compilations/build", { method: "POST" }); toast("Building the compilation - this takes a few minutes"); compSig = ""; setTimeout(loadComps, 1500); }
  finally { e.target.disabled = false; }
});
$("#comps").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-cact]"); if (!b) return;
  const id = b.closest(".comp").dataset.id;
  b.disabled = true;
  try {
    if (b.dataset.cact === "schedule") { await api(`/api/compilations/${id}/approve`, { method: "POST" }); toast("Scheduled"); }
    if (b.dataset.cact === "now") { await api(`/api/compilations/${id}/approve?now=true`, { method: "POST" }); toast("Uploading"); }
    if (b.dataset.cact === "delete" && confirm("Delete this compilation?")) await api(`/api/compilations/${id}`, { method: "DELETE" });
  } finally { b.disabled = false; compSig = ""; loadComps(); }
});

async function loadClips() {
  loadComps().catch(() => {});
  const qs = new URLSearchParams();
  if (clipFilter) qs.set("status", clipFilter);
  if ($("#clip-score").value) qs.set("min_score", $("#clip-score").value);
  qs.set("sort", $("#clip-sort").value);
  const clips = await api(`/api/clips?${qs}`);
  const sig = JSON.stringify([clips.map((c) => [c.id, c.status, c.stage, c.updated_at]),
                              Object.entries(adjust).map(([k, a]) => [k, a.open, a.busy])]);
  if (sig === clipSig) return;
  clipSig = sig;
  const grid = $("#clips");
  if (!clips.length) {
    grid.innerHTML = $("#clip-score").value || clipFilter
      ? `<p class="muted">No clips match these filters.</p>`
      : `<p class="muted">No clips yet. They appear here when chat explodes, or use "Clip now" / "Process a video file".</p>`;
    return;
  }
  patchList(grid, clips.map((c) => {
    const sc = c.scores || {};
    const hasVideo = c.output_path && !["recording"].includes(c.status);
    const when = c.status === "scheduled" ? `goes live ${stamp(c.publish_at)}` : ago(c.detected_at);
    const a = adjust[c.id];
    const sig = JSON.stringify([c.status, c.stage, c.updated_at, c.error, c.starred, c.comment, c.title, c.tiktok_status, c.thumb_status, c.views, c.title_test,
                                a && a.open ? [a.busy] : 0, capEdit[c.id] ? [capEdit[c.id].busy, Object.keys(capEdit[c.id].fixes || {}).length] : 0]);
    return { key: String(c.id), sig, html: `<div class="card clip" data-id="${c.id}">
      ${hasVideo ? `<video src="/api/clips/${c.id}/video?v=${c.updated_at}" controls preload="metadata" playsinline></video>`
                 : `<div class="novideo">${esc(c.stage || c.status)}…</div>`}
      <h3>${esc(c.title || `Clip #${c.id}`)}</h3>
      <div class="small muted">#${c.id} · ${esc(c.channel)}${c.category ? " · " + esc(c.category) : ""} · ${when}${c.ai_cost ? ` · AI ${money(c.ai_cost)}` : ""}</div>
      ${c.trigger?.source === "twitch_clip" ? `<div class="small"><span class="tag">🎬 Twitch clip · ${c.trigger.views ?? "?"} views</span> ${c.trigger.clip_url ? `<a href="${esc(c.trigger.clip_url)}" target="_blank" rel="noopener">original ↗</a>` : ""}</div>` : ""}
      ${c.title_test ? (([st, nt, ot]) => `<div class="small"><span class="tag">🔁 Title test: ${st === "swapped" ? `trying "${esc(nt)}"` : st === "kept" ? `new title won` : `original title won ("${esc(ot)}")`}</span></div>`)(c.title_test.split("|")) : ""}
      ${c.trigger?.prescore ? `<div class="small"><span class="tag" title="Quick score from chat, voice and audio - no AI">🎯 Pre-score ${c.trigger.prescore.score}${c.trigger.prescore.why?.length ? " · " + esc(c.trigger.prescore.why.join(", ")) : ""}</span></div>` : ""}
      ${c.thumb_status ? `<div class="small"><span class="tag">🖼 Cover: ${c.thumb_status === "set" ? "set on YouTube" : c.thumb_status === "pending" ? "waiting for YouTube to finish processing…" : esc(c.thumb_status)}</span></div>` : ""}
      ${c.tiktok_status ? `<div class="small"><span class="tag tt">📱 TikTok: ${esc(({SEND_TO_USER_INBOX: "in your inbox - open TikTok to post", PUBLISH_COMPLETE: "posted", PROCESSING_UPLOAD: "uploading…", rendering: "preparing clean version…", uploading: "uploading…", queued: "queued…"})[c.tiktok_status] || c.tiktok_status)}</span></div>` : ""}
      <div class="small stamp">${c.made_at ? `🎬 Made ${stamp(c.made_at)}` : "🎬 Not made yet"} <span class="muted">· moment ${stamp(c.detected_at)}</span></div>
      <div style="margin:6px 0"><span class="status ${c.status}">${esc(c.status)}</span>
        ${c.stage ? `<span class="small muted"> ${esc(c.stage)}</span>` : ""}</div>
      ${sc.predicted ? `<div class="scores"><span><b>${sc.overall}</b>/10 predicted</span><span>not edited</span></div>
        <div class="small muted">${esc(sc.summary)}</div>` : sc.overall != null ? `<div class="scores"><span><b>${sc.overall}</b>/10</span><span>hook ${sc.hook}</span><span>retention ${sc.retention}</span><span>share ${sc.shareability}</span><span>cut ${sc.cut_quality}</span></div>
        <div class="small muted">${esc(sc.summary)}</div>` : ""}
      ${c.error ? `<div class="err">${esc(c.error)}</div>` : ""}
      ${["ready", "draft", "scheduled"].includes(c.status) ? `<div class="small comment-line">💬 ${c.comment ? esc(c.comment) : `<span class="muted">no comment - uses your fallback</span>`}
        <button class="ghost tiny" data-act="comment" title="Edit the comment posted under this Short">edit</button></div>` : ""}
      ${c.fixes?.length ? `<details><summary>critic history (${c.fixes.length})</summary><div class="small">${c.fixes.map((f) =>
          `<div>#${f.attempt}: ${f.score ?? "-"} ${esc((f.fixes || []).join("; "))} ${esc((f.quality_gate || []).join("; "))}</div>`).join("")}</div></details>` : ""}
      ${c.youtube_id ? `<div class="small"><a href="https://youtube.com/shorts/${c.youtube_id}" target="_blank" rel="noopener">YouTube ↗</a>
        ${c.views != null ? ` · ${c.views.toLocaleString()} views` : ""}${c.retention != null ? ` · ${c.retention}% viewed` : ""}</div>` : ""}
      ${Array.isArray(c.retention_curve) && c.retention_curve.length > 10 ? dropChart(c.retention_curve) : ""}
      <div class="actions" style="margin-top:8px">
        ${["ready", "draft"].includes(c.status) ? `<button class="ghost star ${c.starred ? "on" : ""}" data-act="star" title="Star = upload first">${c.starred ? "★" : "☆"}</button>` : ""}
        ${c.status === "ready" ? `<button data-act="draft">Save to Drafts</button>` : ""}
        ${c.status === "draft" ? `<button class="primary" data-act="approve">🗓 Schedule</button><button data-act="approve-now">🚀 Try to post now</button><button class="ghost" data-act="undraft">Back to Ready</button>` : ""}
        ${c.status === "ready" ? `<button class="primary" data-act="approve">🗓 Schedule</button><button data-act="approve-now">Post now</button><button class="ghost" data-act="edit">Edit title</button><button class="ghost danger" data-act="reject">Reject</button>` : ""}
        ${hasVideo && !["scheduled", "published"].includes(c.status) ? `<button class="ghost" data-act="adjust">✂ Adjust timing</button><button class="ghost" data-act="captions">✏️ Edit captions</button>` : ""}
        ${hasVideo && ["ready", "draft", "scheduled", "published"].includes(c.status) ? `<button class="ghost" data-act="tiktok">📱 ${c.tiktok_publish_id ? "Send to TikTok again" : "Send to TikTok"}</button>` : ""}
        ${c.tiktok_status ? `<button class="ghost" data-act="ttcaption">Copy TikTok caption</button>` : ""}
        ${hasVideo ? `<a href="/api/clips/${c.id}/cover?fresh=1" target="_blank" rel="noopener"><button class="ghost">🖼 Cover</button></a>` : ""}
        ${c.youtube_id ? `<button class="ghost" data-act="setcover">🖼 Set cover on YouTube</button>` : ""}
        ${hasVideo ? `<a href="/api/clips/${c.id}/video" download><button class="ghost">Download</button></a>` : ""}
        ${["failed", "rejected"].includes(c.status) ? `<button class="ghost" data-act="retry">Retry</button><button data-act="force" title="${hasVideo ? "Move to Ready anyway" : "Re-edit and skip the critic's veto"}">Force through</button>` : ""}
        <button class="ghost danger" data-act="delete">Delete</button>
      </div>${adjustPanel(c.id)}${capPanel(c.id)}</div>` };
  }));
  initTimelines();
}

// ---- per-clip caption editing (fix spelling, re-render, no AI) ----
const capEdit = {}; // clipId -> {open, groups:[{id,text,orig}], hook, origHook, fixes, remember, busy}
function capPanel(id) {
  const s = capEdit[id];
  if (!s || !s.open) return "";
  const changed = s.hook !== s.origHook || s.groups.some((g) => g.text !== g.orig);
  const fixes = Object.entries(s.fixes || {});
  return `<div class="adjust capedit">
    <div class="small muted">Fix any caption line, then re-render. Timing stays the same. Clear a line to drop it.</div>
    <label class="small">Hook (top text)<input class="cap-in" data-cap="hook" value="${esc(s.hook)}" maxlength="80"></label>
    <div class="cap-lines">${s.groups.map((g, i) => `<input class="cap-in${g.text !== g.orig ? " edited" : ""}" data-cap="${i}" value="${esc(g.text)}" autocapitalize="off" spellcheck="true">`).join("")}</div>
    <label class="small cap-remember"><input type="checkbox" data-cap="remember" ${s.remember ? "checked" : ""}> Remember word fixes for future clips (e.g. streamer names)</label>
    ${fixes.length ? `<div class="small muted">Remembered: ${fixes.map(([k, v]) => `<span class="tag">${esc(k)} → ${esc(v)} <button class="ghost tiny" data-act="capforget" data-word="${esc(k)}" title="Forget">×</button></span>`).join(" ")}</div>` : ""}
    <div class="adj-foot">
      <button class="ghost" data-act="capclose">Cancel</button>
      <button class="primary" data-act="capsave" ${changed && !s.busy ? "" : "disabled"}>${s.busy ? "Re-rendering…" : "Save & re-render (no AI credits)"}</button></div>
  </div>`;
}
async function toggleCaptions(id) {
  if (capEdit[id]?.open) { delete capEdit[id]; clipSig = ""; return loadClips(); }
  const r = await api(`/api/clips/${id}/captions`);
  capEdit[id] = { open: true, groups: r.groups.map((g) => ({ ...g, orig: g.text })), hook: r.hook, origHook: r.hook,
                  fixes: r.fixes, remember: true };
  clipSig = ""; loadClips();
}
async function captionAction(id, b) {
  const s = capEdit[id];
  if (b.dataset.act === "capclose") { delete capEdit[id]; clipSig = ""; return loadClips(); }
  if (b.dataset.act === "capforget") {
    const r = await api(`/api/caption-fixes/${encodeURIComponent(b.dataset.word)}`, { method: "DELETE" });
    if (s) s.fixes = r.fixes;
    toast("Forgotten"); clipSig = ""; return loadClips();
  }
  if (b.dataset.act === "capsave" && s) {
    s.busy = true; clipSig = ""; loadClips();
    try {
      const r = await api(`/api/clips/${id}/captions`, { method: "POST", body: {
        groups: s.groups.filter((g) => g.text !== g.orig).map((g) => ({ id: g.id, text: g.text })),
        hook: s.hook, remember: s.remember } });
      const n = Object.keys(r.learned || {}).length;
      toast(r.changed || s.hook !== s.origHook ? `Re-rendering with your captions${n ? ` - remembered ${n} fix${n > 1 ? "es" : ""} for future clips` : ""}` : "Nothing changed");
      delete capEdit[id];
    } catch { s.busy = false; }
    clipSig = ""; loadClips();
  }
}
$("#clips").addEventListener("input", (e) => {  // keep typed text safe if the card refreshes
  const el = e.target.closest("[data-cap]"); if (!el) return;
  const s = capEdit[el.closest(".clip").dataset.id]; if (!s) return;
  const k = el.dataset.cap;
  if (k === "hook") s.hook = el.value;
  else if (k === "remember") s.remember = el.checked;
  else s.groups[+k].text = el.value;
  el.classList.toggle("edited", k !== "hook" && k !== "remember" && s.groups[+k].text !== s.groups[+k].orig);
  const save = el.closest(".capedit").querySelector('[data-act="capsave"]');
  if (save && !s.busy) save.disabled = !(s.hook !== s.origHook || s.groups.some((g) => g.text !== g.orig));
});
$("#clips").addEventListener("change", (e) => {
  const el = e.target.closest('[data-cap="remember"]'); if (!el) return;
  const s = capEdit[el.closest(".clip").dataset.id]; if (s) s.remember = el.checked;
});

// ---- per-clip timing: a timeline with in/out brackets (re-render only, no AI) ----
const adjust = {}; // clipId -> {open, start, end, dur, orig: {start, end}, busy}
const sec = (v) => `${v.toFixed(1)}s`;
function adjustPanel(id) {
  const a = adjust[id];
  if (!a || !a.open) return "";
  const nudge = (which) => [-0.5, -0.1, 0.1, 0.5].map((d) =>
    `<button class="ghost nb" data-act="nudge" data-which="${which}" data-d="${d}">${d > 0 ? "+" : "−"}${Math.abs(d)}</button>`).join("");
  return `<div class="adjust tl" data-tl="${id}">
    <video class="tl-video" src="/api/clips/${id}/source" preload="metadata" playsinline></video>
    <div class="tl-track">
      <img class="tl-strip" src="/api/clips/${id}/filmstrip" alt="" draggable="false">
      <canvas class="tl-loud"></canvas>
      <div class="tl-shade tl-shade-l"></div><div class="tl-shade tl-shade-r"></div>
      <div class="tl-marks"></div>
      <div class="tl-sel"><div class="tl-h tl-in" title="Drag the start"></div><div class="tl-h tl-out" title="Drag the end"></div></div>
      <div class="tl-head"></div>
    </div>
    <div class="tl-info"><span>IN <b class="tl-vin"></b></span><span class="tl-len"></span><span>OUT <b class="tl-vout"></b></span></div>
    <div class="tl-ctl">
      <button data-act="tlplay">▶ Play cut</button>
      <button class="ghost" data-act="tlsetin" title="Set the start at the playhead (I)">[ Set IN</button>
      <button class="ghost" data-act="tlsetout" title="Set the end at the playhead (O)">Set OUT ]</button>
    </div>
    <div class="tl-ctl">
      <button class="ghost" data-act="tlsplit" title="Cut the clip at the playhead (S)">✂ Split here</button>
      <button class="ghost" data-act="tlpart" title="Skip or keep the part under the playhead (X)">🗑 Remove this part</button>
    </div>
    <div class="tl-fine"><span class="small muted">Fine-tune IN</span><div class="nbs">${nudge("start")}</div></div>
    <div class="tl-fine"><span class="small muted">Fine-tune OUT</span><div class="nbs">${nudge("end")}</div></div>
    <div class="adj-foot"><span class="muted small">Drag the yellow brackets · tap the strip to look around · ✂ Split, then remove a part to skip it (captions follow) · the bar shows loudness, so fights stand out</span>
      <button class="ghost" data-act="reset">Undo</button>
      <button class="primary" data-act="recut" ${a.busy ? "disabled" : ""}>${a.busy ? "Re-rendering…" : "Re-render (no AI credits)"}</button></div>
  </div>`;
}

// parts = the pieces between IN, your splits and OUT; removed parts are skipped
function tlParts(a) {
  const b = [a.start, ...a.splits.filter((s) => s > a.start + 0.05 && s < a.end - 0.05), a.end];
  return b.slice(1).map((e, i) => {
    const s = b[i], mid = (s + e) / 2;
    return { s, e, removed: a.removed.some(([x, y]) => mid > x && mid < y) };
  });
}
const tlKept = (a) => tlParts(a).filter((p) => !p.removed);
function tlPartAt(a, t) { return tlParts(a).find((p) => t >= p.s && t < p.e); }
function tlButtons(id) {
  const a = adjust[id], el = document.querySelector(`[data-tl="${id}"]`);
  if (!a || !el) return;
  const t = el.querySelector(".tl-video").currentTime;
  const onSplit = a.splits.find((s) => Math.abs(s - t) < 0.25);
  el.querySelector('[data-act="tlsplit"]').textContent = onSplit !== undefined ? "⨯ Remove split" : "✂ Split here";
  const part = tlPartAt(a, t), parts = tlParts(a);
  const pb = el.querySelector('[data-act="tlpart"]');
  pb.disabled = !part || parts.length < 2;
  pb.textContent = part && part.removed ? "↩ Keep this part" : "🗑 Remove this part";
}

function tlUpdate(id) {
  const a = adjust[id], el = document.querySelector(`[data-tl="${id}"]`);
  if (!a || !el) return;
  const pct = (t) => `${(100 * t / a.dur).toFixed(3)}%`;
  el.querySelector(".tl-sel").style.left = pct(a.start);
  el.querySelector(".tl-sel").style.width = pct(a.end - a.start);
  el.querySelector(".tl-shade-l").style.width = pct(a.start);
  el.querySelector(".tl-shade-r").style.left = pct(a.end);
  el.querySelector(".tl-vin").textContent = sec(a.start);
  el.querySelector(".tl-vout").textContent = sec(a.end);
  const kept = tlKept(a), cut = tlParts(a).length - kept.length;
  el.querySelector(".tl-len").textContent = `length ${sec(kept.reduce((n, p) => n + p.e - p.s, 0))}${cut ? ` · ${cut} part${cut > 1 ? "s" : ""} cut` : ""}`;
  el.querySelector(".tl-marks").innerHTML = tlParts(a).map((p) => p.removed
      ? `<div class="tl-removed" style="left:${pct(p.s)};width:${pct(p.e - p.s)}"></div>` : "").join("")
    + a.splits.filter((s) => s > a.start && s < a.end).map((s) => `<div class="tl-split" style="left:${pct(s)}"></div>`).join("");
  const sig = (x) => JSON.stringify([x.start, x.end, tlKept(x).map((p) => [p.s, p.e])]);
  const changed = sig(a) !== a.origSig;
  const recut = el.querySelector('[data-act="recut"]');
  if (recut && !a.busy) recut.disabled = !changed;
  el.querySelector('[data-act="reset"]').hidden = !changed;
  tlButtons(id);
}
function tlHead(id) {
  const a = adjust[id], el = document.querySelector(`[data-tl="${id}"]`);
  if (!a || !el) return;
  el.querySelector(".tl-head").style.left = `${(100 * el.querySelector(".tl-video").currentTime / a.dur).toFixed(3)}%`;
  tlButtons(id);
}
function tlSet(id, which, t) {
  const a = adjust[id];
  t = Math.round(t * 10) / 10;
  if (which === "start") a.start = Math.min(Math.max(0, t), a.end - 2);
  else a.end = Math.max(Math.min(a.dur, t), a.start + 2);
  tlUpdate(id);
}
async function tlLoudness(id, el) {
  try {
    const { per_sec: v } = await api(`/api/clips/${id}/loudness`);
    const c = el.querySelector(".tl-loud"), w = c.clientWidth, h = c.clientHeight, dpr = window.devicePixelRatio || 1;
    c.width = w * dpr; c.height = h * dpr;
    const g = c.getContext("2d");
    g.scale(dpr, dpr);
    const bw = w / v.length;
    v.forEach((x, i) => {
      g.fillStyle = x > 0.75 ? "#ff5a4e" : x > 0.5 ? "#ffb020" : "rgba(255,255,255,.55)";
      g.fillRect(i * bw, h - x * h, Math.max(1, bw - 0.5), x * h);
    });
  } catch {}
}
function initTimelines() {
  document.querySelectorAll("[data-tl]").forEach((el) => {
    if (el.dataset.ready) return;
    el.dataset.ready = "1";
    const id = +el.dataset.tl, a = adjust[id], v = el.querySelector(".tl-video"), track = el.querySelector(".tl-track");
    tlUpdate(id); tlLoudness(id, el);
    v.addEventListener("loadedmetadata", () => { v.currentTime = a.start; tlHead(id); });
    v.addEventListener("timeupdate", () => tlHead(id));
    const watch = () => {
      if (!a.playingCut || v.paused) return;
      const t = v.currentTime, part = tlPartAt(a, t);
      if (t >= a.end) { v.pause(); a.playingCut = false; v.currentTime = a.end; }
      else if (part && part.removed) {
        const next = tlParts(a).find((p) => p.s >= part.e && !p.removed);
        if (next) v.currentTime = next.s; else { v.pause(); a.playingCut = false; }
      }
      tlHead(id);
      requestAnimationFrame(watch);
    };
    v.addEventListener("play", () => requestAnimationFrame(watch));
    const tAt = (x) => { const r = track.getBoundingClientRect(); return Math.min(a.dur, Math.max(0, (x - r.left) / r.width * a.dur)); };
    let drag = null;
    track.addEventListener("pointerdown", (e) => {
      const h = e.target.closest(".tl-h");
      drag = h ? (h.classList.contains("tl-in") ? "start" : "end") : "seek";
      track.setPointerCapture(e.pointerId);
      e.preventDefault();
      v.pause(); a.playingCut = false;
      move(e);
    });
    const move = (e) => {
      if (!drag) return;
      const t = tAt(e.clientX);
      if (drag !== "seek") { tlSet(id, drag, t); v.currentTime = drag === "start" ? a.start : a.end; }
      else v.currentTime = t;
      tlHead(id);
    };
    track.addEventListener("pointermove", move);
    const up = () => { drag = null; };
    track.addEventListener("pointerup", up);
    track.addEventListener("pointercancel", up);
  });
}
async function toggleAdjust(id) {
  if (adjust[id]?.open) { delete adjust[id]; clipSig = ""; return loadClips(); }
  const t = await api(`/api/clips/${id}/timing`);
  const cuts = t.cuts || [];
  const splits = [], removed = [];
  cuts.forEach((c, i) => {
    if (!i) return;
    const prev = cuts[i - 1][1];
    splits.push(prev);
    if (c[0] - prev > 0.01) { splits.push(c[0]); removed.push([prev, c[0]]); }
  });
  adjust[id] = { open: true, start: t.start, end: t.end, dur: t.source_duration, splits, removed,
                 orig: { start: t.start, end: t.end, splits: [...splits], removed: removed.map((r) => [...r]) } };
  adjust[id].origSig = JSON.stringify([t.start, t.end, tlKept(adjust[id]).map((p) => [p.s, p.e])]);
  clipSig = ""; await loadClips();
}
async function adjustAction(id, b) {
  const a = adjust[id];
  if (!a) return;
  const el = document.querySelector(`[data-tl="${id}"]`), v = el && el.querySelector(".tl-video");
  const act = b.dataset.act;
  if (act === "nudge") {
    const which = b.dataset.which;
    tlSet(id, which, (which === "start" ? a.start : a.end) + +b.dataset.d);
    if (v) { v.pause(); v.currentTime = which === "start" ? a.start : a.end; }
  } else if (act === "tlsetin" || act === "tlsetout") {
    if (v) tlSet(id, act === "tlsetin" ? "start" : "end", v.currentTime);
  } else if (act === "tlplay") {
    if (!v) return;
    if (!v.paused && a.playingCut) { v.pause(); a.playingCut = false; return; }
    v.currentTime = a.start; a.playingCut = true; v.play().catch(() => {});
  } else if (act === "tlsplit") {
    if (!v) return;
    const t = Math.round(v.currentTime * 10) / 10, near = a.splits.findIndex((s) => Math.abs(s - v.currentTime) < 0.25);
    if (near >= 0) {  // remove the split: the two parts merge (a removed part next to it comes back)
      const s = a.splits[near];
      a.splits.splice(near, 1);
      a.removed = a.removed.filter(([x, y]) => !(Math.abs(x - s) < 0.01 || Math.abs(y - s) < 0.01));
    } else if (t > a.start + 0.3 && t < a.end - 0.3) {
      a.splits.push(t); a.splits.sort((x, y) => x - y);
      a.removed = a.removed.flatMap(([x, y]) => (t > x && t < y ? [[x, t], [t, y]] : [[x, y]]));
    } else toast("Move the playhead inside your clip to split it");
    tlUpdate(id);
  } else if (act === "tlpart") {
    if (!v) return;
    const part = tlPartAt(a, v.currentTime);
    if (!part) return;
    if (part.removed) a.removed = a.removed.filter(([x, y]) => !((part.s + part.e) / 2 > x && (part.s + part.e) / 2 < y));
    else if (tlKept(a).length <= 1) return toast("Keep at least one part");
    else a.removed.push([part.s, part.e]);
    tlUpdate(id);
  } else if (act === "reset") {
    a.start = a.orig.start; a.end = a.orig.end;
    a.splits = [...a.orig.splits]; a.removed = a.orig.removed.map((r) => [...r]);
    tlUpdate(id);
    if (v) v.currentTime = a.start;
  } else if (act === "recut") {
    a.busy = true; clipSig = ""; loadClips();
    try {
      const kept = tlKept(a).map((p) => [p.s, p.e]);
      await api(`/api/clips/${id}/recut`, { method: "POST", body: { start: a.start, end: a.end, keep: kept.length > 1 || tlParts(a).length > 1 ? kept : null } });
      toast("Re-rendering with your timing - the card updates when it's done");
      delete adjust[id];
    } catch { a.busy = false; }
    clipSig = ""; return loadClips();
  }
}
// Premiere-style keys on a computer: I / O set the in/out at the playhead, space plays the cut
document.addEventListener("keydown", (e) => {
  if (e.target.closest("input, textarea, select") || e.metaKey || e.ctrlKey) return;
  const el = document.querySelector("[data-tl]"); if (!el) return;
  const id = +el.dataset.tl, map = { i: "tlsetin", o: "tlsetout", " ": "tlplay", s: "tlsplit", x: "tlpart" };
  const act = map[e.key.toLowerCase()]; if (!act) return;
  e.preventDefault();
  adjustAction(id, { dataset: { act } });
});

$("#clips").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act]"); if (!b) return;
  const id = b.closest(".clip").dataset.id;
  const act = b.dataset.act;
  if (act === "adjust") { await toggleAdjust(+id); return; }
  if (act === "captions") { await toggleCaptions(+id); return; }
  if (["capsave", "capclose", "capforget"].includes(act)) { await captionAction(+id, b); return; }
  if (act === "approve") { openSchedule(+id, b); return; }
  if (["nudge", "recut", "reset", "tlplay", "tlsetin", "tlsetout", "tlsplit", "tlpart"].includes(act)) { await adjustAction(+id, b); return; }
  b.disabled = true;
  try {
    if (act === "draft") { await api(`/api/clips/${id}/draft`, { method: "POST" }); toast("Saved to Drafts"); }
    if (act === "tiktok") { await api(`/api/clips/${id}/tiktok`, { method: "POST" }); toast("Sending a clean version to your TikTok inbox…"); }
    if (act === "setcover") { await api(`/api/clips/${id}/cover`, { method: "POST" }); toast("Making the cover - it's set on YouTube in a minute or two"); }
    if (act === "ttcaption") {
      const { caption } = await api(`/api/clips/${id}/tiktok-caption`);
      try { await navigator.clipboard.writeText(caption); toast("Caption copied - paste it in TikTok"); }
      catch { window.prompt("Copy this caption for TikTok:", caption); }
    }
    if (act === "undraft") await api(`/api/clips/${id}/undraft`, { method: "POST" });
    if (act === "star") await api(`/api/clips/${id}/star`, { method: "POST", body: { starred: !b.classList.contains("on") } });
    if (act === "approve-now") {
      const r = await api(`/api/clips/${id}/approve?now=true`, { method: "POST" });
      if (r.drafted) toast("YouTube's upload limit is reached - saved to Drafts, it'll upload automatically");
    }
    if (act === "reject") await api(`/api/clips/${id}/reject`, { method: "POST" });
    if (act === "retry") await api(`/api/clips/${id}/retry`, { method: "POST" });
    if (act === "force") {
      const r = await api(`/api/clips/${id}/force`, { method: "POST" });
      toast(r.rerendered ? "Re-editing without the critic's veto…" : "Moved to Ready - schedule or post it when you like");
    }
    if (act === "delete" && confirm("Delete this clip and its files?")) await api(`/api/clips/${id}`, { method: "DELETE" });
    if (act === "comment") {
      const c = await api(`/api/clips/${id}`);
      const comment = prompt("Comment posted under the Short when it goes live (blank = use the fallback)", c.comment || "");
      if (comment !== null) await api(`/api/clips/${id}`, { method: "PATCH", body: { comment: comment.trim() } });
    }
    if (act === "edit") {
      const c = await api(`/api/clips/${id}`);
      const title = prompt("Title", c.title || "");
      if (title !== null) await api(`/api/clips/${id}`, { method: "PATCH", body: { title } });
    }
  } finally { b.disabled = false; clipSig = ""; loadClips(); loadStatus(); }
});

// ---------------- rules + sources ----------------
const shiftText = (v, which) => {
  if (!v) return "no change";
  if (which === "start") return v < 0 ? `${Math.abs(v)}s earlier` : `${v}s later`;
  return v > 0 ? `${v}s later` : `${Math.abs(v)}s earlier`;
};
async function loadTiming() {
  const t = await api("/api/timing-learning");
  const row = (name, x) => `<tr><td>${esc(name)}</td><td>${shiftText(x.start, "start")}</td><td>${shiftText(x.end, "end")}</td>
    <td class="muted">${x.adjusted} adjusted / ${x.samples} clips${x.source === "all" && name !== "All streamers" ? " (using all-streamer data)" : ""}</td></tr>`;
  const need = t.min_adjusted - t.all.adjusted;
  $("#timing-learning").innerHTML = (!t.enabled ? `<p class="err">Timing learning is off in Settings.</p>` : "")
    + (t.all.source === "none" ? `<p class="muted">Not enough data yet: adjust ${need > 0 ? need : t.min_adjusted} more clip${need === 1 ? "" : "s"} to start learning.</p>` : "")
    + `<table><tr><th></th><th>Start</th><th>End</th><th>Based on</th></tr>${row("All streamers", t.all)}`
    + Object.entries(t.streamers).map(([c, x]) => row(c, x)).join("") + `</table>`;
}
$("#timing-reset").addEventListener("click", async () => {
  if (!confirm("Forget everything learned from your timing adjustments?")) return;
  await api("/api/timing-learning", { method: "DELETE" });
  toast("Timing learning reset"); loadTiming();
});

async function loadDecisions() {
  const d = await api("/api/decisions");
  const c = d.counts_30d;
  $("#decisions").innerHTML = `<p class="small">Last 30 days: ${c.approve || 0} approved · ${c.reject || 0} rejected ·
      ${c.force || 0} forced through · ${c.retitle || 0} retitled. <span class="muted">${d.waiting} new decision${d.waiting === 1 ? "" : "s"}
      waiting (rules are drawn every ${d.batch}).</span></p>`
    + (d.suggestion ? `<p class="suggest">💡 ${esc(d.suggestion.text)} <button class="ghost" id="apply-score" data-v="${d.suggestion.suggested}">Apply</button></p>` : "");
}
$("#decisions").addEventListener("click", async (e) => {
  if (e.target.id !== "apply-score") return;
  await api("/api/settings", { method: "PUT", body: { min_score: +e.target.dataset.v } });
  toast(`Min critic score set to ${e.target.dataset.v}`); loadDecisions();
});

async function loadRules() {
  loadTiming().catch(() => {});
  loadDecisions().catch(() => {});
  const rules = await api("/api/rules");
  $("#rules").innerHTML = rules.map((r) => `<li class="${r.active ? "" : "off"}" data-id="${r.id}">
      <input type="checkbox" ${r.active ? "checked" : ""}/> <span class="t">${esc(r.text)}</span>
      <span class="tag">${esc(r.source)}</span><button class="ghost danger small" data-del>✕</button></li>`).join("");
  const st = await api("/api/status");
  $("#sources").innerHTML = `<tr><th>Streamer</th><th>Spikes</th><th>Passed</th><th>Published</th><th>Avg views</th><th>Avg % viewed</th></tr>` +
    st.streamers.map((s) => { const x = s.stats || {}; return `<tr><td>${esc(s.channel)}</td><td>${x.clips || 0}</td><td>${x.passed || 0}</td><td>${x.published || 0}</td><td>${x.avg_views ?? "-"}</td><td>${x.avg_retention ?? "-"}</td></tr>`; }).join("");
}
$("#rules").addEventListener("change", async (e) => {
  const li = e.target.closest("li");
  await api(`/api/rules/${li.dataset.id}`, { method: "PATCH", body: { active: e.target.checked } });
  loadRules();
});
$("#rules").addEventListener("click", async (e) => {
  if (!e.target.matches("[data-del]")) return;
  await api(`/api/rules/${e.target.closest("li").dataset.id}`, { method: "DELETE" });
  loadRules();
});
$("#rule-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/rules", { method: "POST", body: { text: new FormData(e.target).get("text") } });
  e.target.reset(); loadRules();
});
$("#learn-now").addEventListener("click", async (e) => {
  e.target.disabled = true;
  try { await api("/api/learn-now", { method: "POST" }); toast("Done"); } finally { e.target.disabled = false; loadRules(); }
});

// ---------------- activity ----------------
async function loadEvents() {
  const ev = await api("/api/events");
  $("#events").innerHTML = ev.map((e) => `<li class="${e.level}">${fmtTime(e.ts, { hour: "numeric", minute: "2-digit", second: "2-digit" })} ${e.channel ? `<b>#${esc(e.channel)}</b> ` : ""}${esc(e.message)}</li>`).join("");
}

// ---------------- schedule ----------------
let lastPause = null;
const sched = { pause: [], work: [] };
const parseSpec = (spec) => (spec || "").split(",").map((p) => p.trim()).filter(Boolean).map((p) => {
  const [a, b] = p.split("-").map((t) => t.trim().split(":").map(Number));
  return { s: ((a[0] * 60 + (a[1] || 0)) % 1440), e: ((b[0] * 60 + (b[1] || 0)) % 1440) };
});
const toSpec = (list) => list.map(({ s, e }) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}-${String(Math.floor(e / 60)).padStart(2, "0")}:${String(e % 60).padStart(2, "0")}`).join(", ");
const label12 = (m) => { const h = Math.floor(m / 60) % 24, mm = m % 60; return `${h % 12 || 12}${mm ? ":" + String(mm).padStart(2, "0") : ""} ${h < 12 ? "AM" : "PM"}`; };

function timePicker(which, idx, end, m) {
  const h24 = Math.floor(m / 60), mm = m % 60, h12 = h24 % 12 || 12, pm = h24 >= 12;
  const mins = [0, 15, 30, 45]; if (!mins.includes(mm)) mins.push(mm); mins.sort((a, b) => a - b);
  const d = `data-w="${which}" data-i="${idx}" data-end="${end ? 1 : 0}"`;
  return `<span class="tp">
    <select ${d} data-part="h" aria-label="hour">${Array.from({ length: 12 }, (_, k) => k + 1).map((h) => `<option ${h === h12 ? "selected" : ""}>${h}</option>`).join("")}</select>
    <select ${d} data-part="m" aria-label="minutes">${mins.map((x) => `<option value="${x}" ${x === mm ? "selected" : ""}>:${String(x).padStart(2, "0")}</option>`).join("")}</select>
    <select ${d} data-part="ap" aria-label="AM or PM"><option ${!pm ? "selected" : ""}>AM</option><option ${pm ? "selected" : ""}>PM</option></select></span>`;
}

function renderRanges(which) {
  const box = $(which === "pause" ? "#pause-ranges" : "#work-ranges");
  const list = sched[which];
  if (!list.length) {
    box.innerHTML = `<div class="muted small">${which === "pause" ? "No pauses - it runs all day." : "No limits - it edits any time."}</div>`;
    return;
  }
  box.innerHTML = list.map((r, i) => {
    const len = ((r.e - r.s + 1440) % 1440) || 1440;
    const note = r.s === r.e ? "all day" : `${Math.floor(len / 60)}h${len % 60 ? " " + (len % 60) + "m" : ""}${r.e < r.s ? " · overnight" : ""}`;
    return `<div class="range">${timePicker(which, i, false, r.s)}<span class="to">to</span>${timePicker(which, i, true, r.e)}
      <span class="note">${note}</span><button class="ghost danger del" data-del="${which}" data-i="${i}" aria-label="Remove">✕</button></div>`;
  }).join("");
}

function renderTimeline() {
  const tl = $("#timeline");
  const pct = (m) => `${(m / 1440) * 100}%`;
  const blocks = (list, cls) => list.flatMap(({ s, e }) => (s === e ? [[0, 1440]] : e > s ? [[s, e]] : [[s, 1440], [0, e]]))
    .map(([a, b]) => `<div class="blk ${cls}" style="left:${pct(a)};width:${pct(b - a)}"></div>`).join("");
  // editing allowed everywhere when no editing hours are set; otherwise only inside them (rest = recording only)
  const base = sched.work.length ? `<div class="blk rec" style="left:0;width:100%"></div>${blocks(sched.work, "edit")}`
                                 : `<div class="blk edit" style="left:0;width:100%"></div>`;
  const ticks = [0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) => `<div class="tickline" style="left:${pct(h * 60)}"></div>
    <div class="tick" style="left:${pct(h * 60)}">${h % 24 === 0 ? "12a" : h === 12 ? "12p" : h < 12 ? h + "a" : (h - 12) + "p"}</div>`).join("");
  let now = "";
  try {
    const parts = new Intl.DateTimeFormat("en-US", { timeZone: TZ, hour: "numeric", minute: "numeric", hour12: false }).formatToParts(new Date());
    const m = (+parts.find((p) => p.type === "hour").value % 24) * 60 + +parts.find((p) => p.type === "minute").value;
    now = `<div class="now" style="left:${pct(m)}"><span>now</span></div>`;
  } catch {}
  tl.innerHTML = base + blocks(sched.pause, "pause") + ticks + now;
}

function renderSchedNow() {
  if (!lastPause) return;
  $("#sched-now").textContent = `It's ${lastPause.now_label} ${lastPause.tz_label} now · ${lastPause.reason}`;
  renderTimeline();
}

function renderSchedule() { renderRanges("pause"); renderRanges("work"); renderTimeline(); renderSchedNow(); }

let schedTimer = null;
function saveSchedule() {
  renderSchedule();
  $("#sched-saved").textContent = "Saving…";
  clearTimeout(schedTimer);
  schedTimer = setTimeout(async () => {
    try {
      await api("/api/settings", { method: "PUT", body: { pause_hours: toSpec(sched.pause), work_hours: toSpec(sched.work), timezone: $("#sched-tz").value } });
      $("#sched-saved").textContent = "Saved ✓";
      loadStatus();
    } catch { $("#sched-saved").textContent = "Not saved"; }
  }, 500);
}

async function loadPostingTimes() {
  const p = await api("/api/posting-times");
  const hrs = Object.entries(p.by_hour || {});
  const max = Math.max(0.01, ...hrs.map(([, v]) => v));
  $("#post-times").innerHTML = `<p><b>${p.labels.join(" · ")} ${p.tz_label}</b>
      <span class="muted small"> - ${p.learned ? `learned from ${p.clips} published clips` : `starting guess; it learns after ${p.needed} published clips (${p.clips} so far)`}${p.enabled ? "" : " · smart posting is OFF in Settings"}</span></p>`
    + (hrs.length ? `<div class="hourbars">${hrs.map(([h, v]) => `<div title="${v * 100 | 0}% percentile"><i style="height:${(v / max) * 100}%"></i><span>${label12(h * 60).replace(":00", "").replace(" ", "")}</span></div>`).join("")}</div>` : "");
}

async function loadSchedule() {
  loadPostingTimes().catch(() => {});
  const s = await api("/api/settings");
  sched.pause = parseSpec(s.pause_hours);
  sched.work = parseSpec(s.work_hours);
  $("#sched-tz").value = s.timezone || "America/New_York";
  $("#sched-saved").textContent = "";
  renderSchedule();
}

$("#tab-schedule").addEventListener("change", (e) => {
  const t = e.target;
  if (t.id === "sched-tz") { TZ = t.value; saveSchedule(); return; }
  if (!t.dataset.w) return;
  const r = sched[t.dataset.w][+t.dataset.i];
  const key = t.dataset.end === "1" ? "e" : "s";
  const picker = t.closest(".tp");
  const h = +picker.querySelector('[data-part="h"]').value % 12;
  const m = +picker.querySelector('[data-part="m"]').value;
  const pm = picker.querySelector('[data-part="ap"]').value === "PM";
  r[key] = (h + (pm ? 12 : 0)) * 60 + m;
  saveSchedule();
});
$("#tab-schedule").addEventListener("click", (e) => {
  const add = e.target.closest("[data-add]"), del = e.target.closest("[data-del]"), pre = e.target.closest("[data-preset]");
  if (add) { sched[add.dataset.add].push(add.dataset.add === "pause" ? { s: 1380, e: 420 } : { s: 0, e: 480 }); saveSchedule(); }
  if (del) { sched[del.dataset.del].splice(+del.dataset.i, 1); saveSchedule(); }
  if (pre) {
    const r = { s: +pre.dataset.s, e: +pre.dataset.e };
    if (!sched[pre.dataset.preset].some((x) => x.s === r.s && x.e === r.e)) { sched[pre.dataset.preset].push(r); saveSchedule(); }
  }
});

// ---------------- settings ----------------
const SETTINGS_HELP = {
  spike_multiplier: ["Spike multiplier", "Chat rate must be this many times its normal rate"],
  spike_min_messages: ["Min messages in window", "Ignore spikes in tiny chats"],
  spike_window_sec: ["Spike window (sec)", ""],
  keyword_burst: ["Keyword burst", "This many LMAO/KEKW/??? hits in the window also counts"],
  spike_keywords: ["Spike keywords", "Comma separated, case-insensitive"],
  cooldown_sec: ["Cooldown per streamer (sec)", ""],
  buffer_minutes: ["Rolling buffer (minutes)", "How much of each live stream is kept on disk"],
  post_spike_sec: ["Record after spike (sec)", "Captures the aftermath / reaction"],
  min_clip_sec: ["Min clip length (sec)", ""],
  lead_in_sec: ["Extra time before each cut (sec)", "Raise if clips start too late"],
  channel_handle: ["Branding · channel handle", "Shown in the watermark and end card"],
  watermark: ["Branding · watermark", "Small logo + handle in the corner of every clip"],
  watermark_position: ["Branding · watermark position", "top-left, top-right, bottom-left or bottom-right"],
  caption_color: ["Branding · caption colour", "Hex colour, e.g. #FFFFFF"],
  caption_highlight: ["Branding · highlighted word colour", "Hex colour, e.g. #FFF000"],
  caption_emphasis: ["Branding · key word colour", "Hex colour for the words the AI picks to stand out (names, NO WAY, numbers), e.g. #3DFF6E"],
  caption_pop: ["Branding · word pop", "The word being spoken briefly pops bigger"],
  prescore_mode: ["Pre-score", "A quick 0-10 score for every moment from chat, voice and audio, before any AI. watch = only show it on clips · filter = skip moments under the minimum without spending AI credits · off"],
  prescore_min: ["Pre-score · minimum (filter mode)", "Moments scoring under this are skipped before any AI. Start low (2-3)."],
  weekly_report: ["Weekly report", "Every week: posts, views, top clips, AI spend and how each streamer does, sent to Discord/Slack. No AI credits."],
  weekly_report_day: ["Weekly report · day", "e.g. Sunday"],
  weekly_report_time: ["Weekly report · time", "e.g. 7 PM (your Schedule time zone)"],
  auto_dead_air: ["Cut dead air automatically", "Removes quiet pauses (nobody talking and no loud game action) from new clips. No AI credits. Each cut shows on the timeline, where you can put it back."],
  dead_air_min_sec: ["Dead air · shortest pause to cut (sec)", "Pauses shorter than this stay (0.7 keeps natural pacing)"],
  dead_air_max_sec: ["Dead air · longest pause to cut (sec)", "Longer quiet stretches stay - they're often a deliberate build-up"],
  auto_cover: ["Covers · set a cover on YouTube", "Makes a cover (punchline frame + hook text + streamer name) and sets it as the thumbnail after upload. Shows on your channel page, search and suggested videos - never in the video. No AI credits."],
  cover_style: ["Covers · style", "luxe = brand-colour edge fading to transparent + lettering in your brand colour (the highlighted word colour) · bold = bright border with yellow/white text"],
  cover_border: ["Covers · border gradient (bold style)", "Two colours, top to bottom, e.g. #FFE600,#FF8A00. Blank = no border."],
  end_card: ["Branding · end card", "A short 'follow for more' card at the end. Off by default: Shorts loop, and an end card breaks the loop, which hurts replays"],
  end_card_text: ["Branding · end card text", "Emoji may not show up - plain text works best"],
  end_card_sec: ["Branding · end card length (sec)", "0.5 to 3"],
  logo_file: ["Branding · logo file", "Path to a square logo (or upload one above). Blank = no logo"],
  compilation_enabled: ["Weekly Best-of compilation", "Build a landscape countdown of the week's top clips (you approve it before upload)"],
  compilation_day: ["Compilation day", "e.g. Sunday"],
  compilation_time: ["Compilation time", "e.g. 6 PM (in your Schedule time zone)"],
  compilation_size: ["Clips in the compilation", "Top N clips of the week, counted down"],
  title_testing: ["Title testing", "If a Short is underperforming after a day, try its alternative title and keep whichever does better"],
  tiktok_with_youtube: ["Send to TikTok with YouTube", "When a clip goes to YouTube, also send a clean (no watermark) version to your TikTok inbox"],
  auto_upload_drafts: ["Auto-upload Drafts", "Upload Drafts automatically (starred first) whenever YouTube accepts uploads"],
  draft_retry_minutes: ["Drafts · retry every (minutes)", "While YouTube's upload limit is hit, wait this long between tries"],
  smart_posting: ["Smart posting times", "Schedule uploads into your best-performing hours (see the Schedule tab)"],
  keep_recordings_days: ["Storage · keep raw recordings (days)", "For finished clips. Keep at least 8 so the weekly compilation can use them"],
  keep_rejected_days: ["Storage · keep rejected/failed clips (days)", "Then all their files are deleted"],
  keep_published_days: ["Storage · keep published Shorts locally (days)", "They're on YouTube anyway. 0 = keep forever"],
  min_free_gb: ["Storage · emergency cleanup below (GB free)", "Deletes the oldest raw recordings when the drive gets this full. 0 = off"],
  discovery_enabled: ["Streamer discovery", "Suggest new streamers to track (Streamers tab). Twitch API only, no AI credits."],
  discovery_min_viewers: ["Discovery · minimum viewers", "Ignore streams smaller than this"],
  discovery_max_viewers: ["Discovery · maximum viewers", "0 = no limit. Set e.g. 50000 to skip the giants other clip channels already cover"],
  discovery_language: ["Discovery · language", "Two-letter code, e.g. en. Blank = any"],
  twitch_clips_enabled: ["Use popular Twitch clips", "Also clip moments viewers clipped on Twitch (needs Twitch API keys). Only while the streamer is live."],
  twitch_clip_min_views: ["Twitch clip minimum views", "Only clips with at least this many views count"],
  twitch_clips_per_hour: ["Twitch clips per streamer per hour", "Cap on how many Twitch-clip moments get processed (each costs AI like a normal clip)"],
  learn_timing: ["Learn timing from my adjustments", "Shift new cuts by how you usually adjust them (see the Rules tab). No AI credits."],
  tail_sec: ["Extra time after each cut (sec)", "Raise if clips end too early (cutting off the reaction)"],
  max_clip_sec: ["Max clip length (sec)", ""],
  min_score: ["Min critic score to pass", "0-10, judged on the finished clip"],
  min_predicted_score: ["Only edit if predicted at least", "0-10. The AI predicts a score before editing; weaker moments are skipped (saves CPU + credits). 0 = edit everything. Force through still works."],
  max_attempts: ["Max re-edit attempts", ""],
  auto_publish: ["Auto-publish", "Off = you approve every clip from the Clips tab"],
  schedule_gap_min: ["Minutes between uploads", ""],
  global_categories: ["Default categories", "Used for streamers with no categories set; blank = anything"],
  ai_comment: ["Write a comment for each clip", "The AI writes a comment about what happens in that clip (same call as the title, no extra credits). Edit it with 💬 on a clip card."],
  pinned_comment: ["Fallback comment", "Used when a clip has no comment of its own (or the switch above is off). Blank = no comment. Posted once the video is live; pin it in YouTube Studio."],
  max_parallel_jobs: ["Parallel edit jobs", "Raise if you have a strong CPU/GPU"],
  pause_hours: ["Pause everything during", "Times to stop watching, recording and editing completely, e.g. 09:00-17:00 or 01:00-07:00, 12:00-13:00. Blank = never. Moments during these times are missed."],
  work_hours: ["Editing hours", "When heavy editing may run, e.g. 23:00-09:00, 12:00-13:00. Blank = any time. Recording continues outside these hours."],
  ai_quick_check: ["Quick AI check first", "A cheap text-only look (transcript + chat, no frames) before the full review; drops spikes with nothing in them. Force through skips it."],
  moment_frames: ["Frames for the moment finder", "Fewer = cheaper; 6 is a good balance"],
  critic_frames: ["Frames for the critic", "Fewer = cheaper; 3 = opening, middle and end"],
  critic_low_effort: ["Low-effort critic (cheaper)", "On = the critic thinks less (cheaper). Off = more careful scoring. Switch any time."],
  reedit_within: ["Re-edit only if within (points)", "A clip is only re-cut when the critic scored it this close to your minimum; lower scores stop after one check"],
  low_priority: ["Low CPU priority", "Edit at idle priority and leave half the cores free, so your games and apps come first"],
};
async function loadStorage() {
  const s = await api("/api/storage");
  const pct = s.total_gb ? Math.round(((s.total_gb - s.free_gb) / s.total_gb) * 100) : 0;
  $("#storage").innerHTML = `StreamClipper is using <b>${s.used_gb} GB</b> · <b>${s.free_gb} GB free</b> of ${s.total_gb} GB on this drive
    <div class="meter" style="margin-top:6px"><i style="width:${pct}%"></i></div>`;
}
$("#cleanup-now").addEventListener("click", async (e) => {
  e.target.disabled = true;
  try { const r = await api("/api/storage/cleanup", { method: "POST" }); toast(`Freed ${r.freed_gb} GB`); loadStorage(); }
  finally { e.target.disabled = false; }
});

async function loadSettings() {
  loadStorage().catch(() => {});
  $("#brand-preview").src = `/api/brand/preview?t=${Date.now()}`;
  const s = await api("/api/settings");
  const form = $("#settings-form");
  form.innerHTML = Object.entries(s).filter(([k]) => !["pause_mode", "pause_hours", "work_hours", "timezone"].includes(k)).map(([k, v]) => {
    const [label, help] = SETTINGS_HELP[k] || [k, ""];
    const input = typeof v === "boolean"
      ? `<select name="${k}"><option value="true" ${v ? "selected" : ""}>On</option><option value="false" ${!v ? "selected" : ""}>Off</option></select>`
      : `<input name="${k}" value="${esc(v)}" ${typeof v === "number" ? 'type="number" step="any"' : ""}/>`;
    return `<label class="${["spike_keywords", "work_hours", "pause_hours"].includes(k) ? "full" : ""}">${label}${input}<small>${help}</small></label>`;
  }).join("") + `<div class="full row end"><button class="primary">Save settings</button></div>`;
}
$("#logo-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  await api("/api/brand/logo", { method: "POST", body: new FormData(e.target) });
  e.target.reset(); toast("Logo updated"); loadSettings();
});
$("#settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = {};
  for (const [k, v] of new FormData(e.target)) body[k] = v === "true" ? true : v === "false" ? false : v;
  await api("/api/settings", { method: "PUT", body });
  toast("Settings saved");
  $("#brand-preview").src = `/api/brand/preview?t=${Date.now()}`;
});

// ---------------- polling ----------------
function refresh() {
  loadStatus().catch(() => {});
  if (tab === "clips") loadClips().catch(() => {});
  if (tab === "rules") loadRules().catch(() => {});
  if (tab === "activity") loadEvents().catch(() => {});
  if (tab === "settings") loadSettings().catch(() => {});
  if (tab === "streamers") loadDiscovery().catch(() => {});
  if (tab === "drafts") loadDrafts().catch(() => {});
  if (tab === "schedule") loadSchedule().catch(() => {});
  if (tab === "calendar") { calJump = true; loadCalendar().catch(() => {}); }
}
refresh();
setInterval(() => {
  loadStatus().catch(() => {});
  if (tab === "clips") loadClips().catch(() => {});
  if (tab === "activity") loadEvents().catch(() => {});
}, 3000);

// ---- weekly report ----
$("#report-preview").addEventListener("click", async () => {
  const r = await api("/api/report/weekly");
  const el = $("#report-text"); el.textContent = r.text.replace(/:bar_chart: /g, "📊 ").replace(/\*/g, ""); el.hidden = false;
});
$("#report-send").addEventListener("click", async (e) => {
  e.target.disabled = true;
  try { await api("/api/report/weekly", { method: "POST" }); toast("Weekly report sent to Discord"); }
  finally { e.target.disabled = false; }
});

// ---- calendar: what goes live when ----
let calWeek = 0;  // 0 = this week, -1 = last week, 1 = next week
const dayKey = (ts) => { try { return new Date(ts * 1000).toLocaleDateString("en-CA", { timeZone: TZ }); } catch { return new Date(ts * 1000).toLocaleDateString("en-CA"); } };
async function loadCalendar() {
  const now = Date.now() / 1000;
  const wd = new Date(now * 1000).toLocaleDateString("en-US", { timeZone: TZ, weekday: "short" });
  const back = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].indexOf(wd);
  const sunday = now - Math.max(0, back) * 86400 + calWeek * 7 * 86400;
  const days = [...Array(7)].map((_, i) => sunday + i * 86400);
  const keys = days.map(dayKey);
  const r = await api(`/api/calendar?start=${Math.floor(days[0] - 2 * 86400)}&end=${Math.ceil(days[6] + 2 * 86400)}`);
  const byDay = Object.fromEntries(keys.map((k) => [k, []]));
  r.items.forEach((it) => { const k = dayKey(it.time); if (byDay[k]) byDay[k].push(it); });
  const today = dayKey(now);
  $("#cal-range").textContent = calWeek === 0 ? "This week" : calWeek === 1 ? "Next week" : calWeek === -1 ? "Last week"
    : `${fmtTime(days[0], { month: "short", day: "numeric" })} - ${fmtTime(days[6], { month: "short", day: "numeric" })}`;
  const inWeek = Object.values(byDay).flat();
  const sched = inWeek.filter((i) => i.status === "scheduled").length;
  $("#cal-summary").innerHTML = [
    `${sched} scheduled, ${inWeek.filter((i) => i.status === "published").length} live this week`,
    r.next ? `next goes live <b>${stamp(r.next.publish_at)}</b>` : "nothing scheduled ahead",
    r.drafts_waiting ? `${r.drafts_waiting} draft${r.drafts_waiting > 1 ? "s" : ""} waiting` : "",
  ].filter(Boolean).join(" · ");
  $("#cal-days").innerHTML = keys.map((k, i) => {
    const items = byDay[k];
    const label = fmtTime(days[i], { weekday: "long", month: "short", day: "numeric" });
    if (!items.length) return `<div class="cal-empty ${k === today ? "today" : ""}">${k === today ? "<b>Today</b> · " : ""}${esc(label)} <span class="muted">· nothing</span></div>`;
    return `<div class="card cal-day ${k === today ? "today" : ""} ${k < today ? "past" : ""}">
      <div class="cal-dayhead"><b>${k === today ? "Today · " : ""}${esc(label)}</b><span class="small muted">${items.length}</span></div>
      ${items.map((it) => `<div class="cal-item ${it.status}">
          ${it.has_cover ? `<img src="/api/clips/${it.id}/cover" alt="" loading="lazy">` : `<div class="cal-noimg"></div>`}
          <div class="cal-body">
            <div class="cal-time"><span class="cal-dot ${it.status}"></span>${fmtTime(it.time, { hour: "numeric", minute: "2-digit" })} ${TZL}
              <span class="small muted">· ${it.status === "published" ? "live" : it.status === "draft" ? "draft - goes up when YouTube allows" : "scheduled"}</span></div>
            <div class="cal-title">${esc(it.title || `Clip #${it.id}`)}</div>
            <div class="small muted">${esc(it.channel)}${it.views != null ? ` · ${it.views.toLocaleString()} views` : ""}${it.youtube_id ? ` · <a href="https://youtube.com/shorts/${it.youtube_id}" target="_blank" rel="noopener">YouTube ↗</a>` : ""}</div>
          </div></div>`).join("")}
    </div>`;
  }).join("");
  if (calJump && calWeek === 0) { calJump = false; document.querySelector("#cal-days .today")?.scrollIntoView({ block: "start" }); }
}
let calJump = false;
$("#cal-prev").addEventListener("click", () => { calWeek--; loadCalendar(); });
$("#cal-next").addEventListener("click", () => { calWeek++; loadCalendar(); });
$("#cal-today").addEventListener("click", () => { calWeek = 0; loadCalendar(); });

// ---- drop-off chart: share of viewers still watching across the Short ----
function dropChart(curve) {
  const W = 300, H = 60, top = Math.max(1.2, ...curve.map((p) => p[1] || 0));
  const pts = curve.map((p) => `${(p[0] * W).toFixed(1)},${(H - (p[1] || 0) / top * H).toFixed(1)}`).join(" ");
  const y100 = (H - 1 / top * H).toFixed(1);
  const end = Math.round((curve[curve.length - 1][1] || 0) * 100);
  return `<div class="dropchart"><div class="small muted">Viewers still watching · ${end}% at the end${curve[0][1] > 1 ? " · rewatched" : ""}</div>
    <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Drop-off curve">
      <line x1="0" x2="${W}" y1="${y100}" y2="${y100}" class="dc-100"/>
      <polyline points="0,${H} ${pts} ${W},${H}" class="dc-fill"/><polyline points="${pts}" class="dc-line"/></svg></div>`;
}

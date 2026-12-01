const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const ago = (ts) => {
  if (!ts) return "never";
  const s = Math.round(Date.now() / 1000 - ts);
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return new Date(ts * 1000).toLocaleDateString();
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
    <label class="field">Sensitivity <span class="sens-val">${s.sensitivity}x</span>
      <input class="sensitivity" type="range" min="0.3" max="3" step="0.1" value="${s.sensitivity}"/></label>
    <div class="actions">
      <button class="save">Save</button>
      <button class="cam ghost">${s.cam ? "Edit cam box" : "Set cam box"}</button>
      <button class="clipnow ghost">Clip now</button>
      <button class="remove ghost danger">Remove</button>
    </div>`;
  $(".sensitivity", el).addEventListener("input", (e) => ($(".sens-val", el).textContent = `${e.target.value}x`));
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

async function loadStatus() {
  const st = await api("/api/status");
  streamers = st.streamers;
  const i = st.integrations;
  $("#integrations").innerHTML = [
    ["Chat", i.chat_connected], ["Claude", i.anthropic], ["Twitch API", i.twitch_api], ["YouTube", i.youtube], ["Slack", i.slack],
  ].map(([n, on]) => `<span class="pill ${on ? "on" : "off"}" title="${on ? "connected" : "not configured"}">${on ? "●" : "○"} ${n}</span>`).join("");
  const ready = st.counts.ready || 0;
  $("#ready-badge").textContent = ready;
  $("#ready-badge").classList.toggle("hidden", !ready);
  renderStreamers();
  renderPause(st.pause);
  renderSpend(st.spend);
}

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
  if (p.work_hours && p.mode === "running" && !p.scheduled_pause) parts.push(`editing hours ${p.work_hours}`);
  if (p.pause_hours && !p.scheduled_pause) parts.push(`pauses ${p.pause_hours}`);
  $("#pause-reason").textContent = parts.join(" · ");
}
$("#pausebar").addEventListener("click", async (e) => {
  if (e.target.closest("#pause-schedule")) {
    document.querySelector('nav button[data-tab="settings"]').click();
    setTimeout(() => { const f = document.querySelector('#settings-form [name="pause_hours"]'); f?.scrollIntoView({ block: "center" }); f?.focus(); }, 400);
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
const FILTERS = ["", "ready", "queued", "processing", "scheduled", "published", "rejected", "failed"];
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
const stamp = (ts) => ts ? new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : null;

async function loadClips() {
  const qs = new URLSearchParams();
  if (clipFilter) qs.set("status", clipFilter);
  if ($("#clip-score").value) qs.set("min_score", $("#clip-score").value);
  qs.set("sort", $("#clip-sort").value);
  const clips = await api(`/api/clips?${qs}`);
  const sig = JSON.stringify(clips.map((c) => [c.id, c.status, c.stage, c.updated_at]));
  if (sig === clipSig) return;
  clipSig = sig;
  const grid = $("#clips");
  if (!clips.length) {
    grid.innerHTML = $("#clip-score").value || clipFilter
      ? `<p class="muted">No clips match these filters.</p>`
      : `<p class="muted">No clips yet. They appear here when chat explodes, or use "Clip now" / "Process a video file".</p>`;
    return;
  }
  grid.innerHTML = clips.map((c) => {
    const sc = c.scores || {};
    const hasVideo = c.output_path && !["recording"].includes(c.status);
    const when = c.status === "scheduled" ? `goes live ${new Date(c.publish_at * 1000).toLocaleString()}` : ago(c.detected_at);
    return `<div class="card clip" data-id="${c.id}">
      ${hasVideo ? `<video src="/api/clips/${c.id}/video?v=${c.updated_at}" controls preload="metadata" playsinline></video>`
                 : `<div class="novideo">${esc(c.stage || c.status)}…</div>`}
      <h3>${esc(c.title || `Clip #${c.id}`)}</h3>
      <div class="small muted">#${c.id} · ${esc(c.channel)}${c.category ? " · " + esc(c.category) : ""} · ${when}${c.ai_cost ? ` · AI ${money(c.ai_cost)}` : ""}</div>
      <div class="small stamp">${c.made_at ? `🎬 Made ${stamp(c.made_at)}` : "🎬 Not made yet"} <span class="muted">· moment ${stamp(c.detected_at)}</span></div>
      <div style="margin:6px 0"><span class="status ${c.status}">${esc(c.status)}</span>
        ${c.stage ? `<span class="small muted"> ${esc(c.stage)}</span>` : ""}</div>
      ${sc.overall != null ? `<div class="scores"><span><b>${sc.overall}</b>/10</span><span>hook ${sc.hook}</span><span>retention ${sc.retention}</span><span>share ${sc.shareability}</span><span>cut ${sc.cut_quality}</span></div>
        <div class="small muted">${esc(sc.summary)}</div>` : ""}
      ${c.error ? `<div class="err">${esc(c.error)}</div>` : ""}
      ${c.fixes?.length ? `<details><summary>critic history (${c.fixes.length})</summary><div class="small">${c.fixes.map((f) =>
          `<div>#${f.attempt}: ${f.score ?? "-"} ${esc((f.fixes || []).join("; "))} ${esc((f.quality_gate || []).join("; "))}</div>`).join("")}</div></details>` : ""}
      ${c.youtube_id ? `<div class="small"><a href="https://youtube.com/shorts/${c.youtube_id}" target="_blank" rel="noopener">YouTube ↗</a>
        ${c.views != null ? ` · ${c.views.toLocaleString()} views` : ""}${c.retention != null ? ` · ${c.retention}% viewed` : ""}</div>` : ""}
      <div class="actions" style="margin-top:8px">
        ${c.status === "ready" ? `<button class="primary" data-act="approve">Schedule</button><button data-act="approve-now">Post now</button><button class="ghost" data-act="edit">Edit title</button><button class="ghost danger" data-act="reject">Reject</button>` : ""}
        ${hasVideo ? `<a href="/api/clips/${c.id}/video" download><button class="ghost">Download</button></a>` : ""}
        ${["failed", "rejected"].includes(c.status) ? `<button class="ghost" data-act="retry">Retry</button><button data-act="force" title="${hasVideo ? "Move to Ready anyway" : "Re-edit and skip the critic's veto"}">Force through</button>` : ""}
        <button class="ghost danger" data-act="delete">Delete</button>
      </div></div>`;
  }).join("");
}

$("#clips").addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-act]"); if (!b) return;
  const id = b.closest(".clip").dataset.id;
  const act = b.dataset.act;
  b.disabled = true;
  try {
    if (act === "approve") await api(`/api/clips/${id}/approve`, { method: "POST" });
    if (act === "approve-now") await api(`/api/clips/${id}/approve?now=true`, { method: "POST" });
    if (act === "reject") await api(`/api/clips/${id}/reject`, { method: "POST" });
    if (act === "retry") await api(`/api/clips/${id}/retry`, { method: "POST" });
    if (act === "force") {
      const r = await api(`/api/clips/${id}/force`, { method: "POST" });
      toast(r.rerendered ? "Re-editing without the critic's veto…" : "Moved to Ready - schedule or post it when you like");
    }
    if (act === "delete" && confirm("Delete this clip and its files?")) await api(`/api/clips/${id}`, { method: "DELETE" });
    if (act === "edit") {
      const c = await api(`/api/clips/${id}`);
      const title = prompt("Title", c.title || "");
      if (title !== null) await api(`/api/clips/${id}`, { method: "PATCH", body: { title } });
    }
  } finally { b.disabled = false; clipSig = ""; loadClips(); loadStatus(); }
});

// ---------------- rules + sources ----------------
async function loadRules() {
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
  $("#events").innerHTML = ev.map((e) => `<li class="${e.level}">${new Date(e.ts * 1000).toLocaleTimeString()} ${e.channel ? `<b>#${esc(e.channel)}</b> ` : ""}${esc(e.message)}</li>`).join("");
}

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
  max_clip_sec: ["Max clip length (sec)", ""],
  min_score: ["Min critic score to pass", "0-10"],
  max_attempts: ["Max re-edit attempts", ""],
  auto_publish: ["Auto-publish", "Off = you approve every clip from the Clips tab"],
  schedule_gap_min: ["Minutes between uploads", ""],
  global_categories: ["Default categories", "Used for streamers with no categories set; blank = anything"],
  pinned_comment: ["Comment to post", "Posted once the video is live (pin it in YouTube Studio)"],
  max_parallel_jobs: ["Parallel edit jobs", "Raise if you have a strong CPU/GPU"],
  pause_hours: ["Pause everything during", "Times to stop watching, recording and editing completely, e.g. 09:00-17:00 or 01:00-07:00, 12:00-13:00. Blank = never. Moments during these times are missed."],
  work_hours: ["Editing hours", "When heavy editing may run, e.g. 23:00-09:00, 12:00-13:00. Blank = any time. Recording continues outside these hours."],
  ai_quick_check: ["Quick AI check first", "A cheap text-only look (transcript + chat, no frames) before the full review; drops spikes with nothing in them. Force through skips it."],
  moment_frames: ["Frames for the moment finder", "Fewer = cheaper; 6 is a good balance"],
  critic_frames: ["Frames for the critic", "Fewer = cheaper; 5 is a good balance"],
  low_priority: ["Low CPU priority", "Edit at idle priority and leave half the cores free, so your games and apps come first"],
};
async function loadSettings() {
  const s = await api("/api/settings");
  const form = $("#settings-form");
  form.innerHTML = Object.entries(s).filter(([k]) => k !== "pause_mode").map(([k, v]) => {
    const [label, help] = SETTINGS_HELP[k] || [k, ""];
    const input = typeof v === "boolean"
      ? `<select name="${k}"><option value="true" ${v ? "selected" : ""}>On</option><option value="false" ${!v ? "selected" : ""}>Off</option></select>`
      : `<input name="${k}" value="${esc(v)}" ${typeof v === "number" ? 'type="number" step="any"' : ""}/>`;
    return `<label class="${["spike_keywords", "work_hours", "pause_hours"].includes(k) ? "full" : ""}">${label}${input}<small>${help}</small></label>`;
  }).join("") + `<div class="full row end"><button class="primary">Save settings</button></div>`;
}
$("#settings-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = {};
  for (const [k, v] of new FormData(e.target)) body[k] = v === "true" ? true : v === "false" ? false : v;
  await api("/api/settings", { method: "PUT", body });
  toast("Settings saved");
});

// ---------------- polling ----------------
function refresh() {
  loadStatus().catch(() => {});
  if (tab === "clips") loadClips().catch(() => {});
  if (tab === "rules") loadRules().catch(() => {});
  if (tab === "activity") loadEvents().catch(() => {});
  if (tab === "settings") loadSettings().catch(() => {});
}
refresh();
setInterval(() => {
  loadStatus().catch(() => {});
  if (tab === "clips") loadClips().catch(() => {});
  if (tab === "activity") loadEvents().catch(() => {});
}, 3000);

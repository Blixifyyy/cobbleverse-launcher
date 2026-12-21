"use strict";

const $ = (id) => document.getElementById(id);
let api = null;
let state = null;
let busy = false;
let serverAwake = false;   // PLAY only works while the server is up
let serverState = "unknown";
let lockMessage = null;

/* ------------------------------------------------------------------ helpers */
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function toast(msg, kind = "info", ms = 5000) {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.innerHTML = kind === "error" ? `<b>Something went wrong</b><br>${esc(msg)}` : esc(msg);
  $("toasts").appendChild(el);
  setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 260); }, ms);
}

/** Tiny, safe markdown: headings, lists, bold, italics, code, links. HTML is escaped first. */
function markdown(md) {
  const inline = (t) => esc(t)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/(^|[^*])\*([^*]+)\*/g, "$1<i>$2</i>")
    .replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
  let html = "", inList = false;
  for (const raw of String(md).split(/\r?\n/)) {
    const line = raw.trimEnd();
    const li = line.match(/^\s*[-*+]\s+(.*)/);
    if (li) { if (!inList) { html += "<ul>"; inList = true; } html += `<li>${inline(li[1])}</li>`; continue; }
    if (inList) { html += "</ul>"; inList = false; }
    const h = line.match(/^(#{1,6})\s+(.*)/);
    if (h) html += `<${h[1].length <= 2 ? "h3" : "h4"}>${inline(h[2])}</${h[1].length <= 2 ? "h3" : "h4"}>`;
    else if (line.trim()) html += `<p>${inline(line)}</p>`;
  }
  return html + (inList ? "</ul>" : "");
}

/* ------------------------------------------------------------------ starfield */
function stars() {
  const c = $("stars"), ctx = c.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  let pts = [];
  function resize() {
    c.width = innerWidth * dpr; c.height = innerHeight * dpr;
    pts = Array.from({ length: 140 }, () => ({
      x: Math.random() * c.width, y: Math.random() * c.height * 0.75,
      r: (Math.random() * 1.2 + 0.3) * dpr, p: Math.random() * Math.PI * 2, s: 0.5 + Math.random() * 1.5,
    }));
  }
  function frame(t) {
    ctx.clearRect(0, 0, c.width, c.height);
    for (const s of pts) {
      const a = 0.35 + 0.65 * Math.abs(Math.sin(s.p + t / 1000 * s.s * 0.6));
      ctx.globalAlpha = a; ctx.fillStyle = "#fff";
      ctx.beginPath(); ctx.arc(s.x, s.y, s.r, 0, Math.PI * 2); ctx.fill();
    }
    requestAnimationFrame(frame);
  }
  addEventListener("resize", resize); resize(); requestAnimationFrame(frame);
}

/* ------------------------------------------------------------------ ambient music */
const music = {
  el: null, fadeTimer: null, stopped: false,
  target() { return state.musicVolume; },
  fade(to, ms, then) {
    clearInterval(this.fadeTimer);
    const el = this.el, from = el.volume, steps = Math.max(1, Math.round(ms / 50));
    let i = 0;
    this.fadeTimer = setInterval(() => {
      i++; el.volume = Math.min(1, Math.max(0, from + (to - from) * (i / steps)));
      if (i >= steps) { clearInterval(this.fadeTimer); then && then(); }
    }, 50);
  },
  start() {
    if (!state.music || !state.musicEnabled || this.stopped) return;
    const el = this.el;
    if (!el.src) el.src = state.music;
    el.volume = 0;
    const p = el.play();
    const go = () => this.fade(this.target(), 2500);
    if (p && p.then) {
      p.then(go).catch(() => {
        // Autoplay blocked: start on the first click or key press instead.
        const once = () => { removeEventListener("pointerdown", once); removeEventListener("keydown", once);
          if (!this.stopped && state.musicEnabled) el.play().then(go).catch(() => {}); };
        addEventListener("pointerdown", once); addEventListener("keydown", once);
      });
    } else go();
  },
  pause(ms = 600) { if (!this.el.paused) this.fade(0, ms, () => this.el.pause()); },
  stopForGame() { this.stopped = true; this.pause(1500); },
};

function syncMusicUi() {
  const on = $("music-on"), vol = $("music-vol");
  const has = !!state.music;
  on.disabled = !has; vol.disabled = !has || !state.musicEnabled;
  on.checked = has && state.musicEnabled;
  vol.value = Math.round(state.musicVolume * 100);
  vol.style.setProperty("--p", vol.value + "%");
  $("music-hint").textContent = has
    ? "Plays while the launcher is open and stops when you press PLAY."
    : "Put a music.ogg or music.mp3 next to the launcher .exe to get background music.";
}

/* ------------------------------------------------------------------ rendering */
function renderState() {
  document.title = state.title;
  $("brand-title").textContent = state.title.toUpperCase();
  $("server-name").textContent = state.serverName;
  $("chip-pack").textContent = state.installedVersion || state.serverVersion;
  $("chip-mc").textContent = state.minecraft || "1.21.1";
  $("chip-addr").textContent = state.address;
  $("about").textContent = `Version ${state.launcherVersion} · Sign-in by Prism Launcher`;
  const ram = $("ram");
  ram.max = state.ramMax; ram.value = Math.min(state.ram, state.ramMax);
  syncRam();
  if (state.background) { $("custom-bg").style.backgroundImage = `url(${state.background})`; $("custom-bg").classList.add("on"); }
  if (!state.installedVersion) $("sub-line").textContent = "First PLAY downloads the modpack (a few GB)";
  else $("sub-line").textContent = `Cobbleverse ${state.installedVersion}`;
}

function syncRam() {
  const r = $("ram");
  const p = ((r.value - r.min) / (r.max - r.min)) * 100;
  r.style.setProperty("--p", p + "%");
  $("ram-val").textContent = `${r.value} GB`;
}

function renderServer(s) {
  serverAwake = !!s.online;
  serverState = s.online ? "online" : s.starting ? "starting" : s.sleeping ? "sleeping" : "offline";
  updatePlayLock();
  const dot = $("status-dot"), wake = $("btn-wake");
  wake.hidden = true;
  $("names").innerHTML = "";
  if (s.online) {
    dot.className = "pulse on";
    $("status-text").textContent = "Server online";
    $("players").textContent = `${s.players}/${s.max}`;
    $("ping").textContent = s.ping == null ? "–" : `${s.ping} ms`;
    $("motd").textContent = s.motd || "";
    $("names").innerHTML = (s.names || []).map((n) =>
      `<span><img src="https://mc-heads.net/avatar/${encodeURIComponent(n)}/36" onerror="this.style.visibility='hidden'" alt="">${esc(n)}</span>`).join("");
  } else if (s.starting) {
    dot.className = "pulse start";
    $("status-text").textContent = "Server waking up…";
    $("players").textContent = "–"; $("ping").textContent = "–";
    $("motd").textContent = "Give it a cpl mins. PLAY unlocks as soon as it's awake.";
  } else if (s.sleeping) {
    dot.className = "pulse sleep";
    $("status-text").textContent = "Server sleeping";
    $("players").textContent = "0"; $("ping").textContent = "–";
    $("motd").textContent = "Wake up server n then press play after a cpl mins";
    wake.hidden = busy;
  } else {
    dot.className = "pulse off";
    $("status-text").textContent = "Server offline";
    $("players").textContent = "–"; $("ping").textContent = "–";
    $("motd").textContent = "Can't reach the server right now.";
  }
}

function updatePlayLock() {
  const play = $("btn-play");
  if (busy) return;
  const locked = !serverAwake;
  play.disabled = locked;
  play.classList.toggle("locked", locked);
  const msg = { sleeping: "Wake up the server first", starting: "Server is waking up…",
                offline: "Server is offline", unknown: "Checking the server…" }[serverState];
  if (locked) { $("status-line").textContent = msg; lockMessage = msg; }
  else if (lockMessage !== null && $("status-line").textContent === lockMessage) {
    $("status-line").textContent = "Ready to play"; lockMessage = null;
  }
}

async function refreshServer() {
  const btn = $("btn-refresh");
  btn.classList.add("spin"); setTimeout(() => btn.classList.remove("spin"), 450);
  renderServer(await api.server_status());
}

const LINK_ICONS = {
  site: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/></svg>',
  youtube: '<svg viewBox="0 0 24 24"><rect x="2.5" y="5.5" width="19" height="13" rx="4"/><path d="M10 9.5v5l4.5-2.5z" fill="currentColor" stroke="none"/></svg>',
  twitch: '<svg viewBox="0 0 24 24"><path d="M4 3h16v11l-4 4h-4l-3 3v-3H4z"/><path d="M11 8v4M16 8v4"/></svg>',
};

function renderLinks() {
  const items = [];
  if (state.website) items.push({ label: state.website.replace(/^https?:\/\//, "").replace(/\/$/, ""), url: state.website, icon: "site", cls: "site" });
  for (const l of state.links || []) items.push({ label: l.label, url: l.url, icon: l.label.toLowerCase() in LINK_ICONS ? l.label.toLowerCase() : "site" });
  $("links").innerHTML = items.map((l, i) => `<button class="link ${l.cls || ""}" data-i="${i}">${LINK_ICONS[l.icon]}${esc(l.label)}</button>`).join("");
  for (const el of $("links").querySelectorAll(".link")) el.addEventListener("click", () => api.open_url(items[+el.dataset.i].url));
}

async function loadNotes() {
  const n = await api.changelog();
  if (n.error) { $("notes-body").innerHTML = `<p class="muted">Couldn't load patch notes.<br>${esc(n.error)}</p>`; return; }
  $("notes-ver").textContent = `${n.version} · ${n.date}`;
  $("notes-body").innerHTML = markdown(n.text);
}

/* ------------------------------------------------------------------ progress / events from Python */
function setBusy(on) {
  busy = on;
  const play = $("btn-play");
  play.classList.toggle("busy", on);
  if (!on) play.classList.remove("indeterminate");
  for (const id of ["btn-updates", "btn-settings"]) $(id).disabled = on;
  $("play-label").innerHTML = on ? "WORKING…" : '<svg viewBox="0 0 24 24"><path d="M7 4.5v15l13-7.5z"/></svg>PLAY';
  if (!on) { $("play-fill").style.width = "0"; play.disabled = false; updatePlayLock(); }
  else play.disabled = false;
}

window.onLauncherEvent = (ev) => {
  if (ev.status) $("status-line").textContent = ev.status;
  if (ev.server) renderServer(ev.server);
  if ("progress" in ev) {
    const play = $("btn-play");
    if (ev.progress === null) play.classList.add("indeterminate");
    else { play.classList.remove("indeterminate"); $("play-fill").style.width = `${Math.round(ev.progress * 100)}%`; }
  }
  if (ev.launched) {
    const play = $("btn-play");
    play.classList.add("launched");
    $("play-label").textContent = "LAUNCHING";
    $("sub-line").textContent = "First time? Sign in with Microsoft in the window that opens.";
    setTimeout(() => play.classList.remove("launched"), 6000);
  }
  if (ev.done) {
    setBusy(false);
    setTimeout(refreshServer, 300);
    if (ev.error) { toast(ev.error, "error", 9000); $("status-line").textContent = "Something went wrong"; }
    api.get_state().then((s) => { state = s; renderState(); loadNotes(); });
  }
};

/* ------------------------------------------------------------------ updates modal */
async function openUpdates() {
  $("updates").hidden = false;
  $("updates-body").innerHTML = '<div class="spinner"></div>';
  const u = await api.check_updates();
  let html = "";

  // Modpack
  html += `<div class="upd"><div class="upd-head"><h3>Cobbleverse modpack</h3>`;
  if (u.modpackError) {
    html += `</div><p class="warn">Couldn't check: ${esc(u.modpackError)}</p></div>`;
  } else {
    const newer = u.installed && u.latest !== u.installed;
    html += `<span class="pill ${newer ? "new" : "good"}">${newer ? "Newer version out" : "Up to date"}</span></div>`;
    html += `<p>Installed <b>${esc(u.installed || "—")}</b> · Server runs <b>${esc(u.server)}</b> · Newest <b>${esc(u.latest)}</b></p>`;
    if (newer) html += `<p class="warn">Only update after the server has been updated, or you won't be able to join.</p>`;
    const opts = u.versions.map((v) =>
      `<option value="${esc(v.id)}" ${v.number === u.server ? "selected" : ""}>${esc(v.number)}${v.number === u.server ? "  (server)" : ""}${v.number === u.installed ? "  (installed)" : ""}  ·  ${esc(v.date)}</option>`).join("");
    html += `<div class="row"><select id="ver-select">${opts}</select><button class="btn" id="btn-install">Install</button></div>`;
    html += `</div>`;
  }

  // Launcher
  html += `<div class="upd"><div class="upd-head"><h3>Launcher</h3>`;
  if (!u.updateRepo) html += `<span class="pill">Off</span></div><p>Self-update isn't set up in config.json.</p></div>`;
  else if (u.launcherError) html += `<span class="pill">Unavailable</span></div><p>${esc(u.launcherError)}</p></div>`;
  else if (u.launcher) html += `<span class="pill new">${esc(u.launcher.version)} available</span></div><p>You have v${esc(u.launcherVersion)}.${u.config ? " Also updates the server settings." : ""}</p><div class="row"><button class="btn" id="btn-upd-launcher">Update &amp; restart</button></div></div>`;
  else html += `<span class="pill good">Up to date</span></div><p>v${esc(u.launcherVersion)}</p></div>`;

  // Server settings (config.json from the latest release)
  if (u.config && !u.launcher) {
    html += `<div class="upd"><div class="upd-head"><h3>Server settings</h3><span class="pill new">Changed in ${esc(u.config.release)}</span></div>
      <p>New ${esc(u.config.changed.join(", "))}.</p>
      ${u.config.modpack_version && u.config.modpack_version !== u.server ? `<p class="warn">The server now runs Cobbleverse ${esc(u.config.modpack_version)}. Install it from the modpack list after applying.</p>` : ""}
      <div class="row"><button class="btn" id="btn-upd-config">Apply settings</button></div></div>`;
  } else if (u.configError) {
    html += `<div class="upd"><div class="upd-head"><h3>Server settings</h3><span class="pill">Unavailable</span></div><p>${esc(u.configError)}</p></div>`;
  }

  // Engine
  html += `<div class="upd"><div class="upd-head"><h3>Game engine <span class="muted small">(Prism Launcher)</span></h3>`;
  if (u.engineError) html += `<span class="pill">Unavailable</span></div><p>${esc(u.engineError)}</p></div>`;
  else if (!u.engine.installed) html += `<span class="pill">Not installed</span></div><p>Installed automatically on first PLAY.</p></div>`;
  else if (u.engine.update) html += `<span class="pill new">${esc(u.engine.latest)} available</span></div><p>You have ${esc(u.engine.installed)}.</p><div class="row"><button class="btn secondary" id="btn-upd-engine">Update engine</button></div></div>`;
  else html += `<span class="pill good">Up to date</span></div><p>${esc(u.engine.installed)}</p></div>`;

  html += `<p class="muted small">Close Minecraft before installing updates.</p>`;
  $("updates-body").innerHTML = html;

  $("btn-install")?.addEventListener("click", async () => {
    const sel = $("ver-select");
    const chosen = u.versions.find((v) => v.id === sel.value);
    if (chosen.number !== u.server &&
        !confirm(`The server runs ${u.server}, but you picked ${chosen.number}.\nYou probably won't be able to join. Install anyway?`)) return;
    closeOverlays(); setBusy(true);
    await api.install_version(chosen.id);
  });
  $("btn-upd-launcher")?.addEventListener("click", async () => { closeOverlays(); setBusy(true); await api.update_launcher(); });
  $("btn-upd-config")?.addEventListener("click", async () => { closeOverlays(); setBusy(true); await api.update_config(); });
  $("btn-upd-engine")?.addEventListener("click", async () => { closeOverlays(); setBusy(true); await api.update_engine(); });
}

/* ------------------------------------------------------------------ import from other launchers */
async function openImport(auto = false, extra = null) {
  const info = await api.find_imports();
  if (extra && !info.installs.some((x) => x.path === extra.path)) info.installs.unshift(extra);
  if (auto && (info.dismissed || !info.installs.length)) return;
  closeOverlays();
  $("import").hidden = false;
  $("import-title").textContent = info.installs.length ? "Found Cobbleverse on this PC" : "Import from another launcher";
  if (!info.installs.length) {
    $("import-body").innerHTML = `<p class="lead">No Cobbleverse install found automatically. If yours is in CurseForge, pick its folder:
      <span class="muted small">CurseForge → right-click the modpack → <b>Open Folder</b> shows where it is.</span></p>
      <div class="actions"><button class="btn secondary" data-close>Close</button><button class="btn" id="imp-browse">Choose folder…</button></div>`;
    $("imp-browse").addEventListener("click", browseImport);
    return;
  }
  const first = !info.installed;
  const cards = info.installs.map((x, i) => `
    <label class="inst ${i === 0 ? "sel" : ""}">
      <input type="radio" name="inst" value="${i}" ${i === 0 ? "checked" : ""}>
      <span class="radio"></span>
      <span class="inst-main">
        <b>${esc(x.name)}</b>
        <span class="inst-meta">
          <span class="pill">${esc(x.launcher)}</span>
          ${x.version ? `<span class="pill ${x.version === info.serverVersion ? "good" : "new"}">v${esc(x.version)}</span>` : ""}
          <span class="pill">${x.worlds} world${x.worlds === 1 ? "" : "s"}</span>
          <span class="pill">${x.mods} mods</span>
        </span>
        <span class="inst-path">${esc(x.path)}</span>
      </span>
    </label>`).join("");
  $("import-body").innerHTML = `
    <p class="lead">${first ? "Import it to keep your stuff and skip most of the download." : "Copy your stuff over. Nothing already in this launcher gets overwritten."}</p>
    ${cards}
    <div class="what"><span>Worlds &amp; singleplayer saves</span><span>Keybinds &amp; video settings</span>
      <span>Map data &amp; waypoints</span><span>Screenshots, resource &amp; shader packs</span>
      ${first ? `<span>Reuses mod files that match ${esc(info.serverVersion)}</span>` : ""}<span>Your other launcher stays untouched</span></div>
    <div class="actions">
      <button class="btn secondary" id="imp-browse" style="margin-right:auto">Choose folder…</button>
      <button class="btn secondary" id="imp-skip">${first ? "Start fresh" : "Cancel"}</button>
      <button class="btn" id="imp-go">${first ? "Import &amp; set up" : "Import"}</button>
    </div>`;
  for (const el of document.querySelectorAll(".inst")) {
    el.addEventListener("click", () => {
      document.querySelectorAll(".inst").forEach((e) => e.classList.remove("sel"));
      el.classList.add("sel");
    });
  }
  $("imp-browse").addEventListener("click", browseImport);
  $("imp-skip").addEventListener("click", () => { api.dismiss_import(); closeOverlays(); });
  $("imp-go").addEventListener("click", async () => {
    const i = Number(document.querySelector(".inst input:checked").value);
    closeOverlays(); setBusy(true);
    $("status-line").textContent = `Importing from ${info.installs[i].launcher}…`;
    if (!(await api.import_install(info.installs[i].path))) setBusy(false);
  });
}

async function browseImport() {
  const r = await api.browse_import();
  if (r.cancelled) return;
  if (r.error) { toast(r.error, "error"); return; }
  openImport(false, r.install);
}

function closeOverlays() { for (const o of document.querySelectorAll(".overlay")) o.hidden = true; }

/* ------------------------------------------------------------------ wiring */
async function init() {
  api = window.pywebview.api;
  state = await api.get_state();
  renderState();
  renderLinks();
  updatePlayLock();  // stays locked ("Checking the server…") until the first status check
  music.el = $("music");
  syncMusicUi();
  music.start();
  refreshServer();
  loadNotes();
  // Check often while the server is asleep or waking, so PLAY unlocks soon after it's up.
  (function poll() { setTimeout(async () => { if (!busy) await refreshServer().catch(() => {}); poll(); }, serverAwake ? 30000 : 8000); })();
  if (!state.installedVersion) openImport(true);

  $("btn-play").addEventListener("click", async () => {
    if (busy || !serverAwake) return;
    music.stopForGame();
    setBusy(true);
    $("status-line").textContent = "Getting ready…";
    if (!(await api.play())) setBusy(false);
  });
  $("btn-refresh").addEventListener("click", refreshServer);
  $("btn-wake").addEventListener("click", async () => {
    if (busy) return;
    $("btn-wake").hidden = true;
    setBusy(true);
    $("status-line").textContent = "Waking up the server…";
    if (!(await api.wake_server())) setBusy(false);
  });
  $("btn-folder").addEventListener("click", () => api.open_folder());
  $("btn-min").addEventListener("click", () => api.minimize());
  $("btn-close").addEventListener("click", () => api.close());
  $("btn-settings").addEventListener("click", () => { $("settings").hidden = false; });
  $("btn-updates").addEventListener("click", openUpdates);
  $("btn-import").addEventListener("click", () => openImport(false));
  $("ram").addEventListener("input", syncRam);
  $("music-on").addEventListener("change", (e) => {
    state.musicEnabled = e.target.checked;
    syncMusicUi();
    api.set_music(state.musicEnabled, state.musicVolume);
    if (state.musicEnabled) { music.stopped = false; music.start(); } else music.pause();
  });
  $("music-vol").addEventListener("input", (e) => {
    state.musicVolume = e.target.value / 100;
    e.target.style.setProperty("--p", e.target.value + "%");
    if (!music.el.paused) { clearInterval(music.fadeTimer); music.el.volume = state.musicVolume; }
  });
  $("music-vol").addEventListener("change", () => api.set_music(state.musicEnabled, state.musicVolume));
  $("ram").addEventListener("change", (e) => api.set_ram(e.target.value));
  for (const o of document.querySelectorAll(".overlay")) {
    o.addEventListener("click", (e) => { if (e.target === o || e.target.closest("[data-close]")) o.hidden = true; });
  }
  addEventListener("keydown", (e) => { if (e.key === "Escape") closeOverlays(); });
}

stars();
if (window.pywebview?.api) init();
else window.addEventListener("pywebviewready", init);

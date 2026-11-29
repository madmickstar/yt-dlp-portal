/* ── State ─────────────────────────────────────────────────── */
const state = {
  queueTimer: null,     // polling timer for /api/queue (runs only while something is active)
  queueSignature: '',   // last rendered queue, so an unchanged list is not rebuilt (and clicks kept)
  queueBusy: false,
};

/* ── DOM refs ──────────────────────────────────────────────── */
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

/* ── Navigation ────────────────────────────────────────────── */
$$('.nav-item').forEach((item) => {
  item.addEventListener('click', (e) => {
    e.preventDefault();
    const page = item.dataset.page;
    navigateTo(page);
    setSidebarOpen(false); // phones: picking a page closes the drawer
  });
});

/* Mobile drawer. Below 768px the sidebar is off-canvas; the hamburger, the backdrop,
   Escape and a resize back to desktop width all go through this one function. */
function setSidebarOpen(open) {
  const sidebar = $('#sidebar');
  const backdrop = $('#sidebar-backdrop');
  const toggle = $('#menu-toggle');
  if (!sidebar) return;
  sidebar.classList.toggle('open', open);
  if (backdrop) backdrop.classList.toggle('show', open);
  if (toggle) {
    toggle.setAttribute('aria-expanded', String(open));
    toggle.setAttribute('aria-label', open ? 'Close menu' : 'Open menu');
  }
  document.body.classList.toggle('menu-open', open);
}
(() => {
  const toggle = $('#menu-toggle');
  const backdrop = $('#sidebar-backdrop');
  if (toggle) toggle.addEventListener('click', () => setSidebarOpen(!$('#sidebar').classList.contains('open')));
  if (backdrop) backdrop.addEventListener('click', () => setSidebarOpen(false));
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') setSidebarOpen(false); });
  // Growing past phone width closes the drawer. Guarded: matchMedia is missing in some
  // embedded/test browsers and older Safari only has addListener - an unguarded call
  // here aborted the whole script.
  if (window.matchMedia) {
    const mq = window.matchMedia('(min-width: 769px)');
    const onChange = (e) => { if (e.matches) setSidebarOpen(false); };
    if (mq.addEventListener) mq.addEventListener('change', onChange);
    else if (mq.addListener) mq.addListener(onChange);
  }
})();

function navigateTo(page) {
  if (page !== 'logs') stopLogsTimer();
  // Nav items
  $$('.nav-item').forEach((n) => n.classList.toggle('active', n.dataset.page === page));
  // Pages
  $$('.page').forEach((p) => p.classList.remove('active'));
  $(`#page-${page}`).classList.add('active');

  // Opening Download clears only the URL box so the next link can be pasted.
  // Progress and log deliberately stay untouched: they show what happened last.
  if (page === 'download') { $('#url-input').value = ''; refreshQueue(); }
  if (page === 'videos') loadDownloads();
  if (page === 'audio') loadAudioFiles();
  if (page === 'settings') { loadSettingsForm(); loadStorage(); loadNetworkStatus(); loadHardware(); }
  if (page === 'about') loadAbout();
  if (page === 'logs') openLogsPage();
}

/* ── Settings ──────────────────────────────────────────────── */
async function loadSettings() {
  const res = await fetch('/api/settings');
  return res.json();
}

async function saveSettings(data) {
  await fetch('/api/settings', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  });
}

function loadSettingsForm() {
  loadSettings().then((s) => {
    $('#setting-yt-dlp').value = s.yt_dlp_path || '';
    $('#setting-ffmpeg').value = s.ffmpeg_path || '';
    $('#setting-node').value = s.node_path || '';
    $('#setting-format').value = s.default_format || '';
    $('#setting-output').value = s.output_template || '';
    $('#setting-subtitles').checked = s.subtitles;
    $('#setting-merge').checked = s.merge_output;
    $('#setting-postproc').value = s.postprocessor || 'none';
    $('#setting-download-location').value = s.download_location || 'downloads';
    $('#setting-host').value = s.host || '127.0.0.1';
    $('#setting-port').value = s.port || 5000;
    // Remember what was loaded so a restart can be flagged only when needed.
    _loadedNetwork = { host: String(s.host || '127.0.0.1'), port: String(s.port || 5000) };
    // Missing key means the default (on), not off.
    $('#setting-scrub-url').checked = s.ignore_url_parameters !== false;
    $('#setting-hw-accel').checked = !!s.hw_accel_enabled;
    _hwWanted = s.hw_encoder || '';
    renderHwEncoderOptions();
    // Logging is startup-only, so remember what was loaded to know when to nag.
    $('#setting-logging-enabled').checked = !!s.logging_enabled;
    $('#setting-log-level').value = s.log_level || 'info';
    $('#setting-log-dir').value = s.log_dir || 'logs';
    _loadedLogging = {
      enabled: !!s.logging_enabled,
      level: s.log_level || 'info',
      dir: s.log_dir || 'logs',
    };
    loadLoggingPanel();
  });
}

/* ── Storage panel (downloads location + free space) ───────── */
function formatGB(value) {
  if (value === null || value === undefined) return '—';
  return `${Number(value).toLocaleString(undefined, { maximumFractionDigits: 2 })} GB`;
}

async function loadStorage() {
  try {
    const res = await fetch('/api/storage');
    const s = await res.json();
    const pathEl = document.getElementById('storage-path');
    if (pathEl) pathEl.textContent = s.path || '—';
    const freeEl = document.getElementById('storage-free');
    if (freeEl) freeEl.textContent = s.free_gb === null ? '—' : `${formatGB(s.free_gb)} free`;
    const totalEl = document.getElementById('storage-total');
    if (totalEl) totalEl.textContent = s.total_gb === null ? '—' : formatGB(s.total_gb);
    const fill = document.getElementById('storage-bar-fill');
    if (fill && s.percent_used !== null && s.percent_used !== undefined) {
      fill.style.width = `${Math.min(s.percent_used, 100)}%`;
    }
    const hint = document.getElementById('storage-hint');
    if (hint) {
      if (s.exists === false) hint.textContent = 'Folder does not exist yet — it will be created on the first download.';
      else if (s.writable === false) hint.textContent = 'Warning: this folder is not writable by the app.';
      else if (s.percent_used !== null && s.percent_used !== undefined) hint.textContent = `${s.percent_used}% used`;
      else hint.textContent = '';
    }
  } catch (_) {
    /* panel keeps its placeholders */
  }
}

/* ── About page ────────────────────────────────────────────── */
function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

async function safeJson(path) {
  try {
    const res = await fetch(path);
    if (!res.ok) return { __status: res.status };
    const data = await res.json();
    if (data && typeof data === 'object') data.__status = res.status;
    return data;
  } catch (err) {
    return null;
  }
}

/* One row of a status list: name, version, and a pill that is green only when the
   thing was actually found and answered. Amber exists for the honest middle cases -
   "not tested yet" and "present but too old" - which are neither detected nor absent,
   and colouring them red would send someone off to fix something that is not broken. */
function statusRowHtml({ label, version, state, note, title }) {
  const cls = state === 'ok' ? 'status-ok' : (state === 'warn' ? 'status-warn' : 'status-bad');
  const text = state === 'ok' ? 'detected' : (state === 'warn' ? 'not usable' : 'not detected');
  return `<div class="status-row">`
    + `<span class="status-name">${escapeHtml(label)}</span>`
    + `<span class="status-version"${title ? ` title="${escapeHtml(title)}"` : ''}>${escapeHtml(version || '—')}</span>`
    + `<span class="status-pill ${cls}">${text}</span>`
    + (note ? `<span class="status-note">${escapeHtml(note)}</span>` : '')
    + `</div>`;
}

/* Binaries: yt-dlp, FFmpeg and Node.js. A green row is a binary that ran and printed
   its own version - "the file exists" is not enough, because a 2019 FFmpeg is present,
   runnable and useless for GPU encoding. */
function renderAboutBinaries(tools) {
  const box = document.getElementById('about-binaries');
  if (!box) return;
  const order = ['yt_dlp', 'ffmpeg', 'nodejs'];
  const rows = order.filter((key) => tools[key]).map((key) => {
    const tool = tools[key];
    // Node is tri-state: found, and new enough for YouTube, are two different facts.
    const state = !tool.found ? 'bad' : (key === 'nodejs' && tool.meets_minimum === false ? 'warn' : 'ok');
    return statusRowHtml({
      label: tool.label,
      version: tool.version,
      state,
      note: tool.note,
      title: tool.resolved || '',
    });
  });
  box.innerHTML = rows.join('') || '<p class="empty-state">Not reported by this build.</p>';
}

let _aboutPolling = false;

function aboutPageVisible() {
  const page = document.getElementById('page-about');
  return !!page && page.classList.contains('active');
}

/* Read-only view of hardware encoding. About never starts a probe: opening a page must
   not spawn test encodes (the same rule the Videos page follows with ?probe=0), and it no
   longer even offers a button that could. When nothing has been tested yet the row says
   exactly that and names where detection is actually started. */
function renderAboutHardware(data) {
  const box = document.getElementById('about-hardware');
  const progress = document.getElementById('about-hw-progress');
  if (!box) return;

  if (!data || (data.__status && data.__status !== 200)) {
    box.innerHTML = statusRowHtml({
      label: 'Hardware encoding',
      state: 'warn',
      note: data && data.__status
        ? `Not reported by this build (HTTP ${data.__status}) - restart the app`
        : 'The server did not answer.',
    });
    return;
  }

  const available = data.available || [];
  const results = data.results || [];
  const ffmpeg = (data.ffmpeg_version || '').replace(/^ffmpeg\s+version\s+/i, '')
    .split(/\s+Copyright/)[0].trim();

  if (progress) {
    progress.textContent = data.status === 'probing'
      ? `Testing encoders… ${(data.tested !== undefined ? data.tested : results.length)} of ${(data.candidates || []).length || '?'}`
      : (data.checked_at ? `Last tested ${data.checked_at}` : '');
  }

  if (data.status === 'idle') {
    box.innerHTML = statusRowHtml({
      label: 'Hardware encoding',
      state: 'warn',
      note: 'Not tested on this machine yet - press Re-detect on the Settings page to run a short real encode per encoder.',
    });
  } else if (data.status === 'probing') {
    box.innerHTML = statusRowHtml({
      label: 'Hardware encoding',
      state: 'warn',
      note: 'Testing encoders now…',
    });
  } else if (data.status === 'failed') {
    box.innerHTML = statusRowHtml({
      label: 'Hardware encoding',
      state: 'bad',
      note: `Detection failed: ${data.error || 'unknown error'}`,
    });
  } else if (!available.length) {
    // One honest red row, plus the server's own advice on which fix applies.
    box.innerHTML = statusRowHtml({
      label: 'Hardware encoding',
      state: 'bad',
      note: (data.ffmpeg_found === false
        ? 'No FFmpeg to test with.'
        : 'No hardware encoder answered on this machine.')
        + ((data.advice || []).length ? ` ${data.advice.join(' ')}` : ''),
    });
  } else {
    const rows = available.map((encoder) => {
      const item = results.find((entry) => entry.encoder === encoder) || { encoder };
      const detail = [item.device, item.filters, (item.args || []).join(' ')].filter(Boolean).join('  ');
      return statusRowHtml({
        label: `${encoder} — ${item.label || ''}`.trim(),
        version: data.selected === encoder ? `in use${data.selected_label ? ` (${data.selected_label})` : ''}` : 'available',
        state: 'ok',
        note: detail,
      });
    });
    box.innerHTML = rows.join('');
  }

  const hint = document.getElementById('about-hw-note');
  if (hint) hint.textContent = ffmpeg ? `FFmpeg under test: ${ffmpeg}` : '';
}

/* Poll a probe that started elsewhere (Settings' Re-detect, or a background ask) while the
   user is looking at About. Read-only requests only (?probe=0), so a poll can never restart
   detection, and it stops the moment the page is hidden - the same trap the Settings panel
   already guards. */
async function pollAboutHardware() {
  if (_aboutPolling) return;
  _aboutPolling = true;
  try {
    for (let attempt = 0; attempt < 120; attempt++) {
      const data = await safeJson('/api/hardware?probe=0');
      if (!data || (data.__status && data.__status !== 200)) return;
      renderAboutHardware(data);
      if (data.status !== 'probing') return;
      if (!aboutPageVisible()) return;
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  } finally {
    _aboutPolling = false;
  }
}

const _aboutRefreshBtn = document.getElementById('about-refresh');
if (_aboutRefreshBtn) {
  _aboutRefreshBtn.addEventListener('click', () => loadAbout());
}

async function loadAbout() {
  const grid = document.getElementById('about-details');
  if (!grid) return;
  grid.innerHTML = '<p class="empty-state">Loading&hellip;</p>';
  try {
    const res = await fetch('/api/about');
    if (!res.ok) {
      throw new Error(`server returned HTTP ${res.status}`);
    }
    const ctype = res.headers.get('content-type') || '';
    if (!ctype.includes('json')) {
      // A stale server process answering with HTML is the usual cause.
      throw new Error(`unexpected response type "${ctype || 'unknown'}"`);
    }
    const a = await res.json();

    document.getElementById('about-name').textContent = a.title || 'yt-dlp Portal';
    document.getElementById('about-version').textContent = `v${a.version}`;
    const licence = document.getElementById('about-license');
    if (licence) licence.textContent = a.license || '—';
    const link = document.getElementById('about-repo-link');
    if (link && a.repo_url) {
      link.href = a.repo_url;
      document.getElementById('about-repo-label').textContent = a.repo_url.replace('https://', '');
    }

    const modules = a.modules || {};
    const system = a.system || {};
    const paths = a.paths || {};
    const storage = a.storage || {};
    const net = a.network || null;

    renderAboutBinaries(a.binaries || {});
    renderAboutHardware(a.hardware || null);
    // A probe started elsewhere (Settings, or the Videos page's background ask) is
    // already running; follow it rather than freezing on "Testing…".
    if (a.hardware && a.hardware.status === 'probing') pollAboutHardware();

    const facts = document.getElementById('about-facts');
    if (facts) {
      facts.innerHTML = [
        ['Version', a.version ? `v${a.version}` : '—'],
        ['Licence', a.license || '—'],
        ['Repository', a.repo_url || '—'],
        ['Platform', [system.os, system.release, system.machine].filter(Boolean).join(' · ') || '—'],
      ].map(([k, v]) => `<div class="about-fact"><span class="about-key">${k}</span>`
        + `<span class="about-value">${escapeHtml(v)}</span></div>`).join('');
    }

    const rows = [
      ['Project', a.name || '—'],
      ['Python', a.python || '—'],
      ['Flask', modules.flask || '—'],
      ['python-dotenv', modules['python-dotenv'] || '—'],
      ['Werkzeug', modules.werkzeug || '—'],
      ['Node.js minimum', a.min_node_version || '—'],
      ['Project root', paths.project_root || '—'],
      ['Downloads', paths.downloads || '—'],
      ['Drive free / total', storage.free_gb === undefined ? '—' : `${formatGB(storage.free_gb)} / ${formatGB(storage.total_gb)}`],
      ['Settings file', a.env_file_found ? `${paths.env_file || '—'} (found)` : `${paths.env_file || '—'} — NOT FOUND; copy .env.example to .env`],
      ['File logging', a.logging ? (a.logging.file_active ? `${a.logging.file || '—'} · ${a.logging.level || '?'} · ${a.logging.current_size_kb || 0} KB` : `off — console only (${a.logging.level || '?'})`) : '—'],
      ['Serving now', window.location.origin],
      ['Configured bind', net ? `${net.configured_host}:${net.configured_port}` : '—'],
      ['Reachable URLs', net ? (net.urls_to_try || []).join(', ') : '—'],
    ];

    grid.innerHTML = rows.map(([k, v]) => `
      <div class="about-row">
        <span class="about-key">${k}</span>
        <span class="about-value">${escapeHtml(v)}</span>
      </div>`).join('');
  } catch (err) {
    // Say *why* rather than showing an empty card. A blank page that swallows its
    // own error was unfixable remotely: the report could not tell us whether the
    // browser, the build or the endpoint was at fault.
    const diag = await safeJson('/api/diag');
    const lines = [];
    lines.push(`<li>Requested <code>/api/about</code> from ${escapeHtml(window.location.origin)} — failed: ${escapeHtml(err && err.message || err)}</li>`);
    if (diag && !diag.__status) {
      lines.push(`<li>Server build <strong>v${escapeHtml(diag.version || '?')}</strong> · Python ${escapeHtml(diag.python || '?')} · ${escapeHtml(diag.os || '?')} ${escapeHtml(diag.os_release || '')}</li>`);
      lines.push(`<li>Project root ${escapeHtml(diag.project_root || '?')}</li>`);
      lines.push(`<li>Settings file ${escapeHtml(diag.env_file || '?')} — ${diag.env_found ? 'found' : 'NOT FOUND (copy .env.example to .env)'}${diag.stray_env_txt ? ' · a .env.txt exists, rename it' : ''}</li>`);
      lines.push(`<li>app.js last modified ${escapeHtml((diag.assets || {}).app_js || '?')} — if that predates your install, restart the app and hard-refresh</li>`);
    } else if (diag && diag.__status) {
      lines.push(`<li><code>/api/diag</code> also failed (HTTP ${diag.__status}) — the running process is an older build without this endpoint; restart it</li>`);
    } else {
      lines.push('<li>No answer from the server at all — it is not running, or you are pointed at the wrong address/port</li>');
    }
    const binaries = document.getElementById('about-binaries');
    if (binaries) binaries.innerHTML = '';
    const hardware = document.getElementById('about-hardware');
    if (hardware) hardware.innerHTML = '';
    grid.innerHTML = `
      <div class="about-error">
        <p class="about-error-title">About could not load</p>
        <ul class="about-error-list">${lines.join('')}</ul>
        <p class="about-error-hint">Open <code>/api/diag</code> in the browser for the same facts as JSON to share, with the log file's location and size included.</p>
      </div>`;
  }
}

$('#settings-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const data = {
    yt_dlp_path: $('#setting-yt-dlp').value.trim(),
    ffmpeg_path: $('#setting-ffmpeg').value.trim(),
    node_path: $('#setting-node').value.trim(),
    default_format: $('#setting-format').value.trim(),
    output_template: $('#setting-output').value.trim(),
    subtitles: $('#setting-subtitles').checked,
    merge_output: $('#setting-merge').checked,
    postprocessor: $('#setting-postproc').value,
    download_location: $('#setting-download-location').value.trim() || 'downloads',
    ignore_url_parameters: $('#setting-scrub-url').checked,
    hw_accel_enabled: $('#setting-hw-accel').checked,
    hw_encoder: $('#setting-hw-encoder').value,
    host: $('#setting-host').value.trim() || '127.0.0.1',
    port: $('#setting-port').value.trim() || '5000',
    logging_enabled: $('#setting-logging-enabled').checked,
    log_level: $('#setting-log-level').value,
    log_dir: $('#setting-log-dir').value.trim() || 'logs',
  };
  await saveSettings(data);
  const networkChanged = String(data.host) !== _loadedNetwork.host || String(data.port) !== _loadedNetwork.port;
  const loggingChanged = data.logging_enabled !== _loadedLogging.enabled
    || data.log_level !== _loadedLogging.level
    || data.log_dir !== _loadedLogging.dir;
  // Both groups are read once at startup; saying "saved!" while ignoring them is
  // how people conclude a setting "did nothing".
  const restartFor = [networkChanged && 'HOST/PORT', loggingChanged && 'logging']
    .filter(Boolean).join(' and ');
  showToast(restartFor ? `Settings saved — restart the app to apply ${restartFor}` : 'Settings saved!');
  // Reflect the new location/space. Binary status is read from About, which re-reads
  // Settings on every visit, so a corrected path needs no refresh here.
  loadStorage();
  loadNetworkStatus();
});

/* ── Browse Path Functionality ─────────────────────────────── */
let _loadedNetwork = { host: '', port: '' };
let _loadedLogging = { enabled: false, level: 'info', dir: 'logs' };

/* ── Logging panel (Settings) ────────────────────────────── */
// Reads /api/diag rather than guessing: it already reports where the log lives,
// how big it is and whether writing it succeeded.
async function loadLoggingPanel() {
  const statusEl = document.getElementById('log-status');
  if (!statusEl) return;
  const data = await safeJson('/api/diag');
  const info = (data && data.logging) || null;
  const fileEl = document.getElementById('log-file');
  const hintEl = document.getElementById('log-hint');
  if (!info) {
    statusEl.textContent = 'Not reported by this build';
    statusEl.className = 'storage-value hw-neutral';
    return;
  }
  if (info.enabled) {
    statusEl.textContent = info.file_active
      ? `On — ${info.level}, rolls at ${info.max_mb} MB × ${info.backup_count + 1}`
      : `Requested but not writing${info.file_off_reason ? ` (${info.file_off_reason})` : ''}`;
    statusEl.className = info.file_active ? 'storage-value hw-ok' : 'storage-value hw-bad';
  } else {
    statusEl.textContent = 'Off — console output only';
    statusEl.className = 'storage-value hw-neutral';
  }
  if (fileEl) {
    fileEl.textContent = info.enabled
      ? `${info.file} · ${info.current_size_kb} KB of ${info.total_cap_mb} MB`
      : info.file || '—';
  }
  if (hintEl) {
    hintEl.textContent = 'Changing any logging setting needs a restart — handlers are wired up once at startup.'
      + ((info.level_requested && info.level_requested !== info.level)
        ? ` LOG_LEVEL "${info.level_requested}" was not understood; running at ${info.level}.` : '');
  }
}

/* ── Network status panel (Settings) ─────────────────────── */
async function loadNetworkStatus() {
  const current = document.getElementById('network-current');
  const configured = document.getElementById('network-configured');
  const hint = document.getElementById('network-hint');
  if (!current || !configured || !hint) return;
  // Wherever the page was loaded from is by definition reachable right now.
  current.textContent = window.location.origin;
  try {
    const res = await fetch('/api/network');
    const n = await res.json();
    configured.textContent = `${n.configured_host}:${n.configured_port}`;
    const lines = [];
    if (n.bound_to_one_interface && n.configured_host !== '127.0.0.1') {
      lines.push(`Bound to ${n.configured_host} only — http://127.0.0.1:${n.configured_port} will not answer. Use 0.0.0.0 to listen on every interface.`);
    } else if (n.configured_host === '0.0.0.0') {
      lines.push(`Listening on all interfaces. From another device try: ${(n.urls_to_try || []).filter((u) => !u.includes('127.0.0.1') && !u.includes('localhost')).join(', ') || '(no LAN address detected)'}`);
      lines.push('If it still will not load, allow the port in Windows Defender Firewall (an inbound rule for TCP ' + n.configured_port + ').');
    } else {
      lines.push('Localhost only. Set HOST to 0.0.0.0 to reach this page from other devices.');
    }
    hint.textContent = lines.join(' ');
  } catch (_) {
    configured.textContent = '—';
  }
}

/* ── Hardware acceleration panel (Settings) ──────────────── */
// Detection runs real test encodes, so it takes a second or two and reports
// "probing" until it is done; this polls instead of blocking the page.
let _hwReport = null;
let _hwWanted = '';
let _hwPolling = false;
let _hwOptionKey = null;

/* Nothing about the panel may be rewritten on a timer: replacing the row list
   every poll tick made the Settings page appear to refresh endlessly while a slow
   probe ran, which reads as broken even though the data underneath is fine. Each
   response is fingerprinted, and identical content is simply left alone. */
let _hwSignature = '';
let _hwLastFfmpeg = '';

function hwClearRows() {
  _hwRenderedEncoders.clear();
  const list = document.getElementById('hw-details');
  if (list) list.innerHTML = '';
}

/* What the Videos page is allowed to offer. MP4 and WebM conversions always
   re-encode, so without a GPU encoder they mean minutes of CPU work on a laptop;
   MKV is a remux and stays available regardless. Read-only (?probe=0): opening a
   file list must never start test encodes. */
let _hwCapability = { known: false, available: [] };
let _hwRefreshed = false;

async function loadHwCapability() {
  const data = await safeJson('/api/hardware?probe=0');
  // safeJson tags successful bodies too, so only a non-200 counts as a failure.
  if (!data || (data.__status && data.__status !== 200)) return _hwCapability;
  _hwCapability = {
    known: data.status === 'ready',
    available: data.available || [],
  };
  // Nothing has ever been probed (fresh server, nobody opened Settings). Ask for a
  // probe in the background rather than blocking the file list on it: this page must
  // still render now, and the next visit will know the answer.
  if (data.status === 'idle') fetch('/api/hardware').catch(() => {});
  return _hwCapability;
}

function hwPageVisible() {
  const page = document.getElementById('page-settings');
  return !!page && page.classList.contains('active');
}

function hwSignature(data) {
  return JSON.stringify([
    data.status, data.tested, data.pending, data.selected, data.enabled,
    data.available || [], (data.results || []).map((item) => [
      item.encoder, item.usable ? 1 : 0, item.reason || '', (item.args || []).join(' '),
    ]),
  ]);
}

/* One detection run per action - never one detection run per poll.

   The bug this fixes: `loadHardware(true)` re-sent `?refresh=1` on every tick of its own wait
   loop. The first tick started a probe, the next read answered "ready", and the tick after
   that asked for a *fresh* probe again - so pressing Re-detect once (or opening Settings at
   the wrong moment) probed the machine over and over until the page was left. A refresh is
   therefore requested **once**, and everything after it reads with `?probe=0`, which cannot
   start a probe server-side either. */
const HW_WATCH_LIMIT = 120;   // seconds to watch one run before giving up on it
let _hwWatchLimit = HW_WATCH_LIMIT;

async function loadHardware(refresh = false) {
  const statusEl = document.getElementById('hw-status');
  if (!statusEl) return null;
  if (_hwPolling) return _hwReport;   // one watcher at a time, whatever the UI does
  _hwPolling = true;
  if (refresh) {
    // A fresh run must not inherit the previous one's rows, or append-only
    // rendering would silently keep stale verdicts on screen.
    _hwSignature = '';
    _hwLastFfmpeg = '';
    hwClearRows();
  }
  try {
    let data = await safeJson('/api/hardware' + (refresh ? '?refresh=1' : ''));
    if (!data) {
      statusEl.textContent = 'Detection unavailable (server not reachable)';
      statusEl.className = 'storage-value hw-bad';
      return null;
    }
    if (data.__status && data.__status !== 200) {
      // An older build has no /api/hardware at all; that is the answer itself.
      statusEl.textContent = `Not reported by this build (HTTP ${data.__status})`;
      statusEl.className = 'storage-value hw-neutral';
      return null;
    }
    _hwReport = data;
    // Detection runs real test encodes, so it can take tens of seconds - on Windows once
    // drivers load, longer. Watching patiently is what keeps the panel from reading as hung.
    if (data.status === 'probing') data = await hwFollowProbe(data);
    return renderHardwareState(data);
  } finally {
    _hwPolling = false;
    hwSetRedetectBusy(false);
  }
}

/* Watch a run that is already going, by reading only. It stops when the run answers, when the
   page is hidden (leaving Settings is not a reason to keep asking the server), or at the watch
   limit - and it never sends ?refresh=1, so following can never be what re-starts detection. */
async function hwFollowProbe(data) {
  hwSetRedetectBusy(true);
  for (let attempt = 0; attempt < _hwWatchLimit; attempt++) {
    if (!hwPageVisible()) return data;
    await new Promise((resolve) => setTimeout(resolve, 1000));
    renderHardwareState(data);      // show what this run has already decided
    const next = await safeJson('/api/hardware?probe=0');
    if (!next || (next.__status && next.__status !== 200)) return data;
    _hwReport = next;
    if (next.status !== 'probing') return next;
    data = next;
  }
  return data;
}

/* Draw whatever state we were given. Rows are only rewritten when the answer actually changed,
   and the switch is only made meaningful once detection has finished. */
function renderHardwareState(data) {
  if (!data) return null;
  // A different binary under test means a different answer sheet: drop the old
  // rows rather than appending new ones beneath stale verdicts.
  if (data.ffmpeg_resolved && data.ffmpeg_resolved !== _hwLastFfmpeg) {
    _hwLastFfmpeg = data.ffmpeg_resolved;
    hwClearRows();
  }
  const signature = hwSignature(data);
  if (signature !== _hwSignature) {
    _hwSignature = signature;
    renderHardwarePanel(data);
    renderHwEncoderOptions();
  }
  if (data.status !== 'probing') {
    // Detection finished: the switch is only meaningful if something answered.
    hwSetSwitchAvailable((data.available || []).length > 0);
  }
  return data;
}

/* While a run is being watched, Re-detect says so and cannot be pressed again - a second press
   during a probe is what used to stack detection runs on top of each other. */
function hwSetRedetectBusy(busy) {
  const btn = document.getElementById('hw-redetect');
  if (!btn) return;
  btn.disabled = busy;
  btn.textContent = busy ? 'Testing\u2026' : 'Re-detect';
}

function renderHwEncoderOptions() {
  const select = document.getElementById('setting-hw-encoder');
  if (!select) return;
  const available = (_hwReport && _hwReport.available) || [];
  // Rebuilding the list on every poll would discard a choice the user has just
  // made but not saved, so only rebuild when the offer itself changed.
  const key = `${_hwWanted}|${available.join(',')}`;
  if (key === _hwOptionKey) return;
  _hwOptionKey = key;
  const previous = _hwWanted || select.value || '';
  select.innerHTML = '';

  const auto = document.createElement('option');
  auto.value = '';
  auto.textContent = available.length
    ? `Auto — ${available[0]} first`
    : 'Auto — best available';
  select.appendChild(auto);

  available.forEach((encoder) => {
    const result = ((_hwReport && _hwReport.results) || [])
      .find((item) => item.encoder === encoder) || {};
    const option = document.createElement('option');
    option.value = encoder;
    option.textContent = `${encoder} — ${result.label || encoder}`;
    select.appendChild(option);
  });

  // A saved choice from another machine is kept visible but marked, rather than
  // silently reverting to Auto on save.
  if (previous && !available.includes(previous)) {
    const stale = document.createElement('option');
    stale.value = previous;
    stale.textContent = `${previous} — not available on this machine`;
    select.appendChild(stale);
  }
  if (previous) select.value = previous;
}

const _hwRenderedEncoders = new Set();

function hwAppendRows(listEl, results) {
  if (!listEl) return;
  results.forEach((item) => {
    if (!item || !item.encoder || _hwRenderedEncoders.has(item.encoder)) return;
    _hwRenderedEncoders.add(item.encoder);
    listEl.insertAdjacentHTML('beforeend', hwRowHtml(item));
  });
}

/* "unusable" alone cannot be acted on. Naming the kind of no tells the user
   whether to pass a device through, update a driver, or just leave it alone. */
const HW_KIND_LABELS = {
  driver_refused: 'driver refused',
  device_missing: 'no device',
  session_failed: 'no frames',
  timeout: 'timed out',
  arguments: 'no working flags',
};

function hwRowHtml(item) {
  const state = item.usable ? 'detected' : (HW_KIND_LABELS[item.kind] || 'unusable');
  let detail = item.usable ? 'test encode succeeded' : escapeHtml(item.reason || '');
  if (item.usable) {
    // Which device chain and which flags opened the encoder answers "is it really
    // using my GPU, and with what settings?" without a command line nearby. QSV on
    // Windows in particular only works over one of several possible chains.
    const parts = [];
    if (item.device) parts.push(item.device);
    if (item.filters) parts.push(item.filters);
    if (item.args && item.args.length) parts.push(item.args.join(' '));
    if (parts.length) detail += ` \u2014 ${escapeHtml(parts.join('  '))}`;
  }
  return `<li class="hw-item ${item.usable ? 'hw-ok' : 'hw-bad'}">`
    + `<span class="hw-name">${escapeHtml(item.encoder)}</span>`
    + `<span class="hw-family">${escapeHtml(item.label || '')}</span>`
    + `<span class="hw-state">${state}</span>`
    + `<span class="hw-reason">${detail}</span></li>`;
}

function renderHardwarePanel(data) {
  const statusEl = document.getElementById('hw-status');
  const ffmpegEl = document.getElementById('hw-ffmpeg');
  const detailsEl = document.getElementById('hw-details');
  const hintEl = document.getElementById('hw-hint');
  if (!statusEl) return;

  if (ffmpegEl) {
    // The version is the useful fact (it decides which presets exist and whether the
    // NVENC API matches the driver). The absolute path is not — nobody acts on it.
    const version = (data.ffmpeg_version || '').replace(/^ffmpeg\s+version\s+/i, '').split(/\s+Copyright/)[0].trim();
    if (data.ffmpeg_found === false) {
      ffmpegEl.textContent = 'FFmpeg \u2014 not detected';
      ffmpegEl.className = 'storage-value hw-bad';
      ffmpegEl.title = data.error || '';
    } else {
      ffmpegEl.textContent = `FFmpeg ${version || '\u2014'} \u2014 detected`;
      ffmpegEl.className = 'storage-value hw-ok';
      ffmpegEl.title = data.ffmpeg_resolved || '';
    }
  }

  const results = data.results || [];

  if (data.status === 'probing') {
    const total = (data.candidates || []).length;
    const done = data.tested !== undefined ? data.tested : results.length;
    statusEl.textContent = total
      ? `Testing encoders\u2026 ${done} of ${total}`
      : 'Testing encoders\u2026';
    statusEl.className = 'storage-value hw-neutral';
    // Only successes are listed; a wall of "unusable" rows says nothing anyone can
    // act on. Rows already drawn are left alone rather than rewritten each tick.
    hwAppendRows(detailsEl, results.filter((item) => item.usable));
    if (hintEl) {
      hintEl.textContent = 'Each encoder is decided by running a short real encode, not by reading a feature list.'
        + (results.some((item) => item.usable)
          ? ` Already usable: ${results.filter((i) => i.usable).map((i) => i.encoder).join(', ')}.`
          : '');
    }
    return;
  }

  if (data.status === 'failed') {
    statusEl.textContent = `Detection failed: ${data.error || 'unknown error'}`;
    statusEl.className = 'storage-value hw-bad';
    return;
  }

  const available = data.available || [];

  if (!available.length) {
    // One honest line instead of a list of failures, and the switch is taken out of
    // reach: offering a box that cannot do anything is how people end up with GPU
    // encoding "enabled" on a machine that will never use it.
    statusEl.textContent = data.ffmpeg_found === false
      ? 'GPU acceleration \u2014 not detected (FFmpeg missing)'
      : 'GPU acceleration \u2014 not detected';
    statusEl.className = 'storage-value hw-bad';
    hwShowNotDetected(detailsEl);
    hwSetSwitchAvailable(false);
  } else if (data.selected) {
    statusEl.textContent = `Available \u2014 using ${data.selected} (${data.selected_label})`;
    statusEl.className = 'storage-value hw-ok';
  } else {
    statusEl.textContent = `Available \u2014 ${available.length} encoder(s), switching is off`;
    statusEl.className = 'storage-value hw-neutral';
  }

  if (available.length) {
    hwAppendRows(detailsEl, available.map((enc) =>
      (results.find((item) => item.encoder === enc) || { encoder: enc, usable: true })));
    hwSetSwitchAvailable(true);
  }

  if (hintEl) {
    // The server classifies failures, because "no GPU" and "the driver refused the
    // session FFmpeg asked for" need opposite fixes and only the probe output can
    // tell them apart.
    const notes = (data.advice || []).slice();
    if (available.length && !data.enabled) {
      notes.unshift('Tick the box above and Save Settings to use one.');
    }
    if (!notes.length && !available.length && results.length) {
      notes.push('Every candidate was refused by this FFmpeg build; conversions stay on libx264.');
    }
    notes.push(data.audio_note || '');
    // Say why a backend is missing from the list instead of letting its absence
    // look like another failure.
    const skipped = data.skipped_families || [];
    if (skipped.length) {
      notes.push(`Not offered on this system: ${skipped.map((s) => `${s.label} (${s.reason})`).join(', ')}.`);
    }
    if (data.render_nodes && data.render_nodes.length) {
      notes.push(`DRM render nodes: ${data.render_nodes.join(', ')}.`);
    }
    hintEl.textContent = notes.filter(Boolean).join(' ');
  }
}

function hwShowNotDetected(listEl) {
  if (!listEl) return;
  listEl.innerHTML = '<li class="hw-item hw-bad hw-none">'
    + '<span class="hw-name">GPU acceleration</span>'
    + '<span class="hw-family">no hardware encoder answered on this machine</span>'
    + '<span class="hw-state">not detected</span></li>';
  _hwRenderedEncoders.add('__none__');
}

/* Enable/disable + fade the "Use the GPU..." switch as one unit. A checkbox that is
   merely unchecked still invites ticking when there is nothing to tick it for. */
function hwSetSwitchAvailable(available) {
  const box = document.getElementById('setting-hw-accel');
  const select = document.getElementById('setting-hw-encoder');
  const group = box && box.closest('.checkbox-group');
  if (box) {
    box.disabled = !available;
    if (!available) box.checked = false;
  }
  if (group) group.classList.toggle('hw-disabled', !available);
  if (select) select.disabled = !available;
  _hwUsable = !!available;
}

let _hwUsable = false;

const _hwRedetectBtn = document.getElementById('hw-redetect');
if (_hwRedetectBtn) {
  _hwRedetectBtn.addEventListener('click', () => loadHardware(true));
}

let currentBrowseTarget = null;
let browseState = { current: '', parent: null, atRoot: true, executablesOnly: true };

// Fields that should only offer runnable binaries.
const BINARY_FIELDS = ['setting-yt-dlp', 'setting-ffmpeg', 'setting-node'];

async function browsePath(inputId, mode) {
  currentBrowseTarget = inputId;
  // 'directory' mode is used by the downloads-location field: nothing is filtered
  // and the footer offers the folder you are currently looking at.
  browseState.selectDirectory = mode === 'directory' ||
    (!mode && inputId === 'setting-download-location');
  browseState.executablesOnly = !browseState.selectDirectory &&
    BINARY_FIELDS.includes(inputId);
  document.getElementById('browse-select-folder-btn').style.display =
    browseState.selectDirectory ? '' : 'none';
  document.getElementById('browse-modal').classList.add('show');
  // Empty path => server returns its own top level (drives on Windows, / elsewhere).
  await loadDirectoryContents('');
}

async function loadDirectoryContents(path) {
  const fileList = document.getElementById('browse-file-list');
  fileList.innerHTML = '<p class="empty-state">Loading&hellip;</p>';

  const params = new URLSearchParams();
  if (path) params.set('path', path);
  if (browseState.executablesOnly) params.set('executables_only', '1');

  try {
    const res = await fetch(`/api/browse-directory?${params.toString()}`);
    const data = await res.json();

    if (data.error) {
      showToast(data.error, 'error');
      fileList.innerHTML = `<p class="empty-state">${escapeHtml(data.error)}</p>`;
      return;
    }

    browseState.current = data.current || '';
    browseState.parent = data.parent ?? null;
    browseState.atRoot = !!data.at_root;

    // Reflect where we are in both the label and the editable box.
    const label = document.getElementById('browse-current-path');
    label.textContent = browseState.current || '(select a location)';
    const pathInput = document.getElementById('browse-path-input');
    if (pathInput !== document.activeElement) pathInput.value = browseState.current;

    renderBrowseEntries(data);
  } catch (err) {
    showToast('Error browsing directory', 'error');
    fileList.innerHTML = '<p class="empty-state">Could not read this folder.</p>';
  }
}

function renderBrowseEntries(data) {
  const fileList = document.getElementById('browse-file-list');
  fileList.innerHTML = '';

  // Up-level control, unless the server says we are already at a root.
  if (!browseState.atRoot) {
    const up = makeBrowseRow('..', true, browseState.parent ?? '');
    up.classList.add('is-up');
    up.addEventListener('click', () => loadDirectoryContents(browseState.parent));
    fileList.appendChild(up);
  }

  (data.directories || []).forEach((item) => {
    const row = makeBrowseRow(item.name, true, item.path);
    row.addEventListener('click', () => loadDirectoryContents(item.path));
    fileList.appendChild(row);
  });

  (data.files || []).forEach((item) => {
    const row = makeBrowseRow(item.name, false, item.path, formatSize(item.size || 0));
    row.addEventListener('click', () => selectFile(item.path));
    fileList.appendChild(row);
  });

  if (!fileList.children.length) {
    fileList.innerHTML = '<p class="empty-state">This folder is empty.</p>';
  }
}

function makeBrowseRow(name, isDir, fullPath, meta = '') {
  const item = document.createElement('div');
  item.className = `browse-file-item${isDir ? ' is-dir' : ''}`;
  item.title = fullPath;

  const icon = document.createElement('span');
  icon.className = 'browse-file-icon';
  icon.textContent = isDir ? '📁' : '📄';

  const nameSpan = document.createElement('span');
  nameSpan.className = 'browse-file-name';
  nameSpan.textContent = name;

  item.appendChild(icon);
  item.appendChild(nameSpan);

  if (meta) {
    const sizeSpan = document.createElement('span');
    sizeSpan.className = 'browse-file-meta';
    sizeSpan.textContent = meta;
    item.appendChild(sizeSpan);
  }

  return item;
}

function selectFile(filePath) {
  if (currentBrowseTarget) {
    $(`#${currentBrowseTarget}`).value = filePath;
  }
  closeModal();
}

function selectCurrentFolder() {
  if (!currentBrowseTarget || !browseState.current) {
    showToast('Pick a folder first', 'error');
    return;
  }
  $(`#${currentBrowseTarget}`).value = browseState.current;
  closeModal();
}

function closeModal() {
  document.getElementById('browse-modal').classList.remove('show');
  currentBrowseTarget = null;
}

// Jump straight to a typed/pasted path (handy for deep Windows paths).
document.addEventListener('DOMContentLoaded', () => {
  const goBtn = document.getElementById('browse-path-go');
  if (goBtn) {
    goBtn.addEventListener('click', () => {
      const value = document.getElementById('browse-path-input').value.trim();
      loadDirectoryContents(value);
    });
  }
  const input = document.getElementById('browse-path-input');
  if (input) {
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        loadDirectoryContents(input.value.trim());
      }
    });
  }
});

// Close modal when clicking the backdrop
document.addEventListener('click', (e) => {
  const modal = document.getElementById('browse-modal');
  if (modal && e.target === modal) closeModal();
});

// Close modals with Escape key
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    closeModal();
    if (document.getElementById('confirm-modal')?.classList.contains('show')) resolveConfirm(false);
  }
});

/* ── Download Page sync ────────────────────────────────────── */
function syncPageControlsFromSettings(s) {
  // Quality dropdown
  const qSel = $('#quality-select');
  const fmt = s.default_format || 'bestvideo+bestaudio/best';
  // Map format to quality option
  const map = {
    'bestvideo+bestaudio/best': 0,
    'mp4': 1,
    'webm': 2,
    'wav': 3,
    'mp3': 4,
  };
  qSel.selectedIndex = map[fmt] ?? 0;

  // Post-processor
  $('#postprocessor-select').value = s.postprocessor || 'mkv';
  $('#subtitles-check').checked = s.subtitles;
  $('#merge-check').checked = s.merge_output;
}

/* ── URL Validation ────────────────────────────────────────── */
function isUrlValid(url) {
  try {
    new URL(url);
    return true;
  } catch (_) {
    return false;
  }
}

$('#url-input').addEventListener('input', () => {
  const url = $('#url-input').value.trim();
  const valid = isUrlValid(url);
  $('#start-btn').disabled = !valid;
});

/* ── Start Download ────────────────────────────────────────── */
$('#start-btn').addEventListener('click', startDownload);

async function startDownload() {
  const url = $('#url-input').value.trim();
  if (!url) {
    showToast('Please enter a URL', 'error');
    return;
  }

  // Gather options
  const qualityMap = {
    0: 'bestvideo+bestaudio/best',
    1: 'bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best',
    2: 'bestvideo[ext=webm]+bestaudio[ext=webm]/best[ext=webm]/best',
    3: 'wav',
    4: 'mp3',
  };
  const postProcMap = { none: 'none', mp4: 'mp4', mkv: 'mkv', audio: 'audio' };

  const settings = {
    default_format: qualityMap[$('#quality-select').selectedIndex] ?? qualityMap[0],
    postprocessor: postProcMap[$('#postprocessor-select').value] ?? 'none',
    subtitles: $('#subtitles-check').checked,
    merge_output: $('#merge-check').checked,
  };

  // Save these as defaults
  await saveSettings(settings);

  // Add to the queue. The server runs downloads one at a time; the options chosen above
  // are captured with this entry, so changing them for the next video leaves it alone.
  try {
    const res = await fetch('/api/download', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url }),
    });
    const json = await res.json();
    if (json.error) throw new Error(json.error);

    if (json.scrubbed) showToast(`URL trimmed to ${json.url}`);
    showToast(json.queued ? `Added to the queue (${json.ahead} ahead)` : 'Download started');
    $('#url-input').value = '';          // ready for the next link
    $('#start-btn').disabled = true;
    refreshQueue();
    startQueuePolling();
  } catch (err) {
    showToast(err.message, 'error');
  }
}

/* ── Queue + current download ──────────────────────────────── */
function startQueuePolling() {
  if (!state.queueTimer) state.queueTimer = setInterval(refreshQueue, 1500);
}

function stopQueuePolling() {
  if (state.queueTimer) clearInterval(state.queueTimer);
  state.queueTimer = null;
}

async function refreshQueue() {
  if (state.queueBusy) return;           // never stack requests on a slow server
  state.queueBusy = true;
  try {
    const res = await fetch('/api/queue');
    const snap = await res.json();
    renderQueue(snap.waiting || []);
    renderCurrent(snap.current);
    // Poll while anything is running or waiting; once idle, one last render is enough.
    if (snap.busy || (snap.waiting || []).length) startQueuePolling();
    else stopQueuePolling();
  } catch (_) {
    stopQueuePolling();
  } finally {
    state.queueBusy = false;
  }
}

function renderQueue(waiting) {
  const area = $('#queue-area');
  area.classList.toggle('hidden', waiting.length === 0);
  const sig = JSON.stringify(waiting.map((w) => [w.job_id, w.status, w.position]));
  if (sig === state.queueSignature) return;
  state.queueSignature = sig;

  const paused = waiting.filter((w) => w.status === 'paused').length;
  $('#queue-count').textContent =
    `${waiting.length} waiting` + (paused ? ` · ${paused} paused` : '');

  $('#queue-list').innerHTML = waiting.map((w) => {
    const isPaused = w.status === 'paused';
    const pauseBtn = isPaused
      ? `<button type="button" class="btn btn-sm queue-btn" data-action="resume" data-id="${escapeHtml(w.job_id)}" title="Resume" aria-label="Resume">
           <svg class="btn-icon" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg><span class="queue-btn-label">Resume</span></button>`
      : `<button type="button" class="btn btn-sm queue-btn" data-action="pause" data-id="${escapeHtml(w.job_id)}" title="Pause" aria-label="Pause">
           <svg class="btn-icon" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/></svg><span class="queue-btn-label">Pause</span></button>`;
    return `<div class="queue-item${isPaused ? ' paused' : ''}">
      <span class="queue-pos">${w.position}</span>
      <div class="queue-main">
        <span class="queue-url" title="${escapeHtml(w.url)}">${escapeHtml(w.url)}</span>
        ${isPaused ? '<span class="badge badge-paused">Paused</span>' : '<span class="badge badge-queued">Queued</span>'}
      </div>
      <div class="queue-actions">
        ${pauseBtn}
        <button type="button" class="btn btn-sm btn-danger queue-btn" data-action="cancel" data-id="${escapeHtml(w.job_id)}" title="Cancel" aria-label="Cancel">
          <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg><span class="queue-btn-label">Cancel</span></button>
      </div>
    </div>`;
  }).join('');
}

function renderCurrent(job) {
  const area = $('#progress-area');
  if (!job) { area.classList.add('hidden'); state.currentJobId = null; return; }
  area.classList.remove('hidden');
  state.currentJobId = job.job_id;

  updateStatusBadge(job.status);
  setProgress(job.progress || 0);
  $('#progress-url').textContent = job.url || '';
  $('#progress-url').title = job.url || '';
  const text = job.log || '';
  const final = job.message && job.status !== 'running' ? `\n\n${job.message}` : '';
  $('#log-area').textContent = (text + final).trim() || 'Starting…';
  // Cancel is offered only while this download is actually running.
  $('#cancel-download-btn').classList.toggle('hidden', job.status !== 'running');
}

async function queueAction(action, jobId) {
  const urls = {
    pause: `/api/queue/${jobId}/pause`,
    resume: `/api/queue/${jobId}/resume`,
    cancel: `/api/cancel/${jobId}`,
  };
  try {
    const res = await fetch(urls[action], { method: 'POST' });
    const json = await res.json();
    if (json.error && !res.ok) throw new Error(json.error);
    if (action === 'cancel') showToast(json.message || 'Cancelled');
  } catch (err) {
    showToast(err.message, 'error');
  }
  state.queueSignature = '';             // force a redraw with the new state
  await refreshQueue();
  startQueuePolling();
}

$('#queue-list').addEventListener('click', (e) => {
  const btn = e.target.closest('[data-action]');
  if (btn) queueAction(btn.dataset.action, btn.dataset.id);
});

$('#cancel-download-btn').addEventListener('click', async () => {
  const jobId = state.currentJobId;
  if (!jobId) return;
  const confirmed = await showConfirmModal('Cancel this download?', [], {
    lead: 'The download stops and anything fetched so far is deleted. An earlier copy of this video, if there is one, is kept.',
    warning: '',
    okLabel: 'Cancel download',
    cancelLabel: 'Keep downloading',
  });
  if (confirmed) queueAction('cancel', jobId);
});

function updateStatusBadge(status) {
  const badge = $('#status-badge');
  badge.className = 'badge';
  const labels = {
    pending: 'Pending', queued: 'Queued', paused: 'Paused', running: 'Downloading',
    completed: 'Completed', failed: 'Failed', cancelled: 'Cancelled',
  };
  badge.textContent = labels[status] || status;
  badge.classList.add(`badge-${status}`);
}

function setProgress(pct) {
  $('#progress-bar').style.width = `${Math.min(pct, 100)}%`;
  $('#progress-text').textContent = `${Math.min(pct, 100)}%`;
}

refreshQueue();  // page load: pick up a download/queue already in progress

/* ── Downloads List ────────────────────────────────────────── */
let selectedFiles = new Set();

// Ask the server for each file's audio bitrate once, so Videos and Audio can both
// show it in the Type / Bitrate column without hammering ffprobe serially.
async function fetchBitrates(names) {
  const map = {};
  await Promise.all(names.map(async (name) => {
    try {
      const res = await fetch(`/api/file-info?filename=${encodeURIComponent(name)}`);
      const data = await res.json();
      if (data && data.bitrate) map[name] = data.bitrate;
    } catch (_) {
      /* leave unknown */
    }
  }));
  return map;
}

// Video file extensions
const VIDEO_EXTENSIONS = ['mp4', 'mkv', 'webm', 'avi', 'mov', 'wmv', 'flv', 'm4v'];

function isVideoFile(filename) {
  const ext = filename.split('.').pop().toLowerCase();
  return VIDEO_EXTENSIONS.includes(ext);
}

async function loadDownloads() {
  try {
    // Read-only capability check first, so the menu is built right rather than
    // corrected after it appears.
    if (!_hwCapability.known) await loadHwCapability();
    const res = await fetch('/api/downloads');
    const files = await res.json();
    const list = $('#downloads-list');
    selectedFiles.clear();
    updateBulkBar();

    // Filter only video files
    const videoFiles = files.filter(f => isVideoFile(f.name));

    if (!videoFiles.length) {
      list.innerHTML = '<p class="empty-state">No video files yet.</p>';
      return;
    }

    // Audio bitrate for the Type / Bitrate column (same probe the Audio page uses).
    const bitrateMap = await fetchBitrates(videoFiles.map((f) => f.name));

    list.innerHTML = videoFiles.map((f) => {
      const ext = f.name.split('.').pop().toUpperCase();
      const size = formatSize(f.size);
      const date = new Date(f.modified * 1000).toLocaleDateString();
      const encodedName = encodeURIComponent(f.name);
      const badgeClass = getFileBadgeClass(ext.toLowerCase());
      const bitrate = bitrateMap[f.name];
      
      return `
        <div class="file-item" data-filename="${escapeHtml(f.name)}">
          <div class="col-select">
            <input type="checkbox" class="file-checkbox" data-filename="${escapeHtml(f.name)}"/>
          </div>
          <div class="col-name">
            <span class="file-name" title="${escapeHtml(f.name)}">${escapeHtml(f.name)}</span>
          </div>
          <div class="col-type">
            <div class="audio-file-type">
              <span class="file-type-badge ${badgeClass}">${ext}</span>
              ${bitrate ? `<span class="audio-bitrate">${formatBitrate(bitrate)}</span>` : '<span class="audio-bitrate bitrate-unknown">—</span>'}
            </div>
          </div>
          <div class="col-date">${date}</div>
          <div class="col-size">${size}</div>
          <div class="col-actions">
            <a href="/download/${encodedName}" class="btn btn-sm" title="Download">
              <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
                <polyline points="7 10 12 15 17 10"/>
                <line x1="12" y1="15" x2="12" y2="3"/>
              </svg>
            </a>
            <button class="btn btn-sm btn-play-file" data-filename="${escapeHtml(f.name)}" title="Play">
              <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                <polygon points="5 3 19 12 5 21 5 3"/>
              </svg>
            </button>
            <div class="convert-dropdown">
              <button class="btn btn-sm convert-btn" title="Convert format">
                <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                  <polyline points="23 4 23 10 17 10"/>
                  <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/>
                </svg>
              </button>
              <div class="convert-menu">
                <div class="convert-option" data-format="mp4">MP4</div>
                <div class="convert-option" data-format="mkv">MKV</div>
                <div class="convert-option" data-format="webm">WEBM</div>
                <div class="convert-option" data-format="mp3">MP3</div>
                <div class="convert-option" data-format="wav">WAV</div>
                <div class="convert-option" data-format="flac">FLAC</div>
                <div class="convert-option" data-format="aac">AAC</div>
              </div>
            </div>
          </div>
        </div>`;
    }).join('');

    // Attach checkbox listeners
    list.querySelectorAll('.file-checkbox').forEach((cb) => {
      cb.addEventListener('change', onFileCheckboxChange);
    });

    /* MP4 and WebM conversions always re-encode; with no hardware encoder detected
       that is minutes of CPU work for a container change nobody asked for. MKV is a
       remux and stays offered either way. Gated only once detection has answered, so
       an un-probed server keeps offering everything rather than removing features on a
       guess. */
    if (!_hwCapability.known && !_hwRefreshed) {
      // Detection is running in the background; redraw the list once when it lands,
      // but only ever once per page load so this cannot recurse.
      _hwRefreshed = true;
      setTimeout(() => loadHwCapability().then((cap) => {
        if (cap.known) loadDownloads();
      }), 4000);
    }
    if (_hwCapability.known && !_hwCapability.available.length) {
      list.querySelectorAll('.convert-option').forEach((option) => {
        const format = option.dataset.format;
        if (format === 'mp4' || format === 'webm') {
          option.classList.add('convert-option-disabled');
          option.title = 'Needs a re-encode and no hardware encoder was detected here. '
            + 'MKV works by copying streams instead.';
        }
      });
    }

    // Attach play button listeners
    list.querySelectorAll('.btn-play-file').forEach((btn) => {
      btn.addEventListener('click', () => playLocalFile(btn.dataset.filename));
    });

    // Attach convert dropdown listeners
    list.querySelectorAll('.convert-btn').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const dropdown = btn.closest('.convert-dropdown');
        const menu = dropdown.querySelector('.convert-menu');
        // Close all other dropdowns first
        document.querySelectorAll('.convert-menu.show').forEach(m => m.classList.remove('show'));
        menu.classList.toggle('show');
      });
    });

    // Attach convert option listeners
    list.querySelectorAll('.convert-option').forEach((opt) => {
      opt.addEventListener('click', async (e) => {
        e.stopPropagation();
        // Greyed out means "this machine cannot do it without a GPU", not "retry
        // harder": clicking must do nothing at all.
        if (opt.classList.contains('convert-option-disabled')) return;
        const dropdown = opt.closest('.convert-dropdown');
        const convertBtn = dropdown.querySelector('.convert-btn');
        const row = convertBtn.closest('.file-item');
        const filename = row.dataset.filename;
        const format = opt.dataset.format;
        const bitrate = opt.dataset.bitrate || null;
        dropdown.querySelector('.convert-menu').classList.remove('show');
        
        let message = `Converting to ${format.toUpperCase()}`;
        if (bitrate) message += ` at ${bitrate} kbps`;
        showToast(message + '...');
        
        await startConversion(filename, format, bitrate);
      });
    });

    // Close dropdowns when clicking outside
    document.addEventListener('click', () => {
      document.querySelectorAll('.convert-menu.show').forEach(m => m.classList.remove('show'));
    });

  } catch (_) {
    $('#downloads-list').innerHTML = '<p class="empty-state">Error loading downloads.</p>';
  }
}

function getFileBadgeClass(ext) {
  const classes = {
    'mp4': 'badge-mp4',
    'mkv': 'badge-mkv',
    'webm': 'badge-webm',
    'mp3': 'badge-mp3',
    'wav': 'badge-wav',
    'flac': 'badge-flac',
    'aac': 'badge-aac',
  };
  return classes[ext] || 'badge-default';
}

// Audio file extensions
const AUDIO_EXTENSIONS = ['mp3', 'wav', 'flac', 'aac', 'ogg', 'wma', 'm4a'];

function isAudioFile(filename) {
  const ext = filename.split('.').pop().toLowerCase();
  return AUDIO_EXTENSIONS.includes(ext);
}

// Common bitrates for each format
const FORMAT_BITRATES = {
  mp3: [64, 96, 128, 160, 192, 256, 320],
  aac: [64, 96, 128, 160, 192, 256, 320],
  wav: [705], // ~705 kbps for 16-bit stereo 44.1kHz
  flac: [500, 800, 1200], // Typical FLAC compression levels
};

async function loadAudioFiles() {
  try {
    const res = await fetch('/api/downloads');
    const files = await res.json();
    const list = $('#audio-list');
    audioSelectedFiles.clear();
    updateAudioBulkBar();

    // Filter only audio files
    const audioFiles = files.filter(f => isAudioFile(f.name));

    if (!audioFiles.length) {
      list.innerHTML = '<p class="empty-state">No audio files yet.</p>';
      return;
    }

    // Get bitrate info for all files
    const bitrateInfo = await Promise.all(
      audioFiles.map(async (f) => {
        let bitrate = null;
        try {
          const res = await fetch(`/api/file-info?filename=${encodeURIComponent(f.name)}`);
          const data = await res.json();
          bitrate = data.bitrate || null;
        } catch (_) {
          bitrate = null;
        }
        return { filename: f.name, bitrate };
      })
    );

    const bitrateMap = {};
    bitrateInfo.forEach(info => {
      bitrateMap[info.filename] = info.bitrate;
    });

    list.innerHTML = audioFiles.map((f) => {
      const ext = f.name.split('.').pop().toUpperCase();
      const encodedName = encodeURIComponent(f.name);
      const badgeClass = getFileBadgeClass(ext.toLowerCase());
      const bitrate = bitrateMap[f.name];
      const size = formatSize(f.size);
      const date = new Date(f.modified * 1000).toLocaleDateString();
      
      return `
        <div class="file-item" data-filename="${escapeHtml(f.name)}" data-bitrate="${bitrate || ''}">
          <div class="col-select">
            <input type="checkbox" class="audio-file-checkbox" data-filename="${escapeHtml(f.name)}"/>
          </div>
          <div class="col-name">
            <span class="file-name" title="${escapeHtml(f.name)}">${escapeHtml(f.name)}</span>
          </div>
          <div class="col-type">
            <div class="audio-file-type">
              <span class="file-type-badge ${badgeClass}">${ext}</span>
              ${bitrate ? `<span class="audio-bitrate">${formatBitrate(bitrate)}</span>` : ''}
            </div>
          </div>
          <div class="col-date">${date}</div>
          <div class="col-size">${size}</div>
          <div class="col-actions">
            <a href="/download/${encodedName}" class="btn btn-sm" title="Download">
              <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
                <polyline points="7 10 12 15 17 10"/>
                <line x1="12" y1="15" x2="12" y2="3"/>
              </svg>
            </a>
            <button class="btn btn-sm btn-play-file" data-filename="${escapeHtml(f.name)}" title="Play">
              <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                <polygon points="5 3 19 12 5 21 5 3"/>
              </svg>
            </button>
            <div class="convert-dropdown">
              <button class="btn btn-sm convert-btn" title="Convert format">
                <svg class="btn-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                  <polyline points="23 4 23 10 17 10"/>
                  <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/>
                </svg>
              </button>
              <div class="convert-menu">
                <div class="convert-option" data-format="mp3">MP3</div>
                <div class="convert-option" data-format="wav">WAV</div>
                <div class="convert-option" data-format="flac">FLAC</div>
                <div class="convert-option" data-format="aac">AAC</div>
              </div>
            </div>
          </div>
        </div>`;
    }).join('');

    // Populate bitrate conversion options for each file
    audioFiles.forEach((f) => {
      const row = document.querySelector(`.file-item[data-filename="${escapeHtml(f.name)}"]`);
      if (!row) return;
      
      const currentBitrate = parseInt(row.dataset.bitrate) || 0;
      const ext = f.name.split('.').pop().toLowerCase();
      const menu = row.querySelector('.convert-menu');
      
      // Clear existing options
      menu.innerHTML = '';
      
      // Add format options with their default bitrates
      const formats = [
        { format: 'mp3', defaultBitrate: 128 },
        { format: 'wav', defaultBitrate: null },
        { format: 'flac', defaultBitrate: null },
        { format: 'aac', defaultBitrate: 128 },
      ];
      
      formats.forEach(({ format, defaultBitrate }) => {
        if (format === ext) {
          // Same format - show bitrate options
          const bitrates = FORMAT_BITRATES[format] || [];
          
          // Add current bitrate option first
          if (currentBitrate > 0 && bitrates.includes(currentBitrate)) {
            const opt = document.createElement('div');
            opt.className = 'convert-option';
            opt.dataset.format = format;
            opt.dataset.bitrate = currentBitrate;
            opt.textContent = `${currentBitrate} kbps (current)`;
            menu.appendChild(opt);
          }
          
          // Add lower bitrates
          const lowerBitrates = bitrates.filter(b => b < currentBitrate).sort((a, b) => b - a);
          lowerBitrates.forEach(b => {
            const opt = document.createElement('div');
            opt.className = 'convert-option';
            opt.dataset.format = format;
            opt.dataset.bitrate = b;
            opt.textContent = `${b} kbps`;
            menu.appendChild(opt);
          });
          
          // If no lower bitrates available, show message
          if (lowerBitrates.length === 0 && currentBitrate > 0) {
            const opt = document.createElement('div');
            opt.className = 'convert-option';
            opt.style.color = 'var(--text-muted)';
            opt.style.cursor = 'default';
            opt.textContent = 'No lower bitrates available';
            menu.appendChild(opt);
          }
        } else {
          // Different format - show format with default bitrate
          const opt = document.createElement('div');
          opt.className = 'convert-option';
          opt.dataset.format = format;
          opt.dataset.bitrate = defaultBitrate || '';
          opt.textContent = `${format.toUpperCase()}${defaultBitrate ? ` (${defaultBitrate} kbps)` : ''}`;
          menu.appendChild(opt);
        }
      });
    });

    // Attach checkbox listeners
    list.querySelectorAll('.audio-file-checkbox').forEach((cb) => {
      cb.addEventListener('change', onAudioFileCheckboxChange);
    });

    // Attach play button listeners
    list.querySelectorAll('.btn-play-file').forEach((btn) => {
      btn.addEventListener('click', () => playLocalFile(btn.dataset.filename));
    });

    // Attach convert dropdown listeners
    list.querySelectorAll('.convert-btn').forEach((btn) => {
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const dropdown = btn.closest('.convert-dropdown');
        const menu = dropdown.querySelector('.convert-menu');
        document.querySelectorAll('.convert-menu.show').forEach(m => m.classList.remove('show'));
        menu.classList.toggle('show');
      });
    });

    // Attach convert option listeners
    list.querySelectorAll('.convert-option').forEach((opt) => {
      opt.addEventListener('click', async (e) => {
        e.stopPropagation();
        // Greyed out means "this machine cannot do it without a GPU", not "retry
        // harder": clicking must do nothing at all.
        if (opt.classList.contains('convert-option-disabled')) return;
        const dropdown = opt.closest('.convert-dropdown');
        const convertBtn = dropdown.querySelector('.convert-btn');
        const row = convertBtn.closest('.file-item');
        const filename = row.dataset.filename;
        const format = opt.dataset.format;
        const bitrate = opt.dataset.bitrate || null;
        dropdown.querySelector('.convert-menu').classList.remove('show');
        
        let message = `Converting to ${format.toUpperCase()}`;
        if (bitrate) message += ` at ${bitrate} kbps`;
        showToast(message + '...');
        
        await startConversion(filename, format, bitrate);
      });
    });

    // Close dropdowns when clicking outside
    document.addEventListener('click', () => {
      document.querySelectorAll('.convert-menu.show').forEach(m => m.classList.remove('show'));
    });

  } catch (_) {
    $('#audio-list').innerHTML = '<p class="empty-state">Error loading audio files.</p>';
  }
}

let audioSelectedFiles = new Set();

function onAudioFileCheckboxChange(e) {
  const filename = e.target.dataset.filename;
  const row = e.target.closest('.file-item');
  if (e.target.checked) {
    audioSelectedFiles.add(filename);
    row.classList.add('selected');
  } else {
    audioSelectedFiles.delete(filename);
    row.classList.remove('selected');
  }
  updateAudioBulkBar();
  updateAudioSelectAllState();
}

$('#audio-select-all-checkbox').addEventListener('change', (e) => {
  const checkboxes = document.querySelectorAll('.audio-file-checkbox');
  checkboxes.forEach((cb) => {
    cb.checked = e.target.checked;
    const filename = cb.dataset.filename;
    const row = cb.closest('.file-item');
    if (e.target.checked) {
      audioSelectedFiles.add(filename);
      row.classList.add('selected');
    } else {
      audioSelectedFiles.delete(filename);
      row.classList.remove('selected');
    }
  });
  updateAudioBulkBar();
});

function updateAudioSelectAllState() {
  const checkboxes = document.querySelectorAll('.audio-file-checkbox');
  const selectAll = $('#audio-select-all-checkbox');
  if (checkboxes.length === 0) {
    selectAll.checked = false;
    return;
  }
  
  const checkedCount = Array.from(checkboxes).filter(cb => cb.checked).length;
  selectAll.checked = checkedCount === checkboxes.length;
}

function updateAudioBulkBar() {
  // The Audio page has its own bar: the Videos one lives inside #page-videos and
  // is invisible while Audio is showing, which is why deletion never appeared.
  const bar = $('#audio-bulk-actions');
  const countEl = $('#audio-selected-count');
  const deleteBtn = $('#audio-bulk-delete-btn');

  if (audioSelectedFiles.size > 0) {
    bar.classList.remove('hidden');
    countEl.textContent = `${audioSelectedFiles.size} selected`;
    deleteBtn.disabled = false;
  } else {
    bar.classList.add('hidden');
  }
}

/* ── Delete confirmation modal ─────────────────────────────── */
// One modal, one code path. Cancel really cancels: the previous version attached
// two click listeners to the same button, so dismissing one prompt still ran the
// other handler and the files were deleted anyway.
let confirmResolve = null;

// opts lets other prompts reuse the same dialog (Cancel download): lead, warning
// ('' hides it), okLabel and cancelLabel. Defaults are the delete-files wording.
function showConfirmModal(title, files, opts = {}) {
  const modal = document.getElementById('confirm-modal');
  document.getElementById('confirm-title').textContent = title;
  document.getElementById('confirm-lead').textContent = opts.lead ??
    `${files.length} file${files.length === 1 ? '' : 's'} will be removed from the downloads folder:`;
  const warning = document.getElementById('confirm-warning');
  warning.textContent = opts.warning ?? 'This cannot be undone.';
  warning.classList.toggle('hidden', !warning.textContent);
  document.getElementById('confirm-ok-btn').textContent = opts.okLabel ?? 'Delete';
  document.getElementById('confirm-cancel-btn').textContent = opts.cancelLabel ?? 'Cancel';

  const list = document.getElementById('confirm-file-list');
  list.innerHTML = '';
  const shown = files.slice(0, 50);
  shown.forEach((name) => {
    const li = document.createElement('li');
    li.textContent = name;
    list.appendChild(li);
  });
  if (files.length > shown.length) {
    const li = document.createElement('li');
    li.className = 'confirm-more';
    li.textContent = `…and ${files.length - shown.length} more`;
    list.appendChild(li);
  }

  modal.classList.add('show');
  return new Promise((resolve) => { confirmResolve = resolve; });
}

function resolveConfirm(confirmed) {
  const modal = document.getElementById('confirm-modal');
  if (modal) modal.classList.remove('show');
  if (confirmResolve) {
    const settle = confirmResolve;
    confirmResolve = null;
    settle(confirmed);
  }
}

async function deleteWithConfirmation(files, reload) {
  const list = Array.from(files);
  if (!list.length) return;

  const confirmed = await showConfirmModal('Delete files?', list);
  if (!confirmed) return;   // Cancel: nothing is touched

  let ok = 0;
  const failures = [];
  for (const filename of list) {
    try {
      const res = await fetch(`/api/delete-download?filename=${encodeURIComponent(filename)}`, { method: 'DELETE' });
      if (res.ok) ok += 1; else failures.push(filename);
    } catch (_) {
      failures.push(filename);
    }
  }

  if (failures.length) {
    showToast(`Deleted ${ok}, failed ${failures.length}`, 'error');
  } else {
    showToast(`${ok} file(s) deleted`);
  }
  reload();
}

document.getElementById('confirm-cancel-btn').addEventListener('click', () => resolveConfirm(false));
document.getElementById('confirm-ok-btn').addEventListener('click', () => resolveConfirm(true));
document.addEventListener('click', (e) => {
  const modal = document.getElementById('confirm-modal');
  if (modal && e.target === modal) resolveConfirm(false);   // backdrop click = cancel
});

function onFileCheckboxChange(e) {
  const filename = e.target.dataset.filename;
  const row = e.target.closest('.file-item');
  if (e.target.checked) {
    selectedFiles.add(filename);
    row.classList.add('selected');
  } else {
    selectedFiles.delete(filename);
    row.classList.remove('selected');
  }
  updateBulkBar();
  updateSelectAllState();
}

// Select All Checkbox
$('#select-all-checkbox').addEventListener('change', (e) => {
  const checkboxes = document.querySelectorAll('.file-checkbox');
  checkboxes.forEach((cb) => {
    cb.checked = e.target.checked;
    const filename = cb.dataset.filename;
    const row = cb.closest('.file-item');
    if (e.target.checked) {
      selectedFiles.add(filename);
      row.classList.add('selected');
    } else {
      selectedFiles.delete(filename);
      row.classList.remove('selected');
    }
  });
  updateBulkBar();
});

function updateSelectAllState() {
  const checkboxes = document.querySelectorAll('.file-checkbox');
  const selectAll = $('#select-all-checkbox');
  if (checkboxes.length === 0) {
    selectAll.checked = false;
    return;
  }
  
  const checkedCount = Array.from(checkboxes).filter(cb => cb.checked).length;
  selectAll.checked = checkedCount === checkboxes.length;
}

function updateBulkBar() {
  const bar = $('#bulk-actions');
  const countEl = $('#selected-count');
  const deleteBtn = $('#bulk-delete-btn');

  if (selectedFiles.size > 0) {
    bar.classList.remove('hidden');
    countEl.textContent = `${selectedFiles.size} selected`;
    deleteBtn.disabled = false;
  } else {
    bar.classList.add('hidden');
  }
}

$('#bulk-delete-btn').addEventListener('click', () => {
  deleteWithConfirmation(selectedFiles, () => {
    selectedFiles.clear();
    loadDownloads();
  });
});

$('#audio-bulk-delete-btn').addEventListener('click', () => {
  deleteWithConfirmation(audioSelectedFiles, () => {
    audioSelectedFiles.clear();
    loadAudioFiles();
  });
});

async function startConversion(filename, format, bitrate = null) {
  try {
    const payload = { filename, format };
    if (bitrate) {
      payload.bitrate = parseInt(bitrate);
    }
    const res = await fetch('/api/convert', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const json = await res.json();
    if (json.error) throw new Error(json.error);

    // Show conversion progress
    showConversionProgress(json.job_id, filename, format, json);
  } catch (err) {
    showToast(err.message, 'error');
  }
}

/* ── Conversion jobs ─────────────────────────────────────── */
// One window per conversion, and it is the tray on the Videos page - there is no separate
// floating popup any more. A job is created in a registry, one shared poll drives every job,
// and its row appears the moment the encode starts and stays until it is dismissed, so an
// encode can never be both running and invisible. Stopping is explicit: Stop → /api/cancel.
// The older bug this design exists for: × called notif.remove(), which detached the UI while
// ffmpeg carried on server-side with nothing left to control it.
const conversionJobs = new Map();
let conversionPollTimer = null;

const CONVERSION_ACTIVE = ['pending', 'running'];

function conversionJobActive(job) {
  return CONVERSION_ACTIVE.includes(job.status);
}

function elapsedText(job) {
  const ms = (job.finishedAt || Date.now()) - job.startedAt;
  const secs = Math.max(0, Math.round(ms / 1000));
  if (secs < 60) return `${secs}s`;
  return `${Math.floor(secs / 60)}m ${String(secs % 60).padStart(2, '0')}s`;
}

function conversionSummary(job) {
  const bits = [];
  if (job.encoder) bits.push(job.encoder);
  if (job.mode) bits.push(job.mode);
  bits.push(elapsedText(job));
  return `${job.filename} → ${job.format.toUpperCase()} · ${bits.join(' · ')}`;
}

function showConversionProgress(jobId, filename, format, meta = {}) {
  const job = {
    id: jobId,
    filename,
    format,
    status: meta.status || 'running',
    progress: 0,
    log: '',
    encoder: meta.encoder || '',
    mode: meta.mode || '',
    output: meta.output_file || '',
    startedAt: Date.now(),
    finishedAt: null,
    notified: false,
    misses: 0,
    stopping: false,
    row: null,
  };
  conversionJobs.set(jobId, job);
  // The row IS the conversion window: it opens here, at once, rather than after some popup
  // is closed. renderTrayTitle() un-hides the bar as well.
  addTrayRow(job);
  renderTrayTitle();
  startConversionPolling();
}

function tray() {
  return document.getElementById('conversion-tray');
}

function renderTrayTitle() {
  const box = tray();
  if (!box) return;
  let active = 0;
  conversionJobs.forEach((job) => { if (conversionJobActive(job)) active += 1; });
  const total = conversionJobs.size;
  const title = box.querySelector('#conversion-tray-title');
  const text = active
    ? `${active} conversion${active > 1 ? 's' : ''} running`
    : `${total} conversion${total > 1 ? 's' : ''} finished`;
  if (title && title.textContent !== text) title.textContent = text;
  box.classList.toggle('hidden', total === 0);
}

/* One row per job. Built once, then only the parts that changed are touched - rewriting the
   whole list every tick is what makes a page look like it refreshes itself. */
function addTrayRow(job) {
  const rows = document.querySelector('#conversion-tray-rows');
  if (!rows || job.row) return;
  const row = document.createElement('div');
  row.className = 'conversion-row';
  // One control per row, not two. While the job runs it is Stop; once the job reaches a
  // terminal state the same button becomes Close - which is what people look for at that
  // point, and a red "Stop" next to a finished encode only offers a thing that cannot work.
  row.innerHTML = `
    <div class="conversion-row-head">
      <span class="conversion-row-name"></span>
      <span class="conversion-row-status"></span>
      <button class="btn btn-sm conversion-action conversion-stop">Stop</button>
    </div>
    <div class="progress-bar-container">
      <div class="progress-bar" style="width:0%"></div>
    </div>
    <div class="conversion-log" tabindex="0"></div>
  `;
  // The handler is bound once and reads the job's state when pressed, so the button can
  // change meaning without being detached and re-attached (which is how a stale Stop
  // handler used to survive into a finished row).
  row.querySelector('.conversion-action').addEventListener('click', () => {
    if (conversionJobActive(job)) stopConversion(job); else dismissConversion(job);
  });
  rows.appendChild(row);
  job.row = row;
  updateTrayRow(job);
}

function updateTrayRow(job) {
  const row = job.row;
  if (!row) return;
  const name = row.querySelector('.conversion-row-name');
  const wanted = conversionSummary(job);
  if (name.textContent !== wanted) name.textContent = wanted;

  const status = row.querySelector('.conversion-row-status');
  // "Stopping…" only while it is genuinely still running; once the server confirms a
  // terminal state the row must say cancelled, not hang on the in-between word.
  const statusText = job.stopping && conversionJobActive(job) ? 'Stopping…' : job.status;
  if (status.textContent !== statusText) status.textContent = statusText;
  status.className = `conversion-row-status conversion-status-${job.stopping ? 'running' : job.status}`;

  row.querySelector('.progress-bar').style.width = `${job.progress}%`;

  const log = row.querySelector('.conversion-log');
  // Four lines visible, scrollable: the tail is what matters while an encode runs.
  const wantedLog = (job.log || '').split('\n').slice(-40).join('\n');
  if (log.textContent !== wantedLog) {
    log.textContent = wantedLog;
    log.scrollTop = log.scrollHeight;
  }

  // Same element, two jobs: Stop while the encode runs, Close once it does not.
  const action = row.querySelector('.conversion-action');
  const active = conversionJobActive(job);
  const label = active ? 'Stop' : 'Close';
  if (action.textContent !== label) action.textContent = label;
  action.title = active ? 'Stop this conversion' : 'Close this row';
  action.setAttribute('aria-label', action.title);
  action.disabled = job.stopping;
  action.classList.toggle('conversion-stop', active);
  action.classList.toggle('conversion-close', !active);
  row.classList.toggle('conversion-row-done', !active);
}

async function stopConversion(job) {
  if (job.stopping || !conversionJobActive(job)) return;
  job.stopping = true;
  // The row is the only control, and it is disabled through the same path a poll would use,
  // so a second press cannot get through while the cancel request is in flight.
  if (job.row) updateTrayRow(job);
  try {
    const res = await fetch(`/api/cancel/${job.id}`, { method: 'POST' });
    const json = await res.json();
    if (!res.ok && res.status !== 404) throw new Error(json.error || 'Could not stop the conversion');
    if (json.removed_files && json.removed_files.length) {
      showToast(`Stopped — ${json.removed_files[0]} was incomplete and has been deleted`);
      // The partial file is gone server-side; make the lists agree with that.
      loadDownloads();
      loadAudioFiles();
    } else if (json.outcome === 'finished') {
      showToast(json.error || 'That conversion already finished.', 'error');
    } else {
      showToast('Conversion stopped');
    }
  } catch (err) {
    showToast(err.message, 'error');
    job.stopping = false;
    // The job is still running, so put the control back rather than leaving a dead button.
    if (job.row) updateTrayRow(job);
  }
}

/* Close retires a finished row. A live encode cannot be closed: updateTrayRow renders that
   same button as Stop while the job is active, and this guard is the backstop - removing the
   UI of a running encode is the exact bug this design exists to prevent. */
function dismissConversion(job) {
  if (conversionJobActive(job)) return;
  if (job.row) { job.row.remove(); job.row = null; }
  conversionJobs.delete(job.id);
  renderTrayTitle();
  stopPollingIfIdle();
}

function startConversionPolling() {
  if (conversionPollTimer) return;
  conversionPollTimer = setInterval(pollConversionJobs, 1000);
}

/* Poll only while something is actually running. A finished row left in the tray for reading
   must not keep the page hitting /api/job once a second forever. */
function stopPollingIfIdle() {
  if (!conversionPollTimer) return;
  const anyActive = [...conversionJobs.values()].some((job) => conversionJobActive(job));
  if (!anyActive) {
    clearInterval(conversionPollTimer);
    conversionPollTimer = null;
  }
}

async function pollConversionJobs() {
  for (const job of [...conversionJobs.values()]) {
    try {
      const res = await fetch(`/api/job/${job.id}`);
      // A 404 is a real answer (the server restarted or /api/clear-jobs ran); a 5xx or a
      // dropped connection is not, and one blip must not read as a failed conversion.
      if (res.status === 404) throw Object.assign(new Error('job not found'), { final: true });
      if (!res.ok) throw new Error(`server said ${res.status}`);
      const data = await res.json();
      job.misses = 0;

      job.progress = typeof data.progress === 'number' ? data.progress : job.progress;
      job.status = data.status || job.status;
      if (!conversionJobActive(job)) job.stopping = false;
      job.log = data.log || job.log;
      if (data.encoder) job.encoder = data.encoder;
      if (!conversionJobActive(job) && !job.finishedAt) job.finishedAt = Date.now();

      if (job.row) updateTrayRow(job);

      if (!conversionJobActive(job) && !job.notified) {
        job.notified = true;
        // Naming the encoder answers the question people actually have here:
        // "did that run on the GPU or not?"
        const by = job.encoder ? ` using ${job.encoder}` : '';
        if (job.status === 'completed') {
          showToast(`Conversion to ${job.format.toUpperCase()} complete${by}!`);
          loadDownloads();
          loadAudioFiles();
        } else if (job.status === 'failed') {
          showToast(job.message || 'Conversion failed', 'error');
        } else if (job.status === 'cancelled' && job.message) {
          showToast(job.message);
        }
        renderTrayTitle();
        // Nothing self-retires: the row keeps its status, encoder, elapsed time and log until
        // it is dismissed by hand, so a result is not lost just because you looked away.
      }
    } catch (err) {
      // Give a transient network blip a few ticks before declaring anything. But never
      // silently: a card that vanishes while ffmpeg still runs is the exact bug this round
      // exists to fix, so an unreachable job stays on screen saying it cannot be reached.
      job.misses += 1;
      if (!err.final && job.misses < 3) continue;
      job.status = 'failed';
      job.finishedAt = Date.now();
      job.log = `${job.log}\n[portal] lost contact with the server (${err.message}); the conversion may still be running.`.trim();
      if (job.row) updateTrayRow(job);
      renderTrayTitle();
    }
  }
  stopPollingIfIdle();
}

function playLocalFile(filename) {
  const url = `/download/${encodeURIComponent(filename)}`;
  const win = window.open('', '_blank');
  if (win) {
    win.document.write(`
      <!DOCTYPE html>
      <html>
      <head><title>Video Player</title>
      <style>body{margin:0;background:#000;display:flex;align-items:center;justify-content:center;height:100vh;}video{max-width:100%;max-height:100vh;}</style>
      </head>
      <body>
        <video controls autoplay>
          <source src="${url}" type="video/mp4">
          Your browser does not support video playback.
        </video>
      </body>
      </html>
    `);
    win.document.close();
  }
}

function formatSize(bytes) {
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KB';
  if (bytes < 1073741824) return (bytes / 1048576).toFixed(1) + ' MB';
  return (bytes / 1073741824).toFixed(2) + ' GB';
}

function formatBitrate(bps) {
  const kbps = Math.round(bps / 1000);
  return `${kbps} kbps`;
}

/* Binary status lives on the About page (renderAboutBinaries, fed by /api/about).
   The Binaries menu and its own renderer are gone: two views of the same three tools
   disagreed about what "found" meant, and only one of them was read-only. GET /api/updates
   still answers for API use; nothing in this page calls it. */

/* ── Toast Notification ────────────────────────────────────── */
function showToast(msg, type = 'success') {
  const toast = document.createElement('div');
  toast.className = `toast toast-${type}`;
  toast.textContent = msg;
  document.body.appendChild(toast);
  setTimeout(() => toast.remove(), 2500);
}

// Inject toast styles
const toastStyle = document.createElement('style');
toastStyle.textContent = `
.toast {
  position: fixed;
  bottom: 24px; right: 24px;
  padding: 12px 20px;
  border-radius: 8px;
  font-size: .88rem;
  font-weight: 600;
  color: #fff;
  z-index: 9999;
  animation: slideUp .3s ease;
}
.toast-success { background: var(--success); }
.toast-error   { background: var(--error); }
@keyframes slideUp { from { opacity: 0; transform: translateY(12px); } to { opacity: 1; transform: none; } }
`;
document.head.appendChild(toastStyle);

/* ── Version ───────────────────────────────────────────────── */
async function loadVersion() {
  try {
    const res = await fetch('/api/version');
    const data = await res.json();
    const ver = `v${data.version}`;
    // Footer only — the header badge was redundant.
    const el1 = document.getElementById('app-version');
    if (el1) el1.textContent = ver;
    const aboutBadge = document.getElementById('about-version');
    if (aboutBadge) aboutBadge.textContent = ver;
  } catch (_) {
    // Silently fail — version will show "v…"
  }
}

/* ── Init ──────────────────────────────────────────────────── */
window.addEventListener('DOMContentLoaded', () => {
  loadVersion();
  loadSettings().then(syncPageControlsFromSettings);
});

/* ── Logs page ─────────────────────────────────────────────── */
/* "This run" reads the in-memory buffer (works with file logging off); "Log file" reads
   portal.log or one of its rotated copies, which also holds earlier runs. The page polls
   only while it is the visible page and the tab is in front, and keeps the view pinned to
   the newest line only if you were already at the bottom - scrolling up to read something
   is never yanked away. */
const logsState = { timer: null, busy: false, lines: [], searchTimer: null };

function logsPageVisible() {
  const section = document.getElementById('page-logs');
  return !!section && section.classList.contains('active');
}

function stopLogsTimer() {
  if (logsState.timer) {
    clearInterval(logsState.timer);
    logsState.timer = null;
  }
}

function startLogsTimer() {
  stopLogsTimer();
  const auto = document.getElementById('logs-auto');
  if (!auto || !auto.checked) return;
  logsState.timer = setInterval(() => {
    if (!logsPageVisible()) { stopLogsTimer(); return; }
    if (document.hidden) return;
    loadLogs();
  }, 3000);
}

function openLogsPage() {
  loadLogs().then(startLogsTimer);
}

function logsQuery() {
  const params = new URLSearchParams();
  const source = document.getElementById('logs-source').value;
  params.set('source', source);
  if (source === 'file') {
    const file = document.getElementById('logs-file').value;
    if (file) params.set('file', file);
  }
  params.set('level', document.getElementById('logs-level').value);
  if (source === 'file' && document.getElementById('logs-requests').checked) params.set('requests', '1');
  const q = document.getElementById('logs-search').value.trim();
  if (q) params.set('q', q);
  return params.toString();
}

function renderLogFileChoices(files, current) {
  const select = document.getElementById('logs-file');
  const names = (files && files.length) ? files : ['portal.log'];
  if (select.dataset.names === names.join('|')) return;
  select.dataset.names = names.join('|');
  select.innerHTML = names.map((n) => `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join('');
  if (current && names.includes(current)) select.value = current;
}

function renderLogs(data) {
  const view = document.getElementById('logs-view');
  const atBottom = view.scrollHeight - view.scrollTop - view.clientHeight < 40;
  logsState.lines = data.entries;
  if (!data.entries.length) {
    view.innerHTML = `<p class="empty-state">${escapeHtml(data.note || 'No log lines match.')}</p>`;
  } else {
    view.innerHTML = data.entries.map((e) => (
      `<div class="log-line log-${escapeHtml(e.level)}">`
      + `<span class="log-time">${escapeHtml(e.time)}</span>`
      + `<span class="log-level">${escapeHtml(e.level)}</span>`
      + `<span class="log-name">${escapeHtml(e.logger.replace(/^yt_dlp_portal\.?/, '') || 'portal')}</span>`
      + `<span class="log-msg">${escapeHtml(e.message)}</span>`
      + `</div>`
    )).join('');
  }
  if (atBottom) view.scrollTop = view.scrollHeight;

  const shown = data.returned;
  let status = data.matched > shown
    ? `Showing the newest ${shown} of ${data.matched} matching lines.`
    : `${shown} line${shown === 1 ? '' : 's'}.`;
  if (data.source === 'memory') {
    status += ` Keeps the last ${data.buffer_capacity} lines since the portal started, at level ${data.level_setting}.`;
    if (!data.file_logging_enabled) {
      status += ' File logging is off, so these are lost on restart (Settings \u2192 Logging).';
    }
  } else if (data.note) {
    status = data.note;
  } else if (data.requests_hidden) {
    status += ` ${data.requests_hidden} web request line${data.requests_hidden === 1 ? '' : 's'} hidden (tick "Show web requests" to see them).`;
  }
  document.getElementById('logs-status').textContent = status;
}

async function loadLogs() {
  if (logsState.busy) return;
  logsState.busy = true;
  const status = document.getElementById('logs-status');
  try {
    renderLogFileChoices(logsState.fileNames, document.getElementById('logs-file').value);
    const res = await fetch(`/api/logs?${logsQuery()}`);
    if (!res.ok) {
      let msg = `server returned HTTP ${res.status}`;
      try { msg = (await res.json()).error || msg; } catch (e) { /* keep the status text */ }
      throw new Error(msg);
    }
    const data = await res.json();
    logsState.fileNames = data.files;
    renderLogFileChoices(data.files, document.getElementById('logs-file').value);
    renderLogs(data);
  } catch (err) {
    status.textContent = `Could not load logs: ${err.message}`;
  } finally {
    logsState.busy = false;
  }
}

function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
  // Plain http on a LAN address is not a secure context, so the async API is missing.
  return new Promise((resolve, reject) => {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy') ? resolve() : reject(new Error('copy blocked')); }
    catch (e) { reject(e); }
    finally { document.body.removeChild(ta); }
  });
}

(() => {
  const source = document.getElementById('logs-source');
  if (!source) return;
  const reload = () => { loadLogs(); };
  source.addEventListener('change', () => {
    document.getElementById('logs-file-field').hidden = source.value !== 'file';
    document.getElementById('logs-requests-label').hidden = source.value !== 'file';
    reload();
  });
  document.getElementById('logs-file').addEventListener('change', reload);
  document.getElementById('logs-level').addEventListener('change', reload);
  document.getElementById('logs-requests').addEventListener('change', reload);
  document.getElementById('logs-search').addEventListener('input', () => {
    clearTimeout(logsState.searchTimer);
    logsState.searchTimer = setTimeout(reload, 300);
  });
  document.getElementById('logs-auto').addEventListener('change', startLogsTimer);
  document.getElementById('logs-wrap').addEventListener('change', (e) => {
    document.getElementById('logs-view').classList.toggle('wrap', e.target.checked);
  });
  document.getElementById('logs-refresh').addEventListener('click', reload);
  document.getElementById('logs-copy').addEventListener('click', async () => {
    const btn = document.getElementById('logs-copy');
    const text = logsState.lines
      .map((e) => `${e.time} ${e.level.toUpperCase().padEnd(7)} ${e.logger}: ${e.message}`)
      .join('\n');
    try {
      await copyText(text);
      btn.textContent = 'Copied';
    } catch (err) {
      btn.textContent = 'Copy failed';
    }
    setTimeout(() => { btn.textContent = 'Copy'; }, 1500);
  });
})();

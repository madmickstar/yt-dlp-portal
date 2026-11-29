# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

**Versioning Scheme:** `x.y.z` — **x** breaking API/UI changes · **y** new features (backward compatible) · **z** bug fixes only.

## [0.7.1] - 2026-11-29

### Changed
- **The Logs page now shows what the portal did, not which pages were opened.** Every HTTP request line (`GET /api/... -> 200`) is logged under its own logger, `yt_dlp_portal.http`. The in-memory view never holds them, so web traffic can no longer push real events out of the 2000-line buffer. The log file still records them for troubleshooting; on the *Log file on disk* source they are hidden by default, with a **Show web requests** tick-box and a note saying how many lines are hidden.
- **Event lines say what happened to what**, so the page reads as a history:
  - `job a1b2: download queued - <url> (0 ahead)`, `download started - <url>`, `download completed - <url> -> <saved file>`, `download cancelled - <url>`, `download failed (exit N) - <url> | <tail of yt-dlp output>`, `removed from queue - <url>`
  - `job a1b2: conversion queued - Video.mp4 -> Video.mp3 using <encoder>`, `converted Video.mp4 to Video.mp3 (MP3) using <encoder>`, `conversion cancelled while running - Video.mp4 -> Video.mp3 (...)`
  - `file deleted: Video.mp4`
- The saved file name in "download completed" is read from yt-dlp's own output (merge, audio extraction or plain destination, the last one wins); it is left out when nothing recognisable was printed.

### Tests
- `test_logs_page.py` covers the request filter (memory never holds request lines; file view hides/shows them) and the output-name parser. `test_logging.py` follows the new conversion wording.

## [0.7.0] - 2026-11-29

### Added
- **Logs page.** A new **Logs** menu (between Audio and About) shows the portal's own log in the browser, no shell or log file needed. **Source** switches between *This run (live)* and *Log file on disk* (`portal.log` plus its rotated copies, so earlier runs are readable too). Filter by **Level** (all / info+ / warnings+ / errors) and by free-text **Search**; **Auto-refresh** polls every 3 s while the page is open and the tab is in front, and only follows new lines if you were already at the bottom. **Wrap long lines** and **Copy** (works on plain-http LAN addresses too) are there for sharing a trace. Errors and warnings are colour-coded; tracebacks stay attached to their entry.
- **In-memory log buffer.** The last 2000 records of the current run are always kept in memory, independent of `LOGGING_ENABLED`, so the page works even when file logging is off (those lines are lost on restart; the page says so). The buffer follows `LOG_LEVEL`.
- New API: `GET /api/logs?source=memory|file&file=<name>&level=<level>&q=<text>&limit=<n>`. The `file` value must be the name of a file that actually sits in the log folder, so it cannot be used to read other paths. Reading a file looks only at its last 1 MB.

### Changed
- `GET /api/logs` is logged at DEBUG, like static assets, so the page polling it does not fill the log it is showing.

### Tests
- New `tests/test_logs_page.py` (43 checks): memory and file sources, level/search/limit filters, traceback folding, input validation and path-traversal refusals, no self-logging, and the template/JS/CSS wiring.
- `test_logging.py`: handler count is now 3 (memory buffer + console + file). `test_features.py` / `ui_check.js`: Logs added to the page list.

## [0.6.5] - 2026-11-24

### Added
- **Mobile navigation.** Below 768px a top bar with a hamburger button opens the sidebar as a drawer (backdrop, Escape and picking a page close it). The drawer used to be off-screen with no control to open it, and was 0px wide even if opened.
- **File actions on phones.** Download / Play / Convert now sit on a second row under each file instead of being hidden.

- **Download queue.** Downloads now run one at a time, in the order added; a second video no longer replaces the first one's progress. The Download page gets a **Queue** card (between the URL card and the Progress card) listing waiting videos, each with **Pause / Resume** and **Cancel** on the right. The running download has a **Cancel** button (confirmation dialog) that stops yt-dlp and deletes the partial files. New API: `GET /api/queue`, `POST /api/queue/<id>/pause|resume`; `POST /api/cancel/<id>` now accepts downloads (it returned 409 before). Reloading the page picks up a download already in progress. Added `tests/test_queue.py`.

### Changed
- Options chosen for a download are captured when it is added to the queue, so changing them for the next video leaves queued ones alone.
- `POST /api/clear-jobs` clears finished jobs only; queued/running ones are kept.
- The confirmation dialog is reusable (custom title, wording and button labels) and is used for Cancel download; still no native `confirm()`.
- **Re-download no longer deletes first.** Existing copies of the video are moved into a hidden `.redownload-<job>` folder, removed only when the new download succeeds, and put back if it fails. A crash mid-download is recovered at next startup. The `--simulate` lookup now runs in the worker thread, so `POST /api/download` returns immediately.
- Binary downloads time out after 60 s of silence instead of hanging, yt-dlp is swapped in only once fully downloaded, and "file in use" on Windows gets a plain-language message.
- The in-memory job list keeps at most 200 jobs; the oldest finished ones are dropped.

### Fixed
- Mobile drawer script aborted in browsers without `matchMedia` (and used an API missing from older Safari); now guarded.
- **Progress bar** showed the tenths digit (45.3% -> 3%) and ignored 100% lines.
- **Option injection:** a pasted URL beginning with `-` (e.g. `--exec=...`) was read by yt-dlp as a flag. URLs are now passed after `--` and such values are rejected.
- **Stored XSS:** file names were inserted into the Videos/Audio lists unescaped.
- **GPU -> CPU conversion fallback never ran**: a failed GPU encode leaves a 0-byte output, which blocked the retry. Failed conversions also no longer leave that file behind.
- Missing/invalid JSON bodies return 400 instead of 500; the downloads list survives a file vanishing mid-listing.

## [0.6.4] - 2026-10-15

### Changed
- **Binary status lives in one place.** The sidebar's fifth menu is gone; the sidebar now reads Download · Videos · Audio · About · Settings (deleting Binaries left About where it always sat, ahead of Settings), and `About → Binaries` is the only view of yt-dlp / FFmpeg / Node.js availability.
- **About is a status page, not a control panel.** Its Hardware encoding card carries no button: it reports what detection already found (or says plainly that nothing has been tested yet) and points at **Settings → Hardware Acceleration → Re-detect** as the place a probe is started. Opening About still cannot spawn a test encode.
- `renderAboutHardware()` no longer looks up or relabels a button, so the About hardware card renders the same way on every state (`idle` / `probing` / `ready` / `failed`).
- Saving Settings no longer refreshes a second binary view; binary verdicts are re-read from `/api/about` whenever About is opened.

### Removed
- **The Binaries page and its whole UI** — `#page-updates`, `#updates-status`, `#refresh-updates-btn`, `loadUpdates()` in `app.js`, and the CSS it needed (`.updates-grid`, `.update-item/-info/-name/-version/-warning/-actions/-path`, `.btn-update` and its `pulse` keyframes, `.status-dot`/`.status-text`, `.binaries-note`, `.binary-version`, `.binary-missing`). Its "updating binaries" guidance moved into About's Binaries card note, so the advice survived the page.
- **About's `Test encoders` / `Re-test encoders` button** (`#about-hw-test`) and its click handler. This also retires a known defect: that button disabled itself on click and was never re-enabled when its run answered.
- `GET /api/updates` is now **API-only** — the endpoint stays (it is the only one reporting each setting's resolved path plus upstream "latest" versions), but nothing in the UI calls it any more.

### Tests
- `tests/test_features.py` 213 → **218** assertions: the Binaries nav item, page section, status container and refresh button must all be absent; no `loadUpdates`/`updates-status`/`refresh-updates-btn` may survive in JS; no `.updates-grid`/`.update-item`/`.status-dot`/`.binaries-note` may survive in CSS; About's Binaries card must carry the updating guidance; About must carry **no** Test-encoders button while its hardware note names Re-detect; and `renderAboutHardware` is sliced exactly and asserted to contain no `addEventListener`, no `fetch`/`safeJson` and no `refresh`.
- `tests/test_hardware.py` 263 → **264** assertions: About has no control that could start a detection run (in JS or the template), Settings' Re-detect is the only client asking for `?refresh=1`, and the About element list now checks `#about-hw-progress` in place of the removed `#about-hw-test`.
- `tests/ui_check.js` 122 → **117** checks: five pages navigated instead of six (five checks per page, so removing a menu removes five); About is asserted to have no `#about-hw-test` and exactly one button (`#about-refresh`); its hardware card must still name the FFmpeg under test or point at Re-detect; and About's Binaries card must say how to update a tool, replacing the three checks that read the deleted Binaries page.

### Packaging
- **Archive for this release: `yt-dlp-portal_0.6.4-testing-20261015.zip`** — the same 29 files as 0.6.3 (no paths added or removed), each `cmp`-identical to the tree before zipping, then extracted fresh with **all 8 suites re-run from that extract (705 assertions green: crossplatform 49 · windows_sim 27 · node_detect 30 · hardware 263 · logging 88 · features 218 · redownload 12 · update_binary 18)**; source-only (no `.env`, no `bin/` binaries, no media, no gitignored notes or `tests/package*.json`). Byte size and sha256 live in `HANDOFF.md`, not here.
- **Previous archive `yt-dlp-portal_0.6.3-testing-20261015.zip` is now stale** — the template, both static assets and `__init__.py` moved in this round; do not send it to a Windows box.

## [0.6.3] - 2026-10-15

### Changed
- **One window per conversion.** The floating conversion popup is gone; the wide bar on the **Videos** page (`#conversion-tray`) is now the only conversion UI, and its row appears **the moment a conversion starts** rather than after a popup is closed — so an encode can never be running while invisible.
- `showConversionProgress` builds the tray row directly (no `openConversionCard` / `collapseConversionCard` / `job.card`), one control per job instead of a card and a row that had to be kept in sync.
- **Nothing self-retires.** A completed, failed or stopped row stays with its status pill, encoder, elapsed time and 4-line log until it is closed by hand; the earlier 8 s auto-dismiss of a completed row is removed.
- **One control per row: Stop becomes Close.** Each row carries a single `.conversion-action` button — red **Stop** while the job runs, neutral **Close** once it does not (`updateTrayRow` relabels the same element rather than swapping two buttons). A finished encode has nothing left to abort, so its button no longer looks like it does; `dismissConversion()` refuses a job that is still active, so a live encode can never be detached from its UI.
- The bar moved off the Download page to the Videos page, where conversions are actually started; `.page { display:none }` still hides it on other pages, which is now a deliberate choice rather than an accepted defect (see HANDOFF §7).

### Removed
- `.conversion-card` and `.conversion-header` from `style.css`, and the card markup and handlers from `app.js`; `stopConversion(job)` no longer takes a "which control asked" argument, and the row's separate `.conversion-dismiss` button is gone (its job is done by the same button that was Stop).

### Fixed
- **Hardware detection looped over and over.** `loadHardware(true)` re-sent `?refresh=1` on every tick of its own wait loop: the first tick started a probe, the next read answered `ready`, the tick after that asked for a fresh probe again — so one press of Re-detect (or opening Settings at the wrong moment) kept running test encodes until the Settings page was left. Measured on this box with a counting ffmpeg shim: **90 ffmpeg spawns from 20 polls**; after the fix, **one detection run, 9 spawns**. A refresh is now requested once and everything after it reads with `?probe=0` (`hwFollowProbe`), which cannot start a probe server-side either.
- The watcher ends by itself — run answered, page hidden, or `HW_WATCH_LIMIT` (120 s) — instead of running its full 120 iterations while re-asking; **Re-detect is disabled and reads "Testing…"** for the duration of a watched run, so repeated presses cannot stack runs (`hwSetRedetectBusy`).
- A superseded detection run could stamp its results over a newer one: `_HW_CACHE` now carries a `generation` and `_hardware_probe_worker(key, settings, generation)` publishes only if it still owns that ticket, while `hardware_report()` hands out a new generation per started run. 12 rapid `?refresh=1` requests against a live server start **one** run and settle at `ready / tested 12`.

### Tests
- `tests/test_features.py` 198 → **213** assertions: the tray is on the Videos page and not duplicated on Download, the row is created when the job starts, no second conversion window survives in JS or CSS, the row has exactly one control built as Stop and relabelled Close by `updateTrayRow`, its handler routes on job state, Close retires a finished row without orphaning the registry entry and refuses a running one, no self-retire timer remains, `.conversion-close` is styled as a neutral control — plus four checks that `loadHardware` asks for a refresh **once**, follows with `?probe=0` only, ends by itself, and disables Re-detect while watching.
- `tests/test_hardware.py` 259 → **263** assertions: a run that lost its generation ticket does not publish, the run that owns it does, refreshes asked for while a probe is in flight start no further detection runs, and every started run carries its own generation.
- `tests/ui_check.js` 110 → **122** checks: starting a conversion renders its row at once with no popup and exactly one control (Stop while running, Close after, neutral rather than red), a finished row does not retire itself, a running job's row is hidden on another page and renders again on returning to Videos, opening Settings asks for no fresh detection run, and — against an emulated slow host that reports `probing` for several polls — one action starts exactly one detection run however often Re-detect is clicked.

### Packaging
- **Archive for this release: `yt-dlp-portal_0.6.3-testing-20261015.zip`** — the same 29 files as 0.6.2 (no paths added or removed), each `cmp`-identical to the tree before zipping, then extracted fresh with **all 8 suites re-run from that extract (699 assertions green: crossplatform 49 · windows_sim 27 · node_detect 30 · hardware 262 · logging 88 · features 213 · redownload 12 · update_binary 18)**; source-only (no `.env`, no `bin/` binaries, no media, no gitignored notes or `tests/package*.json`). Byte size and sha256 live in `HANDOFF.md`, not here.
- **Previous archive `yt-dlp-portal_0.6.2-testing-20261015.zip` is now stale** — `__init__.py`, both static assets and the shipped README all moved in this round; do not send it to a Windows box.

## [0.6.2] - 2026-10-15

### Added
- Favicon: the sidebar triangle (`<polygon points="5 3 19 12 5 21 5 3">`) now ships as `static/img/favicon.svg` plus a two-frame `favicon.ico` (16 + 32), linked SVG-first with an ICO fallback in `<head>` — no other icon files, nothing unlinked is packaged.
- Every favicon link carries `?v=<version>` like the stylesheet and `app.js`, so an upgrade cannot leave the old icon cached on disk.
- `/api/diag` stamps `favicon_svg` alongside `index_html` / `app_js` / `style_css`, so "am I running what I installed?" covers the icon too.
- `tests/ui_check.js` 88 → **94** checks: the icon link is declared, the SVG actually downloads as an image from the live server, and the Download page renders URL → options → Start Download in that document order with the button visible through its ancestor chain and inside the same card as the URL.
- `tests/test_features.py` 163 → **172** assertions: both icon files are served (200, non-empty) with `no-cache`, the links are version-cached-busted, the SVG reuses the sidebar polygon rather than inventing a shape, and the button sits after `#postprocessor-select` but before `#progress-area`.
- `/api/cancel/<job_id>` stops a running conversion: the ffmpeg handle is now recorded per job in `app.job_processes` (kept out of `job_tracker`, which `/api/job/<id>` jsonifies) and terminated on request — `terminate()` then `kill()` after 5 s.
- **Stop button on the conversion card and on every tray row**; stopping terminates that job's ffmpeg, deletes its half-written output (`removed_files` names it), and never touches the file being converted from. A second press is suppressed while a stop is in flight; if the request fails the button re-enables because the job is still running.
- **Conversion tray** (`#conversion-tray`, `.conversion-tray`) at the top of the Download page: a wide bar in the `.bulk-bar` shape, one row per job, each with its own Stop, a status pill, a progress bar and a 4-line scrollable ffmpeg log (`.conversion-log`, `max-height 4.8em`, `pre-wrap`).
- A CPU retry is skipped when the job was stopped, and a Stop that lands while a job is still `pending` prevents it starting at all.
- `tests/test_features.py` 172 → **198** assertions: stop/delete/cancelled/idempotent-second-stop/404-unknown/409-download/completed-keeps-its-file/traversal-cannot-escape-`downloads/`, against a stub ffmpeg that writes a partial file and sleeps, so it behaves identically on Windows and Linux.
- `tests/ui_check.js` 94 → **110** checks: the tray exists on the Download page only, × removes the card but keeps the job as a rendered row, the card carries its own Stop alongside the ×, the row offers Stop, its log box scrolls at about four lines, and an unreachable job is reported rather than dropped.

### Changed
- Download page: **Start Download moved below** Quality / Post-Processor / subtitles / merge, so the URL field is no longer wedged between the settings and the button that acts on them; `.action-button` margin 8 → 16 px for its new position.
- The conversion popup's × no longer ends a job: it **collapses the job into the tray** so an encode that keeps running stays visible and stoppable. Previously `×` called `notif.remove()`, which detached the UI while ffmpeg carried on with nothing left to control it, and its `setInterval` kept polling a node no longer in the document.
- Conversion jobs live in a `conversionJobs` registry driven by one shared poll instead of a per-job timer bound to a DOM node; `.conversion-notification` becomes `.conversion-card` and moves from JS-injected CSS into `style.css` with the rest of the stylesheet.
- A job whose server cannot be reached stays on screen saying so after 3 missed polls (a 404 is final, a 5xx or dropped connection is not) instead of silently disappearing while ffmpeg still runs.

### Packaging
- **Archive for this release: `yt-dlp-portal_0.6.2-testing-20261015.zip`** — 29 files (the 27 of 0.6.1 plus `static/img/` and its two icons), each `cmp`-identical to the tree before zipping, then extracted fresh with **all 8 suites re-run from that extract (680 assertions green)**; source-only (no `.env`, no `bin/` binaries, no media, no gitignored notes or `tests/package*.json`). Byte size and sha256 live in `HANDOFF.md`, not here.
- **Previous archive `yt-dlp-portal_0.6.1-testing-20261014.zip` is now stale** — it pre-dates the favicon, the Download-page layout change and conversion control, and ships no `static/img/`; rebuild (stage → `cmp` → zip → extract → re-run) before sending it to a Windows box.

## [0.6.1] - 2026-10-14

### Changed
- About rebuilt around identity, then **Binaries** and **Hardware encoding** cards, with the old path grid demoted to "Runtime & paths" and `/api/diag` named as the same facts in JSON.
- "Detected" now means the binary ran and printed its own version (yt-dlp `2026.08.19`, FFmpeg `7.1.5-essentials_build`, Node.js `22.23.2`); green/red/amber pills, and a red row names the path it tried.
- About carries a read-only hardware verdict (green rows with device chain + proven flags, `in use` on the selected one; amber "not tested on this machine yet"), and only the `Test encoders` button may start detection (`hardware_report(settings, start=False)`, poll uses `?probe=0`).
- Linux deployment is now the fixed `systemd/yt-dlp-portal.service` plus `docs/install-linux.md`; `scripts/install-service.sh` and its `__PROJECT_DIR__` / `__VENV_DIR__` / `__USER_BLOCK__` template are removed.
- The unit deliberately omits `PrivateDevices=true`: hiding `/dev/dri/renderD128` breaks hardware encoding while `ffmpeg -encoders` still lists the codecs.
- The unit sets `XDG_CACHE_HOME=<project>/.cache`, which is what lets the service account run with `--no-create-home`.
- Install guide answers "does the service account need a home directory for the cache?" — no, it needs a writable directory inside `/opt/yt-dlp-portal`.
- README drops the Strata styling attribution (documentation only; no stylesheet changed).
- Every repository reference now points at `https://github.com/madmickstar/yt-dlp-portal` (README, CHANGELOG links, systemd unit), and `test_features.py` fails if a placeholder survives in a shipped document.

### Added
- `binary_status()` in `app.py` — label, configured path, resolved path, found, version and a `note` explaining every no — shared by `/api/about` (new `binaries` key) and `/api/diag`; Node is tri-state (`meets_minimum`, `min_version`, `fallback_used`).
- `_tool_version_line()` caches each tool's version line against `(mtime, size)` of the resolved binary (`_TOOL_VERSION_CACHE` + lock, 15 s timeout), so an About visit no longer spawns `yt-dlp --version`.
- `statusRowHtml()` in `app.js` as one renderer for both status lists (`.status-list`, `.status-row`, `.status-pill`, `.status-ok/.status-bad/.status-warn`, `.status-note`) plus `.about-hero`, `.license-badge`, `.about-facts`, `.about-hw-progress` in the CSS.
- `ui_check.js` 74 → **88** checks: pill colours, a red row naming its path, verdict green/red/honest-amber, button present, both blocks visible through their ancestor chain, and a Windows-shaped report rendered on this GPU-less host (two green rows, encoder in use named, `-preset p5 …` beside `d3d11va`, FFmpeg build quoted, probe dated).
- `test_features.py` asserts the payload shape (label/configured/resolved/found/note per row, not-found names a path, Node minimum reported, `/api/about` includes hardware status **without** probing) and the static wiring of the pills in JS + CSS.
- Mutation-tested five ways (About probing on load; missing binary rendering no path; untested report rendered green; pill hardcoded green; hardware block dropped) — harness at `/tmp/mutate_about.py`, not part of the repo.
- `docs/install-linux.md`: clone to `/opt`, venv, binaries, `.env`, service account + `chown`, GPU access, unit install, verification (`systemd-analyze verify`, `ss -tulnp`), symptom/cause table, uninstall.
- `tests/test_features.py` guards the shape of that release: unit ships, no leftover placeholder, GPU stays reachable, no installer script exists.
- **`scripts/` removed entirely, including `diagnose.py`** — `GET /api/diag` was already the diagnostic; the script only formatted it. Historical entries below still name `scripts/diagnose.py` because they record what shipped at the time.

### Fixed
- **`mp4 → WebM` now hardware-encodes on Intel**: `vp9_qsv` and `vp8_vaapi` were absent from `HW_VIDEO_ENCODERS`, and anything absent from that table is never probed, so a Quick Sync box ran `libvpx-vp9` on CPU. Verified against a real FFmpeg 7.1.5 build.
- **Every conversion gets an encoder its container can hold**: `pick_hw_encoder(settings, available, target_format)` + `hw_video_encode_plan(settings, target_format)`, so WebM on NVIDIA means `av1_nvenc` (no FFmpeg build has an NVENC VP8/VP9), reported as `selected_for`.
- **`vp9_qsv` / `av1_qsv` are offered `-low_power 1`** per codec — asking for an ordinary MFX session is what made a real `vp9_qsv` row read "no working flags"; H.264/HEVC over QSV are better off without it.
- **`HW_MAX_PROBES` 12 → 18**: a static Linux FFmpeg with NVENC + Quick Sync + VAAPI lists 17 candidates, and the old cap truncated the run before the WebM codecs were reached.
- `pyproject.toml` declared `{name = "User"}` — another placeholder that would have shipped to PyPI metadata.
- Two one-line assertions in `tests/test_features.py` reformatted for `ruff format --check`; whitespace only, all 8 suites re-ran green.
- **Traversal probes no longer borrow a file a clone may not have**: ignoring `HANDOFF.md` broke four `test_crossplatform.py` checks; the suite now writes its own `zz-traversal-probe.txt`, probes every separator style plus `/download/..`, and removes it in a `finally`.

### Tests
- `tests/test_hardware.py` 236 → **259**: `vp9_qsv`/`vp8_vaapi` in the table, auto order and codec map; WebM gets VP9 when that is all the machine has and `vp8_vaapi` when only VP8 exists; AV1 outranks VP9; a VP9/VP8 encoder never aimed at MP4; `HW_MAX_PROBES >= len(HW_AUTO_ORDER)`; per-container re-planning against an NVIDIA-shaped report.
- QSV ladders asserted per codec: `-low_power 1` offered to `vp9_qsv`/`av1_qsv`, withheld from `h264_qsv`/`hevc_qsv`, and not asked for when the build's help does not declare it.
- Codec-count guard expects five VP9/VP8 candidates (`CODECS_EXPECTED`: h264 5 · hevc 5 · av1 4 · vp9 2 · vp8 1) — NVENC, AMF and VideoToolbox have no VP8/VP9 encoder in any build.
- `test_features.py` 158 → **163**: pins the repository URL in README, the CHANGELOG link block and the unit's `Documentation=`; fails on a surviving `<user>` / `<your-user>` placeholder, an author still reading `User`, or styling credited to another project.
- Mutation-tested five ways (`vp9_qsv` dropped → 6 failures; `vp8_vaapi` dropped → 5; container filter removed → 13; `HW_MAX_PROBES` back to 12 → 1; `-low_power` withheld → 1) — harness at `/tmp/mutate_vp9.py`.

### Packaging
- **Handoff consolidated to one file**: `HANDOFF-DETAIL.md` and `HANDOFF-SESSION.md` deleted, `HANDOFF.md` carries all seven sections, its 56-row rules/traps table is maintained nowhere (this Rationale archive + `tests/README.md` are the record), `.gitignore` lists only `HANDOFF.md`; two shipped files changed so the archive was re-staged and rebuilt.
- **Archive for this release: `yt-dlp-portal_0.6.1-testing-20261014.zip`** — 27 files, each `cmp`-identical to the tree before zipping, then extracted fresh with **all 8 suites re-run from that extract (645 assertions green)**; source-only (no `.env`, no `bin/` binaries, no media, no gitignored notes or `tests/package*.json`). Byte size and sha256 live in `HANDOFF.md`, not here.
- **Previous archive `yt-dlp-portal_0.6.0-testing-20261012.zip` is now stale** — it pre-dates the About remake (no `binary_status()`, 593 assertions); rebuild it (stage → `cmp` → zip → extract → re-run) before sending it to a Windows box.

## [0.6.0] - 2026-10-11

### Changed
- **Converting to MKV is a remux, not a re-encode** (`-map 0 -c copy`): 0.5 s instead of ~3.5 s on a 20 s clip, video bit-identical, extra streams kept, no `mkvmerge`; a requested bitrate is dropped rather than silently ignored, and a source that cannot be copied retries once as an encode and says so.
- **MP4 and WebM conversions are offered only when a hardware encoder exists** — both containers refuse what a download usually holds, so they always mean a full re-encode; the Videos menu greys them out and `/api/convert` refuses them when detection answered "nothing here" (MKV and audio stay). An un-probed server refuses nothing.
- **Hardware Acceleration shows detections only**: passed encoders with their device chain and flags, or one red row `GPU acceleration — not detected` with the checkbox and encoder select faded out and disabled.
- The panel names the **FFmpeg version under test** instead of its absolute path (`FFmpeg 9.0.2-full_build-www.gyan.dev — detected`) — the version decides presets and the NVENC API, the path decided nothing.
- **Settings → Logging**: "Write a log file" switch, level dropdown and folder field with a live panel for the active file, its size and cap; saving warns a restart is required, like HOST/PORT.
- `.env` layout: URL handling moved under Downloads, comment blocks separated by a blank line, and `LOGGING_ENABLED` added (**default `false`**) so file logging is opt-in.
- Default post-processing moved out of the Audio section into Downloads, under Download Location, where the setting applies.

### Fixed
- `HW_ACCEL_ENABLED`/`HW_ENCODER` were missing from `_read_env()`'s process-environment fallback list, so systemd `Environment=` lines were ignored for them while `.env` worked.
- `?probe=0` reports what is known without starting test encodes; the Videos page uses it and asks for a background probe only when nothing has ever been measured.

### Tests
- `tests/test_hardware.py` 211 → **227**: remux command shape (`copy`, `-map 0`, no `-c:v`), mode reporting, encode fallback after a refused copy, MP4/WebM refusal when detection found nothing but acceptance when unknown, MKV/audio still working.
- `tests/test_logging.py` 89 assertions incl. the enabled/disabled file handler and Settings-persisted keys; `tests/ui_check.js` 63 → **74** checks, branching so a machine with an encoder asserts the opposite behaviour from one without.

## [0.5.0] - 2026-10-11

### Added
- **File logging with rolling files**: `logs/portal.log` through `RotatingFileHandler` at **10 MB per file keeping 5 backups** (`portal.log`, `.1` … `.5`) — a hard ceiling of 60 MB; `LOG_DIR` resolved exactly like `DOWNLOAD_LOCATION` (root-relative, absolute, or `~`).
- New `.env` keys `LOG_LEVEL` (`debug|info|warning|error|critical`, default `info`), `LOG_DIR`, `LOG_MAX_MB`, `LOG_BACKUP_COUNT`; applied at startup like HOST/PORT, and an unknown level falls back to info loudly rather than going silent.
- Console output stays on stderr as werkzeug's does, so systemd/journal logs are unaffected; the startup banner prints the log path, level and caps.
- **What gets recorded**: every request with method/route/status/duration; each job queued-completed-failed naming the encoder that ran; GPU→CPU fallbacks as warnings; settings saves as key names; missing binaries; rejected traversal attempts; unhandled exceptions with a traceback. `debug` adds full URLs, complete command lines, every probe with its reason, saved values and static asset requests.
- `GET /api/diag`, `GET /api/about` and `scripts/diagnose.py` report the log directory, current size, level and caps, and call out a `LOG_DIR` that cannot be written instead of silently producing nothing.

### Fixed
- **A 404 was logged as an unhandled server error** — the generic exception handler caught `HTTPException` too; such exceptions are now passed through untouched so only the request line is recorded.
- **`HW_ACCEL_ENABLED`/`HW_ENCODER` could not be set from the process environment** — `_read_env()`'s fallback list predated them; added along with the four logging keys.
- Importing the package no longer creates a `logs/` directory in a checkout it is only being tested from: handlers open lazily (`delay=True`) and the harness points `LOG_DIR` at a temporary directory.

### Tests
- New `tests/test_logging.py` (72 assertions): 10 MB × 6 defaults, level parsing incl. unknown values, clamping of junk/zero/huge sizes, directory resolution, an unwritable directory degrading to console-only, handlers replaced rather than stacked, stderr for console, `propagate=False`, rotation stopping at `backupCount`, no file over cap, INFO never logging full URLs, static assets silent until debug, jobs and their encoders, the GPU-refusal warning, key names without values, the restart reminder, `.env` round-trips, env-var fallback and the diag/about blocks — plus a live-app check of real conversions, a rejected `../../etc/passwd` and a 404.
- Suite count is now 8 Python files, 559 assertions.

## [0.4.4] - 2026-10-11

After upgrading FFmpeg (`N-94125` 2019 → `9.0.2-full_build`), a real Windows NVIDIA machine reports **`h264_nvenc`, `hevc_nvenc` and `av1_nvenc` all usable** with `-preset p5 -rc vbr -cq 23 -b:v 0`; this release fixes what that machine's second report exposed.

### Fixed
- **Windows runtimes were misread as "no working flags"**: `Cannot load nvcuda.dll`, `Failed to initialise VAAPI connection: -1`, `Failed to find d3d11va adapter by vendor id 0x8086` are now recognised, so the verdict is inherited across the family instead of re-proved per codec.
- **Intel Quick Sync could be missed on machines that have it**: the QSV chain was hardcoded to Linux-style `-init_hw_device qsv=hw`, but Windows Quick Sync runs over D3D11VA; chains are now probed (plain qsv, without `extra_hw_frames`, D3D11VA, system-memory defaults) and the winner recorded.
- **The attempt ladder reached later device chains too late** — attempts are interleaved by preference depth so every chain gets its best argument set first; budget raised to 12.
- **Backends that cannot exist on the current OS were offered anyway**: VAAPI is now probed only on Linux and VideoToolbox only on macOS, with the panel stating what was left out and why.

### Changed
- A successful encoder shows the full winning combination — device chain, upload filter and rate-control arguments — not just the flags.
- Failures gained a fifth label, `no frames` (a GPU present that FFmpeg could not hold frames on), with advice distinct from absent hardware.

### Tests
- `tests/test_hardware.py` 194 → **211**: the three Windows signatures and their classifications, `session_failed` staying in play for other chains while absent-driver answers stop at one attempt, QSV exposing several chains ending in system memory, a build where only the third chain works still found within budget, and OS filtering of VAAPI/VideoToolbox.
- `tests/ui_check.js` 67 → **69** checks: frame-session failure labelled apart from absent hardware, impossible backends explained rather than silently missing.

## [0.4.3] - 2026-10-11

### Fixed
- **NVENC was still missed on builds whose help lists no options**: an empty option map was read as "assume the first preference", so `-preset p5` was tried twice on a build that cannot parse `p5` and the legacy `hq`/`slow`/`medium` names were never attempted. Every plausible spelling now gets its own attempt before preset-free and defaults; probe budget per encoder 4 → 6.
- A build whose help says nothing is treated as **silent**, not *unsupported* — the distinction that made this missable.
- **A GPU present but refused by its driver looked identical to no GPU**: failures are now classified (`driver_refused`, `device_missing`, `timeout`, `arguments`, `ok`) and labelled accordingly, with per-class advice (`driver refused` → update the driver or match the FFmpeg build; conversions stay on libx264 meanwhile) and absent-device rows keeping their own separate advice.

### Added
- Detection reports which FFmpeg it tested, version line included (`ffmpeg version 6.1.1-essentials_build · C:\…\bin\ffmpeg.exe`), so a driver/API mismatch claim can be judged from the Settings page.

### Tests
- `tests/test_hardware.py` 184 → **194**: silent help parses to an empty option map; that ladder tries at least three distinct preset spellings and still ends preset-free with defaults; a stub accepting only legacy `hq` is found usable with `p5` provably absent from the recorded arguments; `driver_refused` classification, its advice, family inheritance of the verdict, and absent-hardware not receiving driver-refusal advice.
- `tests/ui_check.js` 64 → **67** checks: a refused session labelled as such, the server's advice reaching the hint line, the FFmpeg version under test quoted.

## [0.4.2] - 2026-10-11

### Fixed
- **NVENC was still reported unusable on a working NVIDIA card**: `Cannot get the preset configuration: unsupported param (12)` is the driver refusing the *preset query* while defaults work, so retrying is now the default and only an explicit absent-device/runtime signature (`HW_DEVICE_MISSING_MARKERS`) or a timeout stops the ladder; that machine resolves to `-rc vbr -cq 23` after three attempts.
- **The Settings page appeared to refresh endlessly**: responses are fingerprinted and identical content left untouched, rows appended once (`hwAppendRows`) rather than the list rewritten, polling slowed 500 ms → 1 s and now stops when Settings is not the visible page.
- **Conversions could launch test encodes by themselves** — `/api/convert` used `hardware_report(start=False)`, which probed if nothing was cached; conversions now use an existing result or run on the CPU.
- **A missing FFmpeg was reported as "no hardware encoders found"** rather than as the path problem it is; the panel now shows the actual reason.

### Performance
- An absent device is discovered once per family instead of once per codec: `h264_nvenc`'s verdict carries to `hevc_nvenc`/`av1_nvenc` as `not re-tested: <first reason>` with no extra encode — detection on this GPU-less host went from 10 test encodes (3.6 s) to 3 (1.3 s).

### Tests
- `tests/test_hardware.py` 166 → **184**: a stub whose driver refuses any explicit preset but accepts defaults must end up usable with preset-free arguments; device-absent messages stop the ladder; timeouts not multiplied; family verdicts inherited without extra encodes; a conversion reading detection starts no thread and reports `idle`; static guards that the UI renders only on change, appends rather than replaces, polls at one second and stops when the page is hidden.
- `tests/ui_check.js` 63 → **64** checks: rendering the same snapshot twice leaves the existing row element in place.

## [0.4.1] - 2026-10-10

### Fixed
- **GPU detection failed on every Windows install with an older FFmpeg** (`Error setting option preset to value p5` — `p1…p7` exist only in newer NVENC builds): detection now reads each encoder's declared options and accepted values from `ffmpeg -h encoder=<name>` (`_ffmpeg_encoder_options()`) and builds its argument set from what that build advertises, so a doomed `-preset p5` is never issued (preference `p5 → hq → slow → medium` for NVENC, `medium → balanced → slow` for QSV).
- A test encode failing **because of the arguments** retries with progressively simpler sets down to encoder defaults and records the winner; a failure that clearly means missing hardware (`Cannot load libcuda.so.1`, `No VA display found`, `Error creating a MFX session`, `DLL amfrt64.dll failed to open`) is not retried.
- Conversions use the **recorded winning arguments** rather than re-deriving them, so what passed the test encode is exactly what runs later (that machine resolves to `-preset hq -rc vbr -cq 23 -b:v 0`).
- The parsed help is re-read on every detection run, because replacing ffmpeg in place otherwise leaves a stale option list from the previous build.
- **The Hardware Acceleration panel did not show results until re-entered**: detection now publishes each finished encoder as it goes (`on_progress`), polling extended 30 s → two minutes, a wall-clock budget `HW_DETECT_DEADLINE = 90s` lists the rest as `not tested: detection stopped after 90s`, and an unreachable or absent endpoint is stated plainly instead of leaving "Testing…" frozen.

### Tests
- `tests/test_hardware.py` 133 → **166**: help-text scanning, legacy-vs-modern preset resolution, `p5` provably never attempted, ladder ordering and budget, always ending in plain defaults, retry on argument errors but not on device-missing, incremental progress callbacks, deadline truncation, and static guards that the UI polls long enough and renders partial results.
- `tests/ui_check.js` 60 → **63** checks, driving `renderHardwarePanel()` with a mid-run snapshot so the stuck-panel bug cannot return.

## [0.4.0] - 2026-10-10

### Added
- **GPU video encoding (opt-in)** behind Settings → Hardware Acceleration: `GET /api/hardware` probes each plausible encoder (NVENC, VAAPI, Quick Sync, AMF, VideoToolbox) by running a short **real** encode of a synthetic frame, because `ffmpeg -encoders` only reports what was compiled in — a container with no GPU still lists `h264_nvenc`.
- Detection runs in a background thread behind a cached result keyed on the resolved ffmpeg path **and its mtime**; the endpoint answers `probing` until the test encodes finish so opening Settings never blocks, and `?refresh=1` (Re-detect) re-runs it.
- The panel shows every candidate with its outcome and ffmpeg's own reason (`Cannot load libcuda.so.1`, `No VA display found for device …`) plus the DRM render nodes it could see.
- New settings `HW_ACCEL_ENABLED` (default `false`) and `HW_ENCODER` (empty = Auto); a saved encoder that does not work here degrades to Auto, so a `.env` carried between machines stays usable.
- `/api/convert` uses the probed encoder when the switch is on and **retries the job on the CPU** if the GPU refuses that file — the log records `h264_nvenc (NVIDIA NVENC) → libx264 (CPU)` and the completion toast names the encoder that actually ran.
- Audio targets are explicitly left on the CPU (there is no GPU encoder for audio) and the UI says so wherever the switch lives; downloads are unaffected because they copy streams.
- Encoder arguments come from one per-family table shared by probe and conversion (`-preset p5 -rc vbr -cq 23 -b:v 0` NVENC, `-vaapi_device` + `format=nv12,hwupload` + `-rc_mode ICQ` VAAPI, `-init_hw_device qsv=hw` + `hwupload=extra_hw_frames` QSV, `-rc cqp` AMF, `-q` VideoToolbox), so an encoder cannot pass its test encode and then be driven differently.

### Fixed
- **Converting to WebM failed** — the video path always passed `-c:v libx264 -c:a aac`, which FFmpeg refuses inside WebM; containers now declare their accepted codecs (`CONTAINER_VIDEO_CODECS` / `CONTAINER_AUDIO_CODECS`), so WebM means VP9 + Opus and `h264_nvenc` is never aimed at it while `av1_nvenc` is.
- **The test suites crashed on a fresh checkout**: five suites did `shutil.copy2(app.ENV_PATH, …)` unconditionally and archives ship no `.env`, so running them straight out of an extract died with `FileNotFoundError`. `tests/_common.py` gained `shipped_env()` / `seed_env()` (live `.env`, else `.env.example`, else a minimal stand-in).
- In the same crash path, `test_features.py` dereferenced a `job_id` that `/api/download` never issued when no `bin/yt-dlp` exists; it now resolves any runnable yt-dlp or skips and asserts the actionable 400.
- Two self-comparing assertions (`x == x` after pointing `ENV_PATH` at the same file) replaced with real byte snapshots taken **before** a suite mutates its scratch copy.

### Tests
- New `tests/test_hardware.py` (133 assertions): table consistency, per-family recipes each cross-checked against `ffmpeg -h encoder=…` so an invented flag fails loudly, `-encoders` parsing (legend rows are not encoders), selection/auto-order, cache invalidation and background probing, `.env` round-trips of the new keys, and `/api/convert` command construction with the subprocess recorded — off/on, VAAPI argument ordering, container rules, CPU fallback, two failures staying failed, audio never receiving hardware arguments. Host-independent via a stub ffmpeg standing in for "GPU works" and "GPU does not".
- Whole-suite verification now runs **from an extracted archive** as well as the working tree: 7 suites, no `.env`, no `bin/` binaries, foreign CWD.
- `tests/ui_check.js` 50 → **60** checks: panel visible through its ancestor chain, settles to an answer, names the ffmpeg under test, explains every unusable encoder, keeps Auto first, keeps saying GPU encoding is video-only.

## [0.3.3] - 2026-10-10

### Added
- **The UI now reports its own failures**: `GET /api/diag` returns build version, Python/executable, OS, project root, `.env` path and whether it exists (plus a stray `.env.txt` check), downloads path, drive space, bind info, per-asset modification times and module versions.
- About no longer shows an empty card on failure — it prints the HTTP status or parse error, then cross-checks `/api/diag` to say whether the **running** process is older than the files on disk and what to do next.
- `scripts/diagnose.py` produced the same facts as pasteable text over HTTP, so "endpoint missing" itself answered "am I running the build I installed?" (removed in 0.6.1).
- `loadAbout()` rejects non-2xx responses and non-JSON bodies explicitly instead of failing inside `res.json()` with a masked message.

## [0.3.2] - 2026-10-10

### Fixed
- **About rendered blank on every machine** — inserting the About section consumed the Settings section's closing `</section>`, nesting `#page-about` inside `#page-settings`; `display:none` on an ancestor hides a page no matter what the child is marked as. Not browser cache, not Windows-specific, and unaffected by a hard refresh (the 0.3.1 cache headers stay because stale assets are still a hazard).

### Tests
- `tests/test_features.py` parses `index.html` and asserts every `page-*` section is a direct child of `<main>` with no unclosed or mismatched tags anywhere.
- `tests/ui_check.js` asserts **computed visibility up the whole ancestor chain** (stylesheet inlined) rather than only the `.active` class — the blind spot that let this ship; verified by mutation, removing the `</section>` again fails with `hidden by: page-settings`.
- Geometry assertions dropped: jsdom performs no layout, so `getBoundingClientRect()` always reads 0x0 and produced six false failures.

## [0.3.1] - 2026-10-10

### Fixed
- **Pages could render blank after an upgrade** (About on Windows) — `/` and `/static/*` were served with no `Cache-Control`, so browsers reused the pre-upgrade `app.js` against a newer `index.html`; the app now sends `no-cache, must-revalidate` for the page and assets, `no-store` for `/api/*`, and appends `?v=<version>` to both asset URLs as a second guard.
- **Re-download cleanup crash** — `_remove_existing_files()` referenced a `settings` local that does not exist in that scope (`NameError`), failing every download start once the downloads folder became configurable.

### Added
- **HOST and PORT are Settings-page fields** written to `.env` like everything else, with a restart hint; `GET /api/settings` reports them.
- **Network panel on Settings** (`/api/network`) — serving address, configured bind, URLs to try from another device, and a firewall reminder when listening on all interfaces.
- **Startup banner lists usable URLs** and warns when HOST names a single interface, because binding to one IP stops `http://127.0.0.1` from answering.
- **Missing-config diagnostics** — startup names a missing `.env`, points at a stray `.env.txt` (Notepad's habit on Windows), reminds that editing `.env.example` has no effect, and About shows whether the settings file was found.
- `DOWNLOAD_LOCATION` ships as `"downloads"` instead of empty (blank still resolves to `<project root>/downloads`).

### Changed
- `_host_port()` treats an empty or bare-quote HOST as unset and falls back to `127.0.0.1`, so a half-typed value cannot make the app unreachable.
- One helper now backs both `main()` and the Settings view, so what the UI shows is what the server binds.

### Tests
- Checks for cache headers, cache-busted asset URLs, `/api/network`, HOST/PORT persistence, junk-`PORT` handling and frontend wiring (suite 111; project total 247).
- Test-isolation bug fixed: the host/port section ran after `ENV_PATH` was restored and wrote into the project's real `.env`; it now swaps explicitly and the suite snapshots the real `.env` bytes and fails if anything modifies them.

## [0.3.0] - 2026-10-10

### Changed (Breaking within pre-1.0)
- **Project renamed `yt-dlp-gui` → `yt-dlp-portal`**: package `src/yt_dlp_portal`, CLI command `yt-dlp-portal`, unit `yt-dlp-portal.service`, root override `YT_DLP_PORTAL_ROOT` (`YT_DLP_GUI_ROOT` still accepted); `install-service.sh` removes a unit left under the old name. Re-run `pip install -e .` after updating.

### Added
- **About page** — project name, version, repository link, licence, Python/Flask/dotenv/Werkzeug versions, platform, key paths and drive space, from `/api/about`.
- **Downloads location setting** — `DOWNLOAD_LOCATION` in `.env` (absolute, `~`-relative or root-relative; blank = `<project root>/downloads`), followed live by listing, serving, deleting, converting and yt-dlp's `-o`, no restart needed.
- **Storage panel** on Settings — resolved folder path plus free and total size of that drive in GB with a usage bar, from `/api/storage`.
- **URL scrubbing** — everything from the first `&` is dropped from pasted download/play URLs (`watch?v=ID&t=30s&si=…` → `watch?v=ID`), controlled by `IGNORE_URL_PARAMETERS`, on by default.
- **Double-quoted `.env`** — every value written as `KEY="value"` by a custom writer that preserves comments and key order and saves atomically, replacing python-dotenv's single-quote style.
- **Audio page bulk delete** — the Audio list gained its own selection bar with a working *Delete Selected*.
- **Bitrate column on Videos** — audio bitrate shown next to the container type, matching the Audio page.
- **FLAC and AAC in the Videos convert menu**, and conversion refuses to inflate quality: target bitrate capped at the source for lossy targets, lossless WAV/FLAC encoded with no bitrate argument.
- **Actionable binary errors** — "FFmpeg not found at … Check Binary Paths in Settings" instead of a bare `FileNotFoundError` escaping a worker thread.
- **Binaries page redesign** — detected version per tool, an explicit *Not found* icon otherwise, configured path with its resolved target and an explanatory note; the view refreshes straight after saving Settings so a corrected path flips *Not found* to a version.
- **`scripts/` — Linux systemd service**: `install-service.sh` built a venv, installed the package, rendered `yt-dlp-portal.service.template` with real paths and installed the unit as a user or system service (removed in 0.6.1).
- **Binary path resolution** (`_binary_path()`) — relative settings such as `bin/yt-dlp` resolve against the project root rather than the CWD, so systemd, a Windows shortcut or any folder works; a missing `.exe` is filled in on Windows.
- **Project-root detection for installed layouts** — honours `YT_DLP_PORTAL_ROOT`, else the first candidate containing `.env`/`pyproject.toml`, so a non-editable install no longer points `downloads/` and `.env` into the venv.
- **ffprobe extracted with ffmpeg** — the Binaries *Update* copied ffprobe from the same archive, so bitrate reporting works without a system-wide ffprobe.
- **Node.js fallback** — if `NODE_PATH` points at something that does not exist, `node`/`nodejs` are tried before giving up, and the Binaries page says which path was used.
- **Binaries page shows resolved paths** (`setting → absolute path`) so a wrong relative or extension-less path is visible instead of failing silently.

### Fixed
- **Delete confirmation ignored Cancel** — two click handlers on the same button meant dismissing one prompt still ran the other; one shared modal now lists exactly which files are going and Cancel genuinely cancels.
- **Download log showed everything on one line** — `.log-area` had no `white-space` rule, so yt-dlp's newlines collapsed into spaces.
- **Leaving Download wiped the previous run** — navigating there now clears only the URL field; progress and log stay until *Start Download*.
- **`_remove_existing_files()` raised `NameError`** on every download start after the downloads-location change (a `settings` local out of scope).
- **Conversion filenames carried `_converted`** — outputs use the clean name (`Title.mp3`) and qualify it with the bitrate or a counter only when that name is taken.
- **`/api/delete-download` could delete files outside `downloads/`** — `filename=../HANDOFF.md` was joined onto the downloads directory and unlinked; filenames are now confined to it (also `/api/convert` and `/api/file-info`).
- **Re-download cleanup never matched anything** — the raw title from `--print title` was compared against files written under `--restrict-filenames`; yt-dlp's predicted filename via `--simulate --print filename` is used instead, which reports the real path without downloading a byte.
- **`/api/file-info` always returned no bitrate** — it referenced an undefined `settings` variable and a bare `except` swallowed the `NameError`; ffprobe is also resolved next to the configured ffmpeg rather than assumed to be on PATH.
- **Binary downloads could pick the wrong file** — archive matching accepted any entry containing "ffmpeg" (the BtbN build's `bin/` directory entry, `LICENSE.txt`); entries are filtered to regular files and matched by exact basename, OS-aware (`ffmpeg.exe` on Windows).
- **`tarfile` extraction deprecation** — extraction passes `filter='data'` (with a fallback for older interpreters) so archives cannot write outside the temp directory or restamp metadata.
- **Windows executable filtering accepted any file** — `_is_executable()` keyed off `platform.system()` while the download helpers used something else; all OS branching now uses `os.name`, with Windows relying on extensions only.
- **Windows drive listing hardened** — probes via `Path.is_dir()` and tolerates non-`OSError` failures from removable/network drives.
- **`main()` ignored `.env` for HOST/PORT** — it read `os.getenv()`, which never sees values written by the Settings page; it now uses the same live reader, tolerates a malformed `PORT`, and anchors the working directory to the project root.
- **Node default command** — defaults to whichever of `node`/`nodejs` actually exists instead of hardcoding `nodejs`, which is absent on Windows/macOS/RHEL.

### Removed
- **In-app binary updating UI** — the Update buttons and their progress notifier left the Binaries page (the `/api/update-binary` endpoint remains for API use); updating is documented in the page note instead.

## [0.2.0] - 2026-10-10

### Added
- **Cross-platform file browser** — lists drive letters on Windows and the filesystem root on Linux/macOS, so Browse works out of the box on either OS.
- **Executable filtering** — binary pickers offer only runnable files (`.exe`/`.cmd`/`.bat` on Windows, `X_OK` on POSIX).
- **Editable path bar** in the browser to type or paste a deep path and jump straight to it.
- **Node.js wired into yt-dlp** — downloads pass `--js-runtimes node:<path>` when Node is detected, fixing YouTube `HTTP 403` / "no supported JavaScript runtime".
- **Node.js minimum-version check** (>= 22.0.0) surfaced on the Binaries page with an explicit warning when too old.
- **Binaries page shows the configured path** for each tool, making misconfigured paths obvious.

### Fixed
- **Browse returned "Access denied"** — the endpoint whitelisted only `/usr/bin`, `/usr/local/bin`, `downloads/` and `bin/`, none of which are usable roots on Windows; navigation now works across the whole filesystem.
- **Settings appeared not to save** — `get_settings()` read `os.environ`, populated once at startup, so `.env` writes were invisible until restart; the file is now read live.
- **Download options silently ignored** — `build_yt_dlp_cmd()` looked up uppercase keys (`DEFAULT_FORMAT`, `SUBTITLES`, `MERGE_OUTPUT`, `POSTPROCESSOR`) while settings are stored lowercase, so format/subtitles/merge/post-processing never reached yt-dlp.
- **Unreadable folders no longer abort the listing** — per-entry permission errors are skipped instead of failing the request.

## [0.1.0] - 2026-10-09

### Added
- **Browse buttons** for binary paths (yt-dlp, FFmpeg, Node.js) in Settings.
- **File browser modal** for navigating the server filesystem and selecting binaries.
- **Grouped settings sections**: Binary Paths, Video Settings, Audio Settings.
- **Directory browsing endpoint** (`/api/browse-directory`) with security restrictions.
- **Node.js path support** for YouTube extraction (required for modern YouTube formats).
- **Binaries page** renamed from "Updates & Versions" to show binary availability status.
- **Binary status indicators** showing whether each binary is found, up-to-date, or missing.

## [0.0.4] - 2026-10-09

### Fixed
- **Node.js path visibility** — the nodejs path now loads and displays in the Settings GUI.
- **Video conversion** — 0-byte output fixed by encoding properly instead of stream-copying.
- **Settings persistence** — partial saves no longer wipe existing settings.

## [0.0.3] - 2026-10-09

### Added
- Responsive design for mobile, tablet, desktop (1080p+) and extra-large screens.
- File type badges with colour coding (MP4 green, MKV blue, WEBM orange, MP3 red, WAV purple, FLAC yellow, AAC light blue).
- Select All checkbox in the downloads table header for bulk operations.
- Convert button per file with a dropdown: MP4, MKV, WEBM, MP3, WAV.
- Backend `/api/convert` endpoint using ffmpeg for format conversion.
- Real-time conversion progress notifications.
- Wider table layout on large screens — no more cramped columns.

### Changed
- Default post-processor changed from `none` to `mkv`.
- Table column widths adjusted per screen-size breakpoint.
- Improved spacing and font sizes across all breakpoints.

## [0.0.2] - 2026-10-09

### Added
- Dynamic version management via `__init__.py` as the single source of truth.
- `/api/version` endpoint returning the current package version.
- Version displayed in the sidebar header and footer.
- `pyproject.toml` uses dynamic versioning (`attr:` syntax).
- Semantic versioning (semver) for all releases.

### Changed
- Version bumped from `0.0.1` to `0.0.2`.

## [0.0.1] - 2026-10-09

### Added (Initial Release)
- Browser-based yt-dlp frontend with a dark theme UI.
- Download page with URL input, quality/format selection and post-processing options.
- Downloads browser page to view and re-download files.
- Settings page for configuring yt-dlp & FFmpeg paths.
- Live progress bar with terminal-style log output.
- CLI entry point (`yt-dlp-portal`).
- MIT License.
- Full documentation.

## Rationale archive — traps no version entry carried

Operational and testing rules learned the hard way that never belonged to a single release; the history behind `HANDOFF.md` §3/§4, with each rule's guarding suite named in `tests/README.md`. (The separate `HANDOFF-DETAIL.md` rule table was dropped 2026-10-14 — one handoff file is authoritative now.)

- **dotenv double-quote escaping** (verified empirically): inside `"…"` a lone backslash starts an escape, so `C:\bin` read back as `C:<backspace>in`; `_quote_env_value()` doubles backslashes on write (`"D:\\Media\\ffmpeg.exe"`), and values must never contain `${` because it expands in both quote styles with no working escape. Reverting to `set_key()` reintroduces the corruption.
- **`save_settings()` writes only the keys present and never deletes** — a partial payload once would have wiped the binary paths.
- **The downloads directory is dynamic** — routes use `get_downloads_dir(settings)`, one by one; `_remove_existing_files` crashed with `NameError: settings` referencing a local out of scope, so any new code path must be checked.
- **`_downloads_child()` returns a `Path`, which is always truthy**, so `if not _downloads_child(...)` never means "the file is missing"; the CPU-fallback check in `/api/convert` made exactly that error before being fixed to `.exists()` / `.is_file()`.
- **Cleanup must not probe with WHEN stages** — globbing a title broke on `[ ] ( )` (fnmatch syntax), so cleanup predicts the name with `--simulate --print filename`; `after_move:`/`before_dl:` were tried first and pulled a real 722 MB download.
- **Node versions compare as tuples** — string ranking put `9.x` above `22.x`.
- **`_read_env()`'s process-environment fallback is an explicit key tuple** — `HW_ACCEL_ENABLED`/`HW_ENCODER` were left out, so systemd `Environment=` lines were ignored for them while `.env` worked; every new setting key must be added to that tuple.
- **A refused log directory must not stop the app**, and error hooks must *return* `HTTPException`s rather than re-raise them (re-raising made Flask log a full traceback for an ordinary 404).
- **`pkill -f <app pattern>` kills the command running it** — the pattern matches the invoking shell's own cmdline (exit 143, twice); kill the saved PID or scan `/proc/*/exe`.
- **Test recorders must satisfy both subprocess APIs** — patching `app.subprocess.Popen` patches the stdlib module, so `subprocess.run()` (the ffprobe bitrate call in `/api/convert`) receives the fake too and needs `args`, `communicate()` and the context-manager protocol.
- **Flask refuses `@app.route(...)` after the first request**, so error handlers are exercised by calling them inside `test_request_context` with a live exception instead of registering a throwaway endpoint.
- **A driver refusing something is not "no GPU"** — `Cannot get the preset configuration: unsupported param (12)` means NVENC exists but rejects *that preset*, so retrying simpler argument sets is the default and only an explicit absent-device signature or a timeout ends the ladder; a whitelist of parse-error messages was the 0.4.1 mistake and disabled a working card.
- **An absent device is discovered once per family** — `h264_nvenc`'s verdict carries to `hevc_nvenc`/`av1_nvenc` as `not re-tested: …` with zero extra encodes (measured 10 encodes / 3.6 s down to 3 / 1.3 s), and inherited rows say so rather than pretending to have been independently tested.
- **Never re-render identical content on a timer** — rewriting the hardware row list each poll tick made Settings look like it was refreshing itself; payloads are fingerprinted, rows appended, polling stops when the page is not visible.
- **A cancellable job must publish its process handle outside the dict it serves to the browser** — `app.job_processes` is separate from `job_tracker` because `/api/job/<id>` jsonifies the latter and a `Popen` is not serialisable; and `_cancel_job()` must snapshot `list(...values())` before terminating, because the worker thread drops its own entry in a `finally` at the very moment Stop kills that process (iterating it live raised "dictionary changed size during iteration" and left ffmpeg encoding).
- **A Stop is not complete until the job says what it deleted** — the message alone only reaches a 2.5 s toast, so `_cancel_job()` appends it to `job["log"]` as well, which is what lets the tray row keep explaining the cleanup after the toast is gone.
- **Where a conversion's UI lives is a visibility decision, not a cosmetic one** — `#conversion-tray` inside `#page-download` made a job collapsed while on Videos/Audio invisible (`.page { display:none }`), and a popup that could be closed independently of the bar was what let an encode run with no UI at all; one row, on the page the conversion is started from, removes both failure modes.
- **HANDOFF drifted behind the code** (it said v0.3.2 while `__init__.py` said 0.3.3) — the version↔CHANGELOG assertion in `test_features.py` exists because of that drift; keep it and update the handoff's state sections whenever a version moves.
- **`dynamic = ["version"]` must stay inside `[project]`, before any `[project.*]` table** — a later table swallows it, setuptools then demands a literal version and `pip install <dir>` dies with "`project` must contain ['version']" while `pip install -e .` never notices; the unit installs non-editably, so this is a deployment blocker. Guarded in `test_features.py` and verified against a real failing venv install.
- **The traversal guard is layered** — separator rejection, `Path(name).name != name` and `candidate.parent != downloads_root` all stand in `_downloads_child()`; neutering one layer still passes the whole suite (defense in depth hides itself from single-layer mutations), so keep all three when refactoring.
- **Watching a background job must never be what restarts it** — a poll loop that re-sends `?refresh=1` turns one user action into detection runs until the page is left; ask for a refresh once, then read with `?probe=0`, and give the run a generation so a late finisher cannot publish over a newer run.
- **Two views of the same fact drift apart** — the Binaries page and About's Binaries rows each decided "found" their own way, and only one was read-only; a status page should report, and only one control should be able to start work.
- **A test probe must create its own fixture**, never borrow a file that merely happens to be in the checkout — and **assert computed visibility, not `classList.contains('active')`**: jsdom does no layout, geometry is always 0×0, and a class check is exactly the blind spot that once shipped a blank page.

[0.6.4]: https://github.com/madmickstar/yt-dlp-portal/compare/v0.6.3...v0.6.4
[0.6.3]: https://github.com/madmickstar/yt-dlp-portal/compare/v0.6.2...v0.6.3
[0.6.2]: https://github.com/madmickstar/yt-dlp-portal/compare/v0.6.1...v0.6.2
[0.6.1]: https://github.com/madmickstar/yt-dlp-portal/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/madmickstar/yt-dlp-portal/compare/v0.5.0...v0.6.0
[0.2.0]: https://github.com/madmickstar/yt-dlp-portal/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/madmickstar/yt-dlp-portal/compare/v0.0.4...v0.1.0
[0.0.4]: https://github.com/madmickstar/yt-dlp-portal/compare/v0.0.3...v0.0.4
[0.0.3]: https://github.com/madmickstar/yt-dlp-portal/compare/v0.0.2...v0.0.3
[0.0.2]: https://github.com/madmickstar/yt-dlp-portal/compare/v0.0.1...v0.0.2
[0.0.1]: https://github.com/madmickstar/yt-dlp-portal/releases/tag/v0.0.1

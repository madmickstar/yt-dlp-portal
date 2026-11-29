# tests/

Cross-platform checks for the filesystem-facing code. Run them on **Windows** (your
testing target) and **Linux** (deployment target) — they are OS-neutral and skip
checks that only make sense on the other platform instead of failing.

No third-party test framework required; each file is a standalone script.
Current status: 9 Python suites, **728** assertions, all passing on Linux, plus
`tests/ui_check.js` (117 checks on a GPU-less host; 116 when an encoder is detected) when Node and jsdom are available.

They also pass **straight out of a release archive** — no `.env`, no `bin/` binaries,
foreign working directory — which is how they get run on a fresh install. Two suites hold
one assertion each that exists only to prove the project's own `.env` survived, and a fresh
checkout has none, so `test_hardware.py` reports 263 there instead of 264 and
`test_logging.py` 86 instead of 87 — **726 out of 728** in an extract.

## Run everything

```bash
python3 tests/test_crossplatform.py
python3 tests/test_windows_sim.py
python3 tests/test_node_detect.py
python3 tests/test_hardware.py       # GPU detection + conversion commands
python3 tests/test_logging.py        # rolling log files, levels, what gets recorded
python3 tests/test_redownload.py      # needs network + a yt-dlp binary
python3 tests/test_queue.py           # download queue; no network or binary needed
python3 tests/test_update_binary.py   # needs network (downloads real binaries)
```

Windows: `py tests\test_crossplatform.py` (or activate the venv first), and
`node tests\ui_check.js http://127.0.0.1:5000` once `npm install jsdom` has been run
inside `tests/`.

Each prints `PASS`/`FAIL` lines and exits non-zero if anything failed. A suite that
prints only `SKIP ...` means a prerequisite was missing (no network, no binary), not
a failure.

## What each suite covers

| Suite | Covers |
|-------|--------|
| `test_crossplatform.py` | Project-root and path resolution from a foreign CWD, binary resolution (`bin/…`, bare PATH names, absolute, `~`, missing), ffprobe discovery, archive extraction (tar.xz + zip), title matching with `[ ] ( )`, all file endpoints including traversal attempts, `.env` round-trip of a Windows path |
| `test_windows_sim.py` | Forces `os.name == "nt"` and a Windows-flavoured `Path` so the Windows-only branches actually execute on Linux: drive listing, extension-based executable filtering, `.exe` inference, `C:\` parent handling, per-OS/arch download URLs, chmod being skipped |
| `test_node_detect.py` | Node fallback when `NODE_PATH` is wrong, minimum-version detection, no flag emitted when nothing is runnable, the missing-Node warning About shows |
| `test_hardware.py` (264) | GPU encoding: encoder tables self-consistent, per-family argument recipes, **every recipe option verified against `ffmpeg -h encoder=…`** so an invented flag fails loudly, `-encoders` parsing (legend rows are not encoders), auto-selection order and stale-choice fallback, cache key invalidation and background probing, `.env` round-trip of `HW_ACCEL_ENABLED`/`HW_ENCODER`, and `/api/convert` command construction with the subprocess recorded — off/on, VAAPI device ordering, container rules (no H.264 in WebM), **encoder chosen per target** (`vp9_qsv`/`vp8_vaapi` selected for a WebM job when that is all the machine has, `av1_nvenc` on an NVIDIA box, H.264 kept for MP4, and an explicit `HW_ENCODER` that cannot serve the target yielding to one that can), QSV `-low_power` offered to VP9/AV1 but withheld from H.264/HEVC and only when the build declares it, the probe budget covering every candidate at once (`HW_MAX_PROBES >= len(HW_AUTO_ORDER)`), CPU retry after a refused GPU encode, audio never receiving hardware arguments. Also covers the **build differences that broke a real Windows install**: help text scanned for declared options and accepted preset values, an older NVENC (no `p1..p7`) resolved to `-preset hq` with the doomed `p5` command provably never issued, retries only on argument complaints, deadline truncation, incremental progress callbacks. Host-independent: a stub ffmpeg stands in for "GPU works", "GPU does not" and "GPU works but this build is old", so it passes identically either way |
| `test_logging.py` (87) | Rolling file logging: defaults really 10 MB × 6 files with the total cap stated; level parsing (unknown values fall back loudly, not silently); size/count clamping; `LOG_DIR` resolution relative/absolute/`~`/empty; an unwritable directory degrading to console instead of crashing; handlers replaced rather than stacked (double logging) and `propagate=False`; rotation producing `.1`/`.2`, stopping at `backupCount`, no file past its cap; INFO recording method+route+status+duration but never full URLs; static assets silent until debug; job queue/completion naming the encoder that ran, GPU-refusal warning, settings key names without values, restart reminders; `.env` round-trip and process-env fallback; `/api/diag` and `/api/about` saying where the logs are and whether writing them works |
| `test_queue.py` (23) | Download queue with a stand-in yt-dlp process: only one job runs at a time and in the order added, `ahead` counts, pause/resume/cancel of waiting jobs (404/409 cases), a paused job is skipped but keeps its place, cancelling the running job stops its process and frees the worker, the worker goes idle and restarts on resume, a cancelled re-download restores the original file and removes the partial, `clear-jobs` keeps active jobs, bad input never 500s |
| `test_redownload.py` | Re-download cleanup: yt-dlp's predicted filename must match what lands on disk under `--restrict-filenames`; sidecars cleared; derived and unrelated files preserved |
| `GET /api/diag` (not a file) | The diagnostic is an endpoint, not a script: served build, resolved project root, which `.env` was found (or a stray `.env.txt`), host/port actually bound, drive space, asset timestamps, log location/size. `test_features.py` asserts every key it must provide, and that no `scripts/` directory ships |
| `ui_check.js` (optional) | Drives the real page in a DOM and asserts what renders: every nav item, Settings fields holding persisted values, the hardware panel settling to an answer that names the FFmpeg under test and explains every unusable encoder, About rows, Binaries labels — including the About status lists: three binary rows whose pill is `detected=status-ok` / `not detected=status-bad` / `not usable=status-warn`, a red row naming the path it tried, the hardware verdict being green, red or an honest amber, and (this host has no GPU) the renderers fed the report a Windows box with a working card produces, asserting green rows that name the encoder in use, its device chain and the flags that were proven. This is how "About page is blank" was traced to cached assets rather than the server. Needs Node + `npm install jsdom` in `tests/`, plus a running app:
`node tests/ui_check.js http://127.0.0.1:5000` (117 checks; five menus — Download, Videos, Audio,
Settings, About — since the Binaries menu was removed in 0.6.4; needs at least one video file in
`downloads/` before the Videos convert-menu checks can render — a throwaway
`ffmpeg -f lavfi -i color=c=black:s=64x64:d=1 downloads/ui-check-fixture.mp4` is enough). It also fetches the declared tab icon from the live server (an `<link>` to a path the app does not serve is a 404 a browser hides), and asserts the Download page renders URL → options → Start Download in document order, the button visible through its ancestor chain and inside the same card as the URL. It walks each page's
ancestor chain with `getComputedStyle` — asserting only the `.active` class missed
the nested-section bug that made About render blank. It also drives the **conversion bar**: it
exists on the Videos page only, starting a conversion renders its row there at once with no floating
popup rendered anywhere and exactly one control — Stop while the job runs, Close once it does not,
neutral rather than red — its log box scrolls at about four lines rather than growing without bound,
a finished row does not retire itself, a running job's row is hidden while another page is shown and
renders again on returning to Videos, and a job the server cannot answer is reported (`failed`, Close
offered) instead of vanishing while ffmpeg still runs. It also drives **hardware detection** against
the live server with a fetch wrapper that emulates a slow host: opening Settings asks for no fresh
detection run, Re-detect is disabled and reads "Testing…" while its run is watched, every poll after
the one refresh reads `?probe=0` only, one action starts exactly one detection run however often the
button is clicked, and the panel settles by itself instead of detecting forever. It also asserts that
**About carries no control that could start a probe** — no `#about-hw-test`, exactly one button (its
Refresh) — and that About's Binaries card still explains how to update a tool |
| `test_update_binary.py` | `/api/update-binary` end to end against a scratch project copy: download, extract ffmpeg **and** ffprobe, executable bit, `.env` updated, setting resolves |
| `test_features.py` (218) | `.env` double-quote round-trips (Windows paths, booleans, embedded quotes, comments and key order preserved), downloads-location resolution and live switching, `/api/storage` GB maths, URL scrubbing cases, conversion bitrate capping + clean filenames + collision handling, actionable missing-binary errors, `/api/about`, `/api/diag` and `/api/version` identity, the systemd unit (fixed not templated, GPU left reachable, root pinned) and `docs/install-linux.md`, `pyproject.toml`'s dynamic-version placement, the About payload (`binaries` rows carrying label/configured/resolved/found/note, a not-found row naming a path, the Node minimum, `hardware` present **without** starting a probe), plus static wiring checks on template/JS/CSS (the status pills exist in the JS and are styled in the CSS), and release hygiene: every shipped document names `github.com/madmickstar/yt-dlp-portal`, no `<user>`/`<your-user>` placeholder survives anywhere, `pyproject.toml` declares a real author, and the README credits its styling to no other project; also the favicon (both icon files served 200 and non-empty, `no-cache` like every other asset, links cache-busted with the version, the SVG reusing the sidebar polygon instead of inventing a shape, `favicon_svg` stamped in `/api/diag`) and the Download page order `#url-input` → `#postprocessor-select` → `#start-btn` → `#progress-area`, which is what keeps Start Download under the options and inside the same card; plus **stopping a conversion** end to end against a stub ffmpeg that writes a partial output and then sleeps (host-independent, `.cmd` wrapper on Windows): Stop terminates the encode, names and deletes the unfinished file, leaves the converted-from file intact, reports `cancelled` without flipping back to completed, is idempotent on a second press, 404s an unknown job, 409s a download job with an explanation, leaves a **completed** job's output alone, and cannot delete outside `downloads/` through a traversal in `output_file` |

`_common.py` provides `shipped_env()` / `seed_env()` for this reason: suites copy the
project's `.env` when it exists and fall back to `.env.example` otherwise. Never add a
bare `shutil.copy2(app.ENV_PATH, ...)` — that is what broke running the suites from an
extract.

## Guardrails these tests enforce

- Never execute a configured binary without `_binary_path()`.
- Filenames reaching `downloads/` must stay inside `downloads/`.
- Match saved files by stem; never glob on a video title.
- Branch behaviour on `os.name`, not `platform.system()`.
- `_chmod_exec()` instead of `os.chmod(..., 0o755)`.
- `ffmpeg -encoders` is a build inventory, not a capability report: hardware
  encoders are only offered after a real test encode succeeds. Never replace the
  probe with a feature-list check.
- Nor may encoder arguments be assumed. They are assembled from what
  `ffmpeg -h encoder=<name>` declares, retried down to plain defaults when a build
  refuses them anyway, and the set that opened is recorded and reused by conversions.
  An older NVENC rejects `-preset p5` outright — hardcoding it disabled GPU encoding on
  a machine that had a working card.
- Detection publishes each finished encoder while still running; a poll that gives up
  early shows "Testing…" forever even though the answers exist server-side.
- A device chain is a guess until it is probed. Windows Quick Sync needs D3D11VA; the Linux
  qsv chain fails there in a way that looks identical to having no Intel GPU at all.
- Runtime-absent signatures must cover each OS (`nvcuda.dll`, libva init failure, no D3D11VA
  adapter), or a missing driver gets reported as the app's failure.
- Help output can be *silent* rather than negative: some builds print an encoder header
  with no options at all. Empty options must mean "try each plausible spelling", never
  "assume the first preference" — that miss cost a working NVIDIA card its GPU encode.
- Failures are classified (`driver_refused`, `device_missing`, `timeout`, `arguments`) so
  the panel gives actionable advice. "No GPU present" and "GPU present, driver refused the
  session" need opposite fixes and must not share one message.
- Encoder argument sets come from what the build declares (`ffmpeg -h encoder=`), never
  from hardcoded names. A rejected option aborts the whole encode rather than being
  ignored — which is how 0.4.0 reported every NVIDIA encoder as unusable on older FFmpeg.
- Detection publishes each finished encoder while still running. A poll loop that gives up
  early looks identical to a hung probe from the user's side, and is far harder to notice.
- Rendering happens on content change only. Rewriting the row list every tick makes the page
  look like it is refreshing itself, which reads as a bug even when the data is correct.
- Polling stops when Settings is not visible, and conversions must never start a probe —
  background ffmpeg spawns during unrelated work are indistinguishable from misbehaviour.
- An absent device is judged once per family, not once per codec (`not re-tested: …`).
- Logging is set up once per process: replace your own handlers by name, keep
  `propagate=False`, and never let importing the package create files in the checkout
  (`delay=True` + `_common.load_app()` pointing `LOG_DIR` at a temp directory).
- INFO must not contain full URLs or command lines. That is what `debug` is for — and the log
  file is the artefact most likely to be attached to a bug report.
- Conversions are gated by cost, not just capability: MKV copies packets (no encoder needed),
  MP4/WebM re-encode and are refused only once detection has positively found nothing — an
  un-probed server must not block work it has never measured.
- A panel that lists failures nobody can act on reads as broken. Show detections; say
  "not detected" once, and disable the control that cannot do anything.
- A green binary row means **it ran and printed a version**, not that a file exists: a 2019
  FFmpeg is present, runnable and useless for GPU encoding. Every no must name what it tried,
  and "not tested yet" must never be coloured like a failure or a success.
- Hardware encoding is for video. An audio target must never receive GPU arguments,
  and a container must never be handed a codec it cannot hold (H.264 in WebM). The encoder is
  therefore chosen **per target**, and an encoder absent from `HW_VIDEO_ENCODERS` is never probed
  at all — that omission, not a missing flag, is what made mp4 → WebM CPU-only on Intel.
- `.env` values are always double-quoted with backslashes doubled, so Windows paths
  survive python-dotenv's escape handling. Don't switch back to `set_key()`.
- The downloads folder comes from `get_downloads_dir()`, never the module-level
  `DOWNLOADS_DIR`, so `DOWNLOAD_LOCATION` takes effect without a restart.

- A **Stop button must reach the process**, not just the page: the live child is recorded per job
  in `app.job_processes`, deliberately outside `job_tracker` (which `/api/job/<id>` jsonifies, and
  a `Popen` is not serialisable), and terminated `terminate()` then `kill()`. Terminating an encode
  without deleting what it wrote leaves a truncated file that reads as a finished one.
- Iterating a job's process handles must **snapshot them first**: the worker thread drops its own
  entry in a `finally` at the moment Stop kills that process, so iterating live raised
  "dictionary changed size during iteration" and left ffmpeg encoding anyway.
- A conversion has **one window**, and it is the bar on the page conversions are started from: a
row built when the job starts, kept until closed, with one control that is Stop while the job runs and
Close only once it does not. A second UI (a floating popup that can be closed independently of the bar)
is what let an encode run with no visible controls at all.
- **Polling a background job must not be able to restart it.** `loadHardware` used to re-send
`?refresh=1` on every tick of its own wait loop, so one Re-detect press ran test encodes over and over
until Settings was left; the refresh is asked for once, the rest of the watching reads `?probe=0`, and
`_HW_CACHE["generation"]` lets only the run being watched publish.
- A cancelled job must not be resurrected by its own worker — `cancel_requested` blocks the CPU
  fallback retry and the read loop, and a job stopped while still `pending` never starts. The
  cleanup belongs in `job["log"]` as well as `message`, because a 2.5 s toast is not a record.

Tests write only to temp directories and a scratch copy of `.env`; the project's own
`.env` and `bin/` are never modified. `test_features.py` snapshots the real `.env` bytes
at start and fails if anything changes them — that guard caught a section which had been
writing HOST/PORT into the live config.

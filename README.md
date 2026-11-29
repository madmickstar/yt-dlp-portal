# yt-dlp Portal

A browser-based frontend for [yt-dlp](https://github.com/yt-dlp/yt-dlp): download, convert and
GPU re-encode from a dark web UI, on Windows or Linux.

## Features

- **Download videos** from YouTube and 1000+ sites by pasting a URL
- **URL scrubbing** — tracking parameters from the first `&` onwards are dropped before yt-dlp sees them
- **Play videos** in-browser before downloading via a direct stream URL
- **Quality/format selection** — Best, MP4, WebM, WAV, MP3
- **Post-processing** — re-mux to MP4/MKV or extract audio
- **Subtitle support** — download subtitles and auto-captions
- **Settings page** — binary paths, downloads location and URL handling, saved to `.env`
- **Storage panel** — downloads folder plus free/total space of its drive in GB
- **Downloads browser** — Videos and Audio lists with type and audio bitrate, bulk select and delete
- **Conversion** — MKV is a stream-copy remux; MP4/WebM re-encode and are offered only when a hardware encoder was detected
- **GPU video encoding** *(opt-in)* — real test encodes decide which backends work, conversions fall back to the CPU automatically
- **About page** — build, repository and licence up front, then a green/red status row per binary (yt-dlp, FFmpeg, Node.js) with its detected version and the path each setting resolved to, plus a read-only row for hardware encoding
- **Download queue** — downloads run one at a time, in the order added; waiting videos can be paused or cancelled, and the running one can be cancelled
- **Live progress** — real-time progress bar plus terminal-style log output
- **Version tracking** — `/api/version`, About, `--version` and [CHANGELOG.md](CHANGELOG.md) all report the same build

## Quick Start

### Prerequisites

- Python 3.10+
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) installed (in PATH or `bin/yt-dlp`)
- [FFmpeg](https://ffmpeg.org/) installed (in PATH or `bin/ffmpeg`)
- [Node.js](https://nodejs.org/) **22.0.0 or newer** - required by yt-dlp for YouTube
  extraction. Older builds fail with `HTTP Error 403: Forbidden`. Set its location in
  Settings, then check **About → Binaries** for a green *detected* row.

### Installation (from PyPI — future)

```bash
pip install yt-dlp-portal
yt-dlp-portal
```

### Installation (from source)

```bash
git clone https://github.com/madmickstar/yt-dlp-portal.git
cd yt-dlp-portal
pip install -e .
yt-dlp-portal
```

Or run directly without installing:

```bash
pip install flask python-dotenv
python -m yt_dlp_portal.app
```

Then open **http://localhost:5000** in your browser.

### Something not working?

Open **`GET /api/diag`** on the portal (from the broken machine's browser, or
`curl http://127.0.0.1:5000/api/diag`) and paste what it returns:

```jsonc
// version, python/os, project_root, env_file + env_found, stray .env.txt,
// downloads + drive space, host/port actually bound, asset timestamps,
// log directory/size/level, started_at, pid
```

It answers the two questions a remote report cannot: *am I running what I
installed?* (served build versus asset timestamps) and *did it find its settings?*
(`env_found`). The About page shows the same facts as rows, and reports its own
failure rather than rendering blank.

### Run as a service (Linux)

A ready-to-use systemd unit ships in the repo at
[`systemd/yt-dlp-portal.service`](systemd/yt-dlp-portal.service): it runs the app from
`/opt/yt-dlp-portal/.venv` as a dedicated `yt-dlp-portal` account, restarts it on failure,
and logs to the journal. There is no installer script — copy the unit and follow the steps:

```bash
sudo cp /opt/yt-dlp-portal/systemd/yt-dlp-portal.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now yt-dlp-portal
journalctl -u yt-dlp-portal -f
```

Full walkthrough — clone, venv, binaries, `.env`, service account, GPU access for hardware
encoding, verification and uninstall: [docs/install-linux.md](docs/install-linux.md).

## Binary Setup

Place yt-dlp and FFmpeg binaries in the `bin/` folder:

```bash
cd yt-dlp-portal/bin
# Linux/macOS
curl -L https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp -o yt-dlp
chmod +x yt-dlp
curl -L https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz | tar -xJ --strip-components=1 ffmpeg-*-static/ffmpeg
mv ffmpeg bin/ffmpeg

# Windows (place .exe files here)
# Copy yt-dlp.exe and ffmpeg.exe into bin/
```

The default settings point to `bin/yt-dlp` and `bin/ffmpeg`. Change these in **Settings** if needed.

Relative paths such as `bin/yt-dlp` are resolved against the project root, not the
directory you happened to start the app from, so they behave identically from the
CLI, a venv, or systemd. On Windows a missing `.exe` is filled in automatically,
and **About → Binaries** shows `setting → resolved path` so a wrong path is visible.

FFmpeg static builds ship `ffprobe` next to `ffmpeg`; put both in `bin/`, since that is
what the Videos/Audio bitrate reporting needs — there is no in-app updater.

## Configuration

Edit `.env` directly or use the **Settings** page in the web UI:

| Key | Default | Description |
|-----|---------|-------------|
| `YT_DLP_PATH` | `bin/yt-dlp` | Path to yt-dlp binary |
| `FFMPEG_PATH` | `bin/ffmpeg` | Path to FFmpeg binary |
| `NODE_PATH` | `node` | Node.js used by yt-dlp for YouTube |
| `DEFAULT_FORMAT` | `bestvideo+bestaudio/best` | yt-dlp format selector |
| `OUTPUT_TEMPLATE` | `%(title)s.%(ext)s` | Output filename template |
| `SUBTITLES` | `false` | Auto-download subtitles |
| `MERGE_OUTPUT` | `true` | Merge separate streams |
| `POSTPROCESSOR` | `mkv` | none / mp4 / mkv / audio |
| `DOWNLOAD_LOCATION` | `downloads` | Where files are stored; relative to the project root, or absolute / `~` |
| `IGNORE_URL_PARAMETERS` | `true` | Drop everything from the first `&` in a pasted URL |
| `HW_ACCEL_ENABLED` | `false` | Re-encode video on the GPU when converting (video only) |
| `HW_ENCODER` | *(empty)* | Specific encoder such as `h264_nvenc`; empty means Auto |
| `LOGGING_ENABLED` | `false` | Whether to write `logs/portal.log` at all; console output is unaffected either way |
| `LOG_LEVEL` | `info` | `debug`, `info`, `warning`, `error`, `critical` — restart to apply |
| `LOG_DIR` | `logs` | Where `portal.log` lives; relative to the project root, or absolute / `~` |
| `LOG_MAX_MB` | `10` | Size each log file reaches before rolling over |
| `LOG_BACKUP_COUNT` | `5` | Numbered copies kept beside it (`portal.log.1` … `.5`) |

Binary settings may be relative (`bin/ffmpeg`), absolute, start with `~`, or be a
bare PATH command (`ffmpeg`). On Windows both separators work and `.exe` is
optional — the path each setting resolved to is shown on **About → Binaries**.

### Hardware Acceleration (`HW_ACCEL_ENABLED` / `HW_ENCODER`)

Converting a video means re-encoding it, which is the one job here a graphics card does far faster than a CPU, so tick **Settings → Hardware Acceleration → Use the GPU…** and leave the encoder on *Auto*. Listing an encoder is not the same as having a GPU — `ffmpeg -encoders` reports what was compiled into the build even when no device is reachable — so the panel decides by running a short real encode per candidate, quotes each failure with ffmpeg's own message (`Cannot load libcuda.so.1`, `No VA display found for device /dev/dri/renderD128`, …), and picks the argument set your particular FFmpeg build actually accepts rather than assuming one; backends that cannot exist on your OS are not probed at all, a working row shows the whole combination that opened (device chain, upload filter and rate control), and anything that fails is labelled with its cause (`no device`, `driver refused`, `no frames`, `no working flags`, `timed out`) so the fix is obvious. If a hardware encode then refuses a specific file — session limits, another process holding the device, an unusual resolution — the job retries once on the CPU and says so in its log, so the file still arrives. Audio targets (MP3/AAC/FLAC/WAV) have no GPU path and downloads are stream copies, so neither is affected; a container usually needs the GPU handed to it explicitly (`nvidia-smi` visible inside it, or `/dev/dri/renderD128`). Detection runs when you open Settings or press Re-detect, and **one action means one detection run**:
Re-detect reads "Testing…" and cannot be pressed again until that run answers, every check the panel
makes while it waits is read-only (`?probe=0`), and watching stops by itself when the results arrive or
the page is left — so detection can no longer loop over test encodes on its own. Converting a file never
launches test encodes behind your back.

### Conversion: remux versus re-encode

Changing container and changing codec are different jobs, and only one of them is cheap:

| Target | What happens | Needs a GPU? |
|---|---|---|
| **MKV** | Remux — packets copied (`-map 0 -c copy`), video bit-identical, subtitle tracks kept | No — milliseconds |
| **MP4** | Re-encode (H.264 + AAC) on the GPU when one passed its test encode | Yes, for the video stream |
| **WebM** | Re-encode (VP9/AV1 + Opus — WebM refuses H.264/AAC) on the GPU when one passed | Yes, for the video stream |
| MP3 / WAV / FLAC / AAC | Audio encode, always CPU (there is no GPU audio encoder) | No |

Without a usable GPU the Videos menu greys out MP4 and WebM rather than handing you a
minutes-long CPU job for a format swap, and `/api/convert` refuses them the same way,
pointing at MKV — which is usually what people actually wanted. A server that has never
been probed refuses nothing: not having measured is not evidence that it cannot cope.

A container only accepts certain codecs, so the encoder is chosen **per target**: MP4 gets an H.264
encoder, WebM gets AV1 or VP9 — whichever of them this machine proved. An H.264 hardware encoder cannot
write a WebM at all, which is why an NVIDIA box reaches WebM through `av1_nvenc` (no FFmpeg build contains
an NVENC VP8/VP9 encoder) while an Intel box uses `vp9_qsv`, or `vp8_vaapi` on older parts whose driver
offers only VP8. `GET /api/hardware` reports the whole pair as `selected_for`, e.g.
`{"mp4": "h264_nvenc", "webm": "av1_nvenc"}`.

If a file genuinely cannot be copied into Matroska, that job retries as an encode and says
so in its log. A bitrate asked for alongside an MKV conversion is dropped rather than
silently ignored — you cannot change the bitrate of a stream you are not decoding.

### Stopping a conversion

A re-encode can take minutes, so a running conversion is controllable rather than something you
have to wait out. A conversion has exactly one window: a wide bar at the top of the **Videos**
page, in the same shape as the *Delete Selected* bar, which opens **as soon as a conversion starts**
and holds one row per job — what it is converting to, which encoder is running, how long it has been
going, its status, a progress bar and ffmpeg's own **4-line scrollable log**. There is no separate
popup to keep track of, and nothing disappears on a timer: a finished row keeps its result until you
close it.

The bar lives on the Videos page, where conversions are started. A job begun from the **Audio**
page's menu runs the same way and appears in this bar as soon as you open Videos.

Each row has exactly one button: it reads **Stop** while the job runs and **Close** once it does not,
so a finished encode is not offered a thing that cannot happen, and a running one cannot be closed out
of sight.

**Stop** ends that job: ffmpeg is terminated, and whatever
it had written but not finished is **deleted**, with the row naming the file it removed. The file you were converting *from* is
never touched, and a conversion that already completed keeps its output — Stop only cleans up
interrupted work. Each running conversion has its own Stop, so starting two of them leaves both
individually controllable.

### Download queue and cancelling a download

Press **Start Download** as often as you like: only one yt-dlp runs at a time and the rest wait in
the **Queue** card, between the URL card and the **Progress** card for the video that is running.
Each waiting video has **Pause** (it keeps its place but is skipped until you press **Resume**)
and **Cancel** (it is removed). The running video has a **Cancel** button; it asks first, then stops
yt-dlp and deletes whatever was fetched so far. Options (format, post-processor, subtitles) are
captured when a video is added, so changing them for the next one does not alter ones already
waiting. The queue lives in memory: restarting the server empties it. Reloading the page is fine
— it picks up whatever is running.

Re-downloading a video you already have never deletes the old copy first. It is moved into a
hidden `.redownload-<id>` folder inside the downloads folder, removed only if the new download
succeeds, and put back if it fails or is cancelled (a crash is recovered at the next start).

API: `GET /api/queue`, `POST /api/queue/<id>/pause`, `POST /api/queue/<id>/resume`,
`POST /api/cancel/<id>` (works for queued, paused and running downloads as well as conversions).

### Logging (`LOGGING_ENABLED` / `LOG_LEVEL` / `LOG_DIR`)

Everything worth knowing is written to **`logs/portal.log`** (path resolved exactly like
`DOWNLOAD_LOCATION`), which rolls over at **10 MB** keeping **five** numbered backups —
`portal.log`, `portal.log.1` … `portal.log.5`, so **60 MB maximum** no matter how long the
machine runs or how chatty the level is. Console output goes to stderr as before, and systemd
keeps capturing that too.

At `info` you get the things a remote diagnosis needs:

```text
2026-10-14 08:41:04 INFO    yt_dlp_portal: yt-dlp Portal v0.6.1 starting (python 3.12.13, Linux 6.1.0-52-amd64)
2026-10-11 08:41:04 INFO    yt_dlp_portal: project root=/srv/yt-dlp-portal settings=/srv/yt-dlp-portal/.env logging=/srv/yt-dlp-portal/logs level=info
2026-10-14 08:41:10 INFO    yt_dlp_portal: POST /api/convert -> 200 (101 ms)
2026-10-14 08:41:10 INFO    yt_dlp_portal: job 2a3d7cd5: queued conversion Log.mp4 -> Log.webm using av1_nvenc (NVIDIA NVENC)
2026-10-14 08:41:11 WARNING yt_dlp_portal: job 2a3d7cd5: av1_nvenc refused this file (exit 1); retrying with libvpx-vp9
2026-10-14 08:41:12 WARNING yt_dlp_portal: delete refused for '../../etc/passwd' (outside the downloads folder)
```

Requests are logged with method, route, status and duration; jobs with their lifecycle and
the encoder that actually ran; failures with the last lines of tool output rather than a bare
exit code; rejected path traversal at `warning`; unhandled exceptions with a traceback.

Set **`LOG_LEVEL="debug"`** when something misbehaves and you want the full picture: complete
yt-dlp/ffmpeg command lines, pasted URLs including query strings, every hardware probe with
its reason, saved setting values, and static asset requests. That is precisely what makes a
log worth attaching to a bug report — and why it is not the default: **debug keeps the URLs of
everything downloaded on that machine**, so trim it before sharing.

`GET /api/diag` and the About page both report the log directory, current size, level and
caps, so "where are the logs?" is answerable from another machine. Changing any of
these keys needs a **restart** — handlers are wired up once at startup, like
`HOST`/`PORT`.

**Reading the log in the browser.** The **Logs** page (sidebar) shows the current run's log
live - it keeps the last 2000 lines in memory even with `LOGGING_ENABLED=false` - and, when
file logging is on, can also open `portal.log` and its rotated copies. The same data is
available as JSON at `GET /api/logs` (`source`, `file`, `level`, `q`, `limit`).

### Network Access (`HOST` / `PORT`)

| Variable | Default | Description |
|----------|---------|-------------|
| `HOST` | `127.0.0.1` | Bind address - localhost only by default (editable in Settings) |
| `PORT` | `5000` | Port number (editable in Settings) |

The app binds to `127.0.0.1`, so only your own machine can reach it. Change it from
**Settings → Network** (written to `.env`) or by editing the file directly, then
**restart** — HOST and PORT are read once at startup:

```ini
HOST=0.0.0.0        # listen on every interface (recommended for LAN use)
# or pin to one adapter:
HOST=192.168.1.50
```

Prefer `0.0.0.0` over a specific IP: binding to one interface means
`http://127.0.0.1:5000` **stops answering on that machine**, which looks like the
setting "did nothing". After a restart the banner prints every URL worth trying:

```
Starting yt-dlp Portal on http://0.0.0.0:5000
Access: Network access enabled (all interfaces)
  From another device: http://192.168.1.50:5000
  On this machine:     http://127.0.0.1:5000
```

Settings → Network also shows the live bind plus those URLs.

**If another device still cannot connect**, the listener is fine and the firewall is
not. On Windows allow the port (PowerShell as Administrator):

```powershell
New-NetFirewallRule -DisplayName "yt-dlp-portal" -Direction Inbound -Protocol TCP -LocalPort 5000 -Action Allow
```

On Linux with ufw: `sudo ufw allow 5000/tcp`.

## Project Structure

```
yt-dlp-portal/
├── pyproject.toml          # Build config (setuptools) + dynamic versioning
├── LICENSE                 # MIT License
├── CHANGELOG.md            # Release history
├── README.md
├── .gitignore
├── .env.example            # Every value double-quoted; copy to .env
├── bin/                    # Place yt-dlp and ffmpeg binaries here
│   └── .gitkeep
├── src/
│   └── yt_dlp_portal/      # Python package
│       ├── __init__.py     # Package init + single-source version
│       ├── app.py          # Flask app + CLI main() + API endpoints
│       ├── templates/      # Jinja HTML templates
│       │   └── index.html
│       └── static/         # CSS / JS assets
│           ├── css/style.css
│           └── js/app.js
├── systemd/
│   └── yt-dlp-portal.service  # Fixed unit for /opt/yt-dlp-portal (copy, don't generate)
├── docs/
│   └── install-linux.md       # Install + systemd howto (account, venv, verify, uninstall)
├── tests/                  # Cross-platform checks (plain scripts, no framework)
├── logs/                   # portal.log + rotated copies (gitignored, capped at 60 MB)
└── downloads/              # Downloaded files (gitignored)
```

## Tests

```bash
python3 tests/test_crossplatform.py
python3 tests/test_windows_sim.py
```

Standalone scripts with no test framework; see [tests/README.md](tests/README.md).
`test_windows_sim.py` exercises the Windows-only branches on any OS, so run the
suite on both platforms.

## Development

Install in editable mode for development (pulls in `ruff`):

```bash
pip install -e ".[dev]"
```

Run the app:

```bash
yt-dlp-portal
# or
python -m yt_dlp_portal.app
```

Check the code style before committing:

```bash
ruff check .
ruff format --check .
```

## License

## Documentation

| Document | Covers |
|---|---|
| [docs/install-linux.md](docs/install-linux.md) | Linux install, binaries, systemd service, verification, uninstall |
| [systemd/yt-dlp-portal.service](systemd/yt-dlp-portal.service) | The unit itself — read it before copying it |
| [tests/README.md](tests/README.md) | What each suite guards and how to run them |
| [CHANGELOG.md](CHANGELOG.md) | Release history |

MIT — see [LICENSE](LICENSE) for details.

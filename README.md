<p align="center"><img src="src/yt_dlp_portal/static/img/banner.svg" alt="yt-dlp Portal" width="100%"></p>

<p align="center">
  <a href="https://github.com/madmickstar/yt-dlp-portal/actions/workflows/ci.yml"><img src="https://github.com/madmickstar/yt-dlp-portal/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
  <img src="https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue?logo=python&logoColor=white" alt="Python 3.10 to 3.13">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT license"></a>
</p>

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
- **Downloads browser** — Videos and Audio lists with type and audio bitrate, bulk select and delete
- **Conversion** — MKV is a stream-copy remux; MP4/WebM re-encode and are offered only when a hardware encoder was detected
- **GPU video encoding** *(opt-in)* — real test encodes decide which backends work, conversions fall back to the CPU automatically
- **Download queue** — downloads run one at a time, in the order added; waiting videos can be paused or cancelled, and the running one can be cancelled
- **Live progress** — real-time progress bar plus terminal-style log output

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

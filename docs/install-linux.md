# yt-dlp Portal on Linux

See the [main README](../README.md) for what this project does, the full
feature list, every `.env` key and the logging behaviour — this doc only
covers OS-specific setup: installing, placing binaries, and running the app
as a systemd service.

## Contents

- [Install](#install)
- [Binaries](#binaries)
- [Running by hand](#running-by-hand)
- [Running as a systemd service (Linux)](#running-as-a-systemd-service-linux)
- [Verifying and daily use](#verifying-and-daily-use)
- [Something not working?](#something-not-working)
- [Uninstall](#uninstall)
- [macOS and Windows](#macos-and-windows)

## Install

Always do this first — every path below (running by hand, systemd) builds
on it. `/opt/yt-dlp-portal` is the location the shipped systemd unit
assumes; using a different folder works, but you must edit the unit's paths
to match (see step 4 of the systemd section).

```bash
sudo apt install python3-venv
sudo git clone https://github.com/madmickstar/yt-dlp-portal.git /opt/yt-dlp-portal
sudo python3 -m venv /opt/yt-dlp-portal/.venv
sudo /opt/yt-dlp-portal/.venv/bin/pip install /opt/yt-dlp-portal
```

If you're working on the project itself (running the test suite, linting),
install the dev extra instead:
`sudo /opt/yt-dlp-portal/.venv/bin/pip install "/opt/yt-dlp-portal[dev]"`.

Python 3.10+ is required. The package installs its console script as
`yt-dlp-portal`, which is what everything below calls.

## Binaries

The app expects **yt-dlp**, **FFmpeg** and **Node.js 22+**. Node is not
optional for YouTube — older builds fail with `HTTP Error 403: Forbidden`.

Either put yt-dlp and FFmpeg in the project's `bin/` folder (the default
settings point there):

```bash
cd /opt/yt-dlp-portal/bin
sudo curl -L https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp -o yt-dlp
sudo chmod +x yt-dlp
sudo curl -L https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz | sudo tar -xJ --strip-components=1 ffmpeg-*-static/ffmpeg
sudo mv ffmpeg /opt/yt-dlp-portal/bin/ffmpeg
```

…or leave them on `PATH` and set `YT_DLP_PATH="ffmpeg"`-style bare command
names in `.env`. Relative paths such as `bin/yt-dlp` resolve against the
project root, not the folder you started the app from. A static FFmpeg build
ships `ffprobe` beside `ffmpeg`; that is what the Videos/Audio bitrate
reporting uses; there is no in-app updater, so place both files yourself.

Node.js: leave `NODE_PATH="node"` to use whatever `PATH` finds, or set an
absolute path. The **About** page's Binaries rows show `setting → resolved path` and a
green/red *detected* status for all three tools.

## Running by hand

Activate the venv (`source /opt/yt-dlp-portal/.venv/bin/activate`) or call
the binary directly — both work identically:

```bash
/opt/yt-dlp-portal/.venv/bin/yt-dlp-portal        # start the web app
/opt/yt-dlp-portal/.venv/bin/yt-dlp-portal --version
python -m yt_dlp_portal.app                        # equivalent, no venv script needed
```

Then open **http://localhost:5000**. Ctrl+C stops it.

Configuration lives in `/opt/yt-dlp-portal/.env` (copy `.env.example` to
`.env`) or on the **Settings** page in the browser:

```bash
sudo cp /opt/yt-dlp-portal/.env.example /opt/yt-dlp-portal/.env
sudo vi /opt/yt-dlp-portal/.env
```

The key table is in the [README's Configuration section](../README.md#configuration).
Two things that trip people up: `HOST`/`PORT` are read **once at startup**, so
edit `.env` then restart; and binding to a single interface (e.g.
`HOST=192.168.1.50`) makes `http://127.0.0.1:5000` stop answering on that very
machine, which looks like the setting did nothing — prefer `HOST=0.0.0.0`.

## Running as a systemd service (Linux)

Builds on [Install](#install) and [Binaries](#binaries) above — those have
already cloned, created the venv and installed the package at
`/opt/yt-dlp-portal`. The steps below are what's needed on top of that.

1. Configure `.env` as in [Running by hand](#running-by-hand). To reach the
   portal from other machines set `HOST="0.0.0.0"` here, before starting the
   service.

2. Create the service account and give it the project:

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin yt-dlp-portal
sudo chown yt-dlp-portal:yt-dlp-portal -R /opt/yt-dlp-portal
```

   The `chown` matters: the app writes `downloads/`, `logs/`, `.env` (when you
   save Settings) and unpacks FFmpeg into `bin/`. If root still owns the tree,
   those writes fail as this user.

   **Does the account need a home directory for the cache? No.** Five things have to
   be writable: `downloads/`, `logs/`, `.env`, `bin/`, and a cache directory — yt-dlp's
   extractors and Node.js both want one, and by default that is `~/.cache`. An account
   made with `--no-create-home` has no writable home, and the unit's
   `ProtectHome=read-only` would keep it read-only even if you did create one. The
   shipped unit answers this by pointing the cache at the project instead:

   ```
   Environment=XDG_CACHE_HOME=/opt/yt-dlp-portal/.cache
   ```

   `/opt/yt-dlp-portal` is already writable through `ReadWritePaths=`, so a
   home-less, shell-less system account is enough. Give it a home only if you want
   yt-dlp's caches somewhere else — and then that path has to be added to
   `ReadWritePaths=` as well, or the writes are refused anyway.

   The first run creates `.cache/`; it is gitignored and safe to delete.

3. Optional — hardware encoding. Nothing to configure in the unit; just make
   sure the GPU is reachable by the service account:

```bash
sudo ls -l /dev/dri/renderD128          # Intel/AMD VAAPI + Quick Sync
# NVIDIA needs its driver libraries visible; there is no device node to chown.
```

   Add `yt-dlp-portal` to the group that owns `/dev/dri/renderD128` (usually
   `render`) if VAAPI reports *no device*: `sudo usermod -aG render yt-dlp-portal`.
   Do **not** add `PrivateDevices=true` to the unit — it hides those nodes.

4. Install the unit — a ready-to-use copy ships in the repo itself, already
   cloned to `/opt/yt-dlp-portal`:

```bash
sudo cp /opt/yt-dlp-portal/systemd/yt-dlp-portal.service /etc/systemd/system/yt-dlp-portal.service
```

   Review it first if your paths or account differ from this guide's
   (`/opt/yt-dlp-portal`, the `yt-dlp-portal` account) — four lines carry the
   path: `WorkingDirectory=`, both `Environment=` lines, `ExecStart=` and
   `ReadWritePaths=`. It is a plain text file: `systemd/yt-dlp-portal.service`.

5. Start, verify, and enable at boot:

```bash
sudo systemctl daemon-reload
sudo systemctl start yt-dlp-portal.service
sudo systemctl status yt-dlp-portal.service
sudo systemctl stop yt-dlp-portal.service      # if you need to stop it again

sudo systemctl enable yt-dlp-portal.service    # start automatically on boot

sudo ss -tulnp                                 # confirm it's listening where expected
```

   `ss` should show `127.0.0.1:5000`, or `0.0.0.0:5000` if you set `HOST`. If a
   peer still cannot connect, the listener is fine and the firewall is not:
   `sudo ufw allow 5000/tcp`.

6. Restart after editing `.env`:

```bash
sudo systemctl restart yt-dlp-portal.service
```

   Only `HOST`/`PORT` and the logging keys need a restart; binary paths, formats
   and hardware settings are re-read per request.

## Verifying and daily use

```bash
systemd-analyze verify /etc/systemd/system/yt-dlp-portal.service   # no output = valid unit
sudo systemctl status  yt-dlp-portal.service
sudo journalctl -u yt-dlp-portal.service -f                        # live console output
sudo journalctl -u yt-dlp-portal.service --since "10 min ago"
```

The app also writes its own rotating log at `/opt/yt-dlp-portal/logs/portal.log`
when `LOGGING_ENABLED="true"` — see the README's Logging section. The startup
line in the journal prints the project root, which `.env` it read and where the
log file is, so a wrong root or a missing `.env` is visible immediately.

## Something not working?

Ask the running service what it sees, and paste the answer:

```bash
curl -s http://127.0.0.1:5000/api/diag          # on the server itself
curl -s http://192.168.1.50:5000/api/diag       # from another machine
```

It reports the build that is actually running, the project root it resolved, which
`.env` it found (or that it found none, or that a stray `.env.txt` exists), the
host/port really bound, drive space, asset timestamps and where the log file is.
The journal's startup line prints the same root/settings/log triple, so a wrong
root or a missing `.env` is visible without the API too.

Common systemd failures:

| Symptom | Cause |
|---|---|
| `status=203/EXEC` | venv path wrong — re-run the Install step, or fix `ExecStart=` |
| Port not listening, service "active" | `HOST`/`PORT` changed in `.env` without a restart |
| Downloads fail with permission errors | step 2's `chown` skipped |
| Every encoder reports *no device* | `PrivateDevices=true`, or `/dev/dri` not readable by the account |
| MP4/WebM conversions greyed out although a GPU is present | Detection has not run yet on that server — open Settings → Hardware Acceleration, press **Re-detect** and wait for the rows; About only reports what that run found |
| WebM conversion runs on the CPU despite green rows | No green encoder's codec fits WebM (needs AV1/VP9/VP8; H.264 cannot be put in a WebM). Re-detect and read which encoders passed |
| `.env` ignored, settings look default | wrong root: check `Environment=YT_DLP_PORTAL_ROOT=` matches the clone path, then confirm with `curl -s localhost:5000/api/diag` — it prints the root and `env_found` |

## Uninstall

```bash
sudo systemctl disable --now yt-dlp-portal.service
sudo rm /etc/systemd/system/yt-dlp-portal.service
sudo systemctl daemon-reload

# Optional, and only if nothing else uses it:
sudo rm -rf /opt/yt-dlp-portal/.venv
sudo userdel yt-dlp-portal
```

`downloads/`, `logs/` and `.env` are left alone — delete them yourself if you
want the media gone too.

## macOS and Windows (no systemd)

There is no systemd on macOS or Windows; run the venv directly:

```bat
py -m venv .venv
.venv\Scripts\activate
pip install .
yt-dlp-portal
```

To start it on a Windows login, create a Scheduled Task running
`C:\path\to\yt-dlp-portal\.venv\Scripts\yt-dlp-portal.exe` with
`C:\path\to\yt-dlp-portal` as the "Start in" folder — the working directory is
what makes relative settings like `bin\ffmpeg` resolve. On macOS, a LaunchAgent
running the same venv command does the job.

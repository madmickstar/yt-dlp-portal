"""yt-dlp Portal — Flask application."""

import collections
import json
import logging
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from datetime import datetime
from importlib import resources as pkg_resources
from logging.handlers import RotatingFileHandler
from pathlib import Path

from dotenv import dotenv_values
from flask import Flask, jsonify, render_template, request, send_from_directory
from werkzeug.exceptions import HTTPException

import yt_dlp_portal

# ---------------------------------------------------------------------------
# Paths — locate the package directory at runtime
# ---------------------------------------------------------------------------
PACKAGE_DIR = pkg_resources.files("yt_dlp_portal")


def _looks_like_project(directory: Path) -> bool:
    """Does this directory hold the app's own data (settings/binaries)?"""
    try:
        return (directory / ".env").is_file() or (directory / "pyproject.toml").is_file()
    except OSError:
        return False


def _find_project_root() -> Path:
    """Locate the directory that holds .env, bin/ and downloads/.

    The layout depends on how the app was installed, and assuming one of them is
    what breaks when the app moves machines:

      * editable (`pip install -e .`)  -> <root>/src/yt_dlp_portal/app.py
      * regular install                -> <venv>/lib/python3.x/site-packages/yt_dlp_portal/app.py,
        where walking up lands inside the venv rather than the project
      * running from source            -> the current directory

    Order matters: YT_DLP_PORTAL_ROOT wins (set it in the environment or systemd
    unit), then package-derived candidates that actually look like the project,
    then the current directory. Package paths are checked first so an unrelated
    working directory containing its own pyproject.toml cannot hijack the root.

    YT_DLP_GUI_ROOT is still accepted for installs created before the rename.
    """
    override = (os.getenv("YT_DLP_PORTAL_ROOT", "") or os.getenv("YT_DLP_GUI_ROOT", "")).strip()
    if override:
        root = Path(override).expanduser()
        try:
            return root.resolve()
        except OSError:
            return root

    pkg_dir = Path(__file__).resolve().parent
    for candidate in (pkg_dir.parent.parent, pkg_dir.parent, Path.cwd()):
        if _looks_like_project(candidate):
            return candidate
    return Path.cwd()


_project_root = _find_project_root()

# Default location; the live one comes from get_downloads_dir() because
# DOWNLOAD_LOCATION can change without restarting the app.
DOWNLOADS_DIR = _project_root / "downloads"
try:
    DOWNLOADS_DIR.mkdir(exist_ok=True)
except OSError:
    # A read-only install location must not crash the app at import time; fall back
    # to a downloads folder in the current directory.
    DOWNLOADS_DIR = Path.cwd() / "downloads"
    try:
        DOWNLOADS_DIR.mkdir(exist_ok=True)
    except OSError:
        pass

ENV_PATH = _project_root / ".env"


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------
def create_app() -> Flask:
    """Create and configure the Flask application."""
    app = Flask(
        __name__,
        template_folder=str(PACKAGE_DIR / "templates"),
        static_folder=str(PACKAGE_DIR / "static"),
    )

    # In-memory job tracker
    app.job_tracker: dict = {}
    # Live child processes per job: {job_id: {"primary": Popen, "fallback": Popen}}.
    # Kept *out* of job_tracker on purpose - /api/job/<id> jsonifies that dict for the
    # poller, and a subprocess handle is not serialisable.
    app.job_processes: dict = {}

    # Download queue: downloads run strictly one at a time, in the order they were added.
    # download_queue holds the ids of jobs still *waiting* (queued or paused); the job that
    # is running is app.active_download and is no longer in the list. download_specs keeps
    # each waiting job's URL + the settings captured when it was added (so changing the
    # options for the next video does not alter ones already queued). All of it is guarded
    # by queue_lock; the queue lives in memory, so a server restart empties it.
    app.download_queue: list = []
    app.download_specs: dict = {}
    app.active_download = None
    app.queue_worker = None
    app.queue_lock = threading.RLock()

    return app


app = create_app()


# ---------------------------------------------------------------------------
# Project identity
# ---------------------------------------------------------------------------
PROJECT_NAME = "yt-dlp-portal"
PROJECT_TITLE = "yt-dlp Portal"
# Placeholder until the repository is published; shown on the About page and used
# by the release check.
REPO_URL = "https://github.com/madmickstar/yt-dlp-portal"
LICENSE = "MIT"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
# Minimum Node.js required by yt-dlp for YouTube extraction.
MIN_NODE_VERSION = (22, 0, 0)


def _read_env() -> dict:
    """Read the .env file fresh every time.

    ``load_dotenv`` only populates ``os.environ`` once at import, so relying on
    ``os.getenv`` would keep serving stale values after the Settings page writes
    new ones. Reading the file directly makes saves take effect immediately.
    """
    try:
        values = dict(dotenv_values(ENV_PATH)) if ENV_PATH.exists() else {}
    except OSError:
        values = {}
    # Fall back to the process environment for anything not in the file.
    for key in (
        "HOST",
        "PORT",
        "YT_DLP_PATH",
        "FFMPEG_PATH",
        "NODE_PATH",
        "DEFAULT_FORMAT",
        "OUTPUT_TEMPLATE",
        "SUBTITLES",
        "MERGE_OUTPUT",
        "POSTPROCESSOR",
        "DOWNLOAD_LOCATION",
        "IGNORE_URL_PARAMETERS",
        "HW_ACCEL_ENABLED",
        "HW_ENCODER",
        "LOGGING_ENABLED",
        "LOG_LEVEL",
        "LOG_DIR",
        "LOG_MAX_MB",
        "LOG_BACKUP_COUNT",
    ):
        if not values.get(key):
            env_val = os.getenv(key)
            if env_val:
                values[key] = env_val
    return values


# ---------------------------------------------------------------------------
# Writing .env — always double-quoted
# ---------------------------------------------------------------------------
_ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def _quote_env_value(value) -> str:
    r"""Render one .env value the way we want it stored: in double quotes.

    python-dotenv's own ``set_key`` writes single quotes ("always") or leaves
    simple values bare ("auto"); neither gives a file where every value reads
    ``KEY="value"``. The rules below were verified against the installed parser
    rather than assumed:

      * A backslash inside double quotes starts an escape sequence, so writing
        "C:\bin\ffmpeg" reads back as C:<backspace>in<formfeed>ffmpeg. Backslashes
        are therefore doubled on write: a stored Windows path appears as
        "C:\\bin\\ffmpeg.exe" in the file and comes back intact.
      * An escaped double quote parses correctly, so embedded quotes are escaped
        rather than forcing another style.
      * Booleans become true/false so readers never see Python's False.
      * Known limitation: ${NAME} is expanded when the file is read, in *both*
        quote styles, so a value genuinely containing "${" cannot be stored
        literally. No setting here needs one; avoid it in custom paths.
    """
    backslash = "\\"
    double_quote = '"'

    if isinstance(value, bool):
        text = "true" if value else "false"
    else:
        text = "" if value is None else str(value)

    escaped = text.replace(backslash, backslash * 2).replace(double_quote, backslash + double_quote)
    return double_quote + escaped + double_quote


def set_env_value(dotenv_path, key: str, value) -> None:
    """Set ``KEY="value"`` in *dotenv_path*, keeping comments and key order.

    Rewrites the file through a temporary file and ``os.replace`` so a crash
    mid-save cannot leave a half-written .env behind.
    """
    path = Path(dotenv_path)
    try:
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    except OSError:
        lines = []

    new_line = f"{key}={_quote_env_value(value)}"
    out, found = [], False
    for raw in lines:
        match = _ENV_LINE_RE.match(raw)
        if match and match.group(1) == key:
            out.append(new_line)
            found = True
        else:
            out.append(raw)
    if not found:
        out.append(new_line)

    text = "\n".join(out).rstrip("\n") + "\n"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(str(tmp), str(path))


def _json_body() -> dict:
    """Request body as a dict; a missing/invalid/non-object body becomes {} (-> a 400, not a 500)."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


_PERCENT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")


def _parse_percent(line: str) -> int | None:
    """'[download]  45.3% of ...' -> 45. (The old split('.')[-1] returned the tenths digit: 3.)"""
    match = _PERCENT_RE.search(line or "")
    if not match:
        return None
    return max(0, min(100, int(float(match.group(1)))))


def _bad_url(url: str) -> bool:
    """A value starting with '-' would be parsed by yt-dlp as an option (e.g. --exec=...)."""
    return url.lstrip().startswith("-")


MAX_TRACKED_JOBS = 200
_TERMINAL_STATES = ("completed", "failed", "cancelled")


def _prune_jobs() -> None:
    """Keep the in-memory job list bounded: drop the oldest *finished* jobs past the cap."""
    tracker = app.job_tracker
    excess = len(tracker) - MAX_TRACKED_JOBS
    if excess <= 0:
        return
    for job_id in list(tracker):  # dicts keep insertion order: oldest first
        if excess <= 0:
            break
        if tracker[job_id].get("status") in _TERMINAL_STATES and job_id not in app.job_processes:
            tracker.pop(job_id, None)
            excess -= 1


def _download_file(url: str, dest, timeout: int = 60) -> None:
    """Fetch *url* into *dest*. Unlike urlretrieve, a stalled server cannot hang forever:
    *timeout* applies to the connect and to every read."""
    with urllib.request.urlopen(url, timeout=timeout) as resp, open(dest, "wb") as out:
        shutil.copyfileobj(resp, out)


def _as_bool(value, default=False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _binary_path(value: str) -> str:
    """Turn a configured binary setting into something the OS can actually run.

    ``bin/yt-dlp`` and ``bin/ffmpeg`` are relative, and every OS resolves a
    relative executable against the *current working directory* - which is the
    project root only when the app happens to be started from there. Started from
    a systemd unit, a Windows shortcut, or `python -m` elsewhere, the same setting
    produced FileNotFoundError. Bare names (``node``, ``ffmpeg``) are PATH commands
    instead. Resolution order:

      value containing a separator -> as given (CWD), then relative to the project
      root; bare name -> PATH, then the project root.
      On Windows a missing ``.exe`` suffix is also tried, since Settings defaults
      and hand-typed paths often omit it.

    Falls back to the project-root-joined path so failures name a real location.
    """
    raw = (value or "").strip()
    if not raw:
        return raw

    expanded = Path(raw).expanduser()
    if expanded.is_absolute():
        return str(expanded)

    has_separator = "/" in raw or "\\" in raw
    # The project-root candidate goes first: that is the documented behaviour, and
    # it keeps the answer absolute even when the working directory happens to be
    # the project root (a CWD-first order used to hand back "bin/yt-dlp", which the
    # About's Binaries row then displayed as an unresolved-looking path).
    root_candidate = _project_root / raw
    candidates = [root_candidate, expanded]

    if not has_separator:
        found = shutil.which(raw)
        if found:
            return found

    for candidate in candidates:
        if candidate.is_file():
            if candidate.is_absolute():
                return str(candidate)
            # A CWD-relative hit is still valid; report it fully qualified.
            return str(Path(os.path.abspath(str(candidate))))

    if os.name == "nt":
        for candidate in candidates:
            if candidate.suffix:
                continue
            with_ext = candidate.with_suffix(".exe")
            if with_ext.is_file():
                return (
                    str(with_ext)
                    if with_ext.is_absolute()
                    else str(Path(os.path.abspath(str(with_ext))))
                )
        found = shutil.which(raw + ".exe") or shutil.which(raw)
        if found:
            return found

    return str(_project_root / raw)


def _default_node_command() -> str:
    """Node command name that exists on this host (POSIX: node/nodejs, Windows: node)."""
    candidates = ["node", "nodejs"] if os.name == "posix" else ["node"]
    for name in candidates:
        if shutil.which(name):
            return name
    return candidates[0]


def get_settings() -> dict:
    """Read current settings from .env."""
    env = _read_env()
    return {
        "yt_dlp_path": env.get("YT_DLP_PATH") or "yt-dlp",
        "ffmpeg_path": env.get("FFMPEG_PATH") or "ffmpeg",
        # POSIX distros differ: Debian/Ubuntu ship both "node" and "nodejs",
        # RHEL/Alpine/macOS/Homebrew only ship "node". Prefer whichever actually
        # resolves on this host.
        # Resolved later by _binary_path(); kept as written so the Settings
        # page shows exactly what the user configured.
        "node_path": env.get("NODE_PATH") or _default_node_command(),
        "default_format": env.get("DEFAULT_FORMAT") or "bestvideo+bestaudio/best",
        "output_template": env.get("OUTPUT_TEMPLATE") or "%(title)s.%(ext)s",
        "subtitles": _as_bool(env.get("SUBTITLES")),
        "merge_output": _as_bool(env.get("MERGE_OUTPUT"), True),
        "postprocessor": env.get("POSTPROCESSOR") or "mkv",
        # Network binding. Read live for display, but applied only at startup -
        # changing these needs a restart, which the Settings page says so.
        "host": env.get("HOST") or DEFAULT_HOST,
        "port": _host_port(env)[1],
        # Where downloaded files live. Empty means <project root>/downloads.
        "download_location": (env.get("DOWNLOAD_LOCATION") or "").strip(),
        # Logging. Read at startup only, like HOST/PORT - changing these needs a
        # restart, because the handlers and their level are wired up once.
        "logging_enabled": _as_bool(env.get("LOGGING_ENABLED"), LOG_ENABLED_DEFAULT),
        "log_level": str(env.get("LOG_LEVEL") or DEFAULT_LOG_LEVEL).strip().lower(),
        "log_dir": (env.get("LOG_DIR") or "").strip(),
        # Drop tracking junk from pasted URLs (&t=30s, &si=..., ...) before handing
        # them to yt-dlp. On by default; switch off if a site needs a query string.
        "ignore_url_parameters": _as_bool(env.get("IGNORE_URL_PARAMETERS"), True),
        # GPU video encoding. Off by default: it changes which encoder runs, so it
        # has to be a deliberate choice, and it does nothing at all for audio.
        "hw_accel_enabled": _as_bool(env.get("HW_ACCEL_ENABLED")),
        # "" means auto-select the best encoder that actually works here.
        "hw_encoder": env.get("HW_ENCODER") or "",
    }


def parse_version(text: str) -> tuple:
    """Parse 'v22.3.1' / '22.3.1' into a comparable (22, 3, 1) tuple."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    if not match:
        match = re.search(r"(\d+)\.(\d+)", text or "")
        if match:
            return (int(match.group(1)), int(match.group(2)), 0)
        return ()
    return tuple(int(part) for part in match.groups())


def detect_node(node_path: str) -> dict:
    """Check whether Node.js runs and meets the minimum version yt-dlp needs."""
    resolved = _binary_path(node_path)
    info = {
        "found": False,
        "version": None,
        "meets_minimum": False,
        "path": node_path,
        "resolved": resolved,
    }
    try:
        proc = subprocess.run([resolved, "--version"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return info

    if proc.returncode != 0:
        return info

    raw = (proc.stdout or proc.stderr).strip()
    version = parse_version(raw)
    if not version:
        return info

    info["found"] = True
    info["version"] = ".".join(str(part) for part in version)
    info["meets_minimum"] = version >= MIN_NODE_VERSION
    return info


def _node_candidates(configured: str) -> list[str]:
    """Node paths to try, best first: the configured one, then standard names."""
    candidates: list[str] = []
    configured = (configured or "").strip()
    for name in (configured, "node", "nodejs"):
        if name and name not in candidates:
            candidates.append(name)
    return candidates


def detect_node_runtime(settings: dict) -> dict:
    """Find a Node.js runtime yt-dlp can use, tolerating a wrong NODE_PATH.

    NODE_PATH is often carried over between machines - "nodejs" exists on
    Debian/Ubuntu but nowhere on Windows, where the binary is node.exe. Passing a
    path that does not resolve made js_runtime_args() drop --js-runtimes entirely,
    so YouTube extraction failed with no clue why. Candidates are tried in order and
    the first one meeting MIN_NODE_VERSION wins; if none is new enough the first
    runnable one is returned so About can warn instead of guessing.

    Adds "configured" (what the settings say) and "fallback_used" (whether we had
    to look past it) to detect_node()'s result.
    """
    configured = (settings.get("node_path") or "").strip()
    runnable: dict | None = None

    for candidate in _node_candidates(configured):
        info = detect_node(candidate)
        if not info["found"]:
            continue
        if runnable is None:
            runnable = info
        if info["meets_minimum"]:
            runnable = info
            break

    result = runnable or {
        "found": False,
        "version": None,
        "meets_minimum": False,
        "path": configured,
        "resolved": "",
    }
    result["configured"] = configured
    result["fallback_used"] = bool(configured) and result.get("path", "") != configured
    return result


def js_runtime_args(settings: dict) -> list[str]:
    """Return yt-dlp flags that point at a usable Node.js runtime.

    YouTube now requires a JS runtime; without it extraction fails or drops
    formats. The flag is only passed when Node is actually runnable, otherwise
    yt-dlp would error out on a bad path.
    """
    info = detect_node_runtime(settings)
    if not info["found"]:
        return []
    return ["--js-runtimes", f"node:{info['resolved']}"]


# ---------------------------------------------------------------------------
# Hardware-accelerated video encoding (GPU offload)
# ---------------------------------------------------------------------------
# "Does this server support GPU encoding?" is not answerable from
# `ffmpeg -encoders`: that lists what was *compiled into* the build, and a
# container with no GPU at all still cheerfully lists h264_nvenc. Opening such an
# encoder then fails on libcuda.so.1 / no /dev/dri node / no MFX session.
#
# So availability is decided by running a real encode of half a second of a
# synthetic frame and looking at the exit code — with exactly the same arguments
# Convert uses later. An encoder that passes its test encode is an encoder whose
# flags work on this ffmpeg build; one that fails reports ffmpeg's own words as
# the reason, which is far more useful than guessing from a feature list.
HW_ENCODER_FAMILIES = {
    "nvenc": "NVIDIA NVENC",
    "vaapi": "VAAPI (Intel/AMD on Linux)",
    "qsv": "Intel Quick Sync",
    "amf": "AMD AMF",
    "videotoolbox": "Apple VideoToolbox",
}

# Encoder name -> family. Only encoders we know how to drive are listed; anything
# else this build offers (mpeg2, mjpeg, v4l2m2m wrappers) stays out of the UI.
HW_VIDEO_ENCODERS = {
    "h264_nvenc": "nvenc",
    "hevc_nvenc": "nvenc",
    "av1_nvenc": "nvenc",
    "h264_vaapi": "vaapi",
    "hevc_vaapi": "vaapi",
    "vp9_vaapi": "vaapi",
    # VP8 too: WebM accepts it, and older Intel/AMD parts - or a driver whose VAAPI encoder
    # set predates VP9 - offer only vp8_vaapi. Leaving it out made a WebM conversion CPU-only
    # on hardware that could encode VP8 on the GPU.
    "vp8_vaapi": "vaapi",
    "av1_vaapi": "vaapi",
    "h264_qsv": "qsv",
    "hevc_qsv": "qsv",
    "av1_qsv": "qsv",
    # VP9 over Quick Sync is the only GPU path to WebM on an Intel machine whose driver has
    # no AV1 encoder (the Ice Lake / Tiger Lake-era iGPUs encode H.264 and HEVC but not AV1).
    # FFmpeg ships vp9_qsv; it was simply absent from this table, and anything absent here is
    # never probed - so mp4 -> WebM ran a CPU libvpx-vp9 encode on exactly the boxes that had
    # a GPU encoder for the job. NVENC has no VP8/VP9 encoder in any FFmpeg build, which is
    # why an NVIDIA box reaches WebM through av1_nvenc instead.
    "vp9_qsv": "qsv",
    "h264_amf": "amf",
    "hevc_amf": "amf",
    "av1_amf": "amf",
    "h264_videotoolbox": "videotoolbox",
    "hevc_videotoolbox": "videotoolbox",
}

# Order used both for probing and for "Auto (best available)": H.264 first,
# because every container this app can write accepts it, then newer codecs, then the
# WebM-native ones (VP9 before VP8 - VP8 is the oldest of them and only exists here as a
# VAAPI encoder). Being later in this tuple does not make an encoder worse for the job it
# fits: pick_hw_encoder() filters by target container first, so vp9_vaapi is what a WebM
# conversion gets on an Intel box even though h264_vaapi was probed earlier.
HW_AUTO_ORDER = (
    "h264_nvenc",
    "h264_vaapi",
    "h264_qsv",
    "h264_amf",
    "h264_videotoolbox",
    "hevc_nvenc",
    "hevc_vaapi",
    "hevc_qsv",
    "hevc_amf",
    "hevc_videotoolbox",
    "av1_nvenc",
    "av1_vaapi",
    "av1_qsv",
    "av1_amf",
    "vp9_vaapi",
    "vp9_qsv",
    "vp8_vaapi",
)

# Quality knob for hardware encodes, mirroring the CPU path's `-crf 23` so a file
# encoded on the GPU looks about like one encoded on the CPU.
HW_QUALITY = "23"
# One knob for every family, deliberately: `global_quality`/`-cq` are all reported by FFmpeg
# as "encoder-specific quantiser", and no scale here is comparable across codecs. Nothing has
# been measured that justifies a different number per codec, so the probe - not a table -
# stays the thing deciding whether an encoder is usable.
HW_PROBE_TIMEOUT = 20
# Cap on encoders probed per detection run, so a build listing many hardware
# encoders cannot make detection take minutes. It has to stay above the number of
# candidates this table can offer at once (17): a static Linux FFmpeg that was compiled
# with NVENC + Quick Sync + VAAPI lists every one of them even though only one family has
# a device behind it, and a cap below 17 truncated the run before the WebM codecs were
# reached - which read as "the app does not look for VP9". A family whose device is absent
# costs three encodes, not seventeen (see the family verdicts in detect_hardware_encoders),
# so the worst case is a slow first probe run, not a stalled one.
HW_MAX_PROBES = 18
# Cap on attempts per encoder across *chains x arguments*. A QSV device chain that
# needs three tries to find the working one is fine; twenty is not.
HW_MAX_ATTEMPTS = 12
# How many argument sets one encoder may try before it counts as unusable. The
# plain-defaults fallback is always kept, so a long preference list cannot push it
# out of the budget. Six sounds generous; in practice each rejected set costs a
# fraction of a second, and a wrong guess here is the difference between a working
# GPU encode and "not available".
HW_MAX_VARIANTS = 6
# Overall wall-clock budget for one detection run. Repeatedly failing to open a
# device is slow on some drivers, and a panel that fills in over minutes is worse
# than one that says what it stopped testing and why.
HW_DETECT_DEADLINE = 90

# Preferred spelling of each family's speed/quality knobs, best first. Older NVENC
# builds know only the legacy preset names (default/slow/medium/fast/hp/hq/bd/ll)
# while newer ones added p1..p7, so which entry is valid depends on the install.
# Nothing here is assumed: values a build does not declare are dropped, and an
# encoder that accepts none of them is still tried with plain defaults.
HW_PRESET_PREFERENCES = {
    "nvenc": ("p5", "hq", "slow", "medium"),
    "qsv": ("medium", "balanced", "slow"),
}

# Options FFmpeg takes for any codec. The per-encoder help lists private options
# only, so these must never be filtered away by it.
HW_GENERIC_OPTIONS = {"b:v", "b", "global_quality", "q", "crf", "vf", "frames:v", "an", "y"}

CPU_VIDEO_CODEC_ARGS = ["-c:v", "libx264", "-preset", "medium", "-crf", "23"]


def _hw_family(encoder: str) -> str:
    return HW_VIDEO_ENCODERS.get(encoder, "")


def _hw_codec_of(encoder: str) -> str:
    """'h264_nvenc' -> 'h264' (the codec the container will carry)."""
    family = _hw_family(encoder)
    if not family:
        return ""
    return encoder[: -len("_" + family)]


def _vaapi_render_nodes() -> list[str]:
    """Linux DRM render nodes VAAPI can use (empty elsewhere)."""
    if os.name != "posix":
        return []
    nodes: list[str] = []
    for index in range(16):
        node = Path(f"/dev/dri/renderD{128 + index}")
        if node.is_char_device() or node.is_file():
            nodes.append(str(node))
    return nodes


# Parsed `ffmpeg -h encoder=X` output, keyed by (binary, encoder). Help text only
# changes when the binary does, which the detection cache key already covers.
_HW_OPTIONS_CACHE: dict[tuple[str, str], dict[str, set[str]]] = {}


def _ffmpeg_encoder_options(
    ffmpeg_resolved: str, encoder: str, cache: dict | None = None
) -> dict[str, set[str]]:
    """Options one encoder declares, with the symbolic values it accepts.

    Read from ``ffmpeg -h encoder=<name>``, whose allowed-value rows sit deeper
    than the option they belong to and carry their numeric form:

        -preset      <int>  E..V....... Set the encoding preset (default p4)
           hq        5      E..V.......
           p5        16     E..V.......

    An empty result means the help could not be read. Callers treat that as
    "assume the recipe is fine", never as "this encoder accepts nothing".
    """
    store = _HW_OPTIONS_CACHE if cache is None else cache
    key = (ffmpeg_resolved, encoder)
    if key in store:
        return store[key]
    try:
        proc = subprocess.run(
            [ffmpeg_resolved, "-hide_banner", "-h", f"encoder={encoder}"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        output = proc.stdout or ""
    except (OSError, subprocess.SubprocessError):
        output = ""

    options: dict[str, set[str]] = {}
    current: str | None = None
    for line in output.splitlines():
        declared = re.match(r"^ +-([\w-]+) +<", line)
        if declared:
            current = declared.group(1)
            options.setdefault(current, set())
            continue
        value = re.match(r"^\s{5,}(\S+)\s+-?\d+\s+[E.]", line)
        if value and current:
            options[current].add(value.group(1))
    store[key] = options
    return options


def _hw_accepts(options: dict[str, set[str]], name: str, value: str | None = None) -> bool:
    """Does this build accept <name>, optionally with <value>?"""
    bare = name.lstrip("-")
    if not options:  # help unreadable: assume the recipe works
        return True
    if bare not in options:
        return bare in HW_GENERIC_OPTIONS
    if value is None:
        return True
    allowed = options[bare]
    return not allowed or value in allowed  # non-enumerated types take anything


# Families that cannot exist on this OS however hard FFmpeg tries. gyan.dev builds
# carry the VAAPI encoders on Windows, where libva does not exist at all, so every
# row failed with "Failed to initialise VAAPI connection" - noise that looked like a
# broken GPU rather than an irrelevant backend.
HW_FAMILY_PLATFORMS = {
    "vaapi": ("linux",),  # needs libva + /dev/dri
    "videotoolbox": ("darwin",),  # macOS only
}


def _hw_family_applies(family: str) -> bool:
    allowed = HW_FAMILY_PLATFORMS.get(family)
    if not allowed:
        return True
    return platform.system().lower() in allowed


def _hw_chains(encoder: str, settings: dict | None = None) -> list[tuple[list[str], list[str]]]:
    """Device argument sets (before ``-i``) with their upload filters, best first.

    NVENC pulls system-memory frames up by itself, so no chain is needed. VAAPI and
    QSV do require a device, but *which* device chain works depends on the OS, the
    driver and the FFmpeg build - and guessing one wrong looks exactly like having no
    GPU. So the chain is part of what gets probed instead of being hardcoded once.
    """
    settings = settings or {}
    family = _hw_family(encoder)

    if family == "vaapi":
        nodes = _vaapi_render_nodes()
        device = nodes[0] if nodes else "/dev/dri/renderD128"
        return [
            (["-vaapi_device", device], ["-vf", "format=nv12,hwupload"]),
            (["-vaapi_device", device], []),
        ]

    if family == "qsv":
        return [
            (
                ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"],
                ["-vf", "format=nv12,hwupload=extra_hw_frames=64"],
            ),
            (
                ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"],
                ["-vf", "format=nv12,hwupload"],
            ),
            # On Windows, Quick Sync runs over D3D11VA; asking for qsv directly can
            # fail on the child frames context while this path opens fine.
            (
                [
                    "-init_hw_device",
                    "d3d11va=hw",
                    "-init_hw_device",
                    "qsv=qsv@hw",
                    "-filter_hw_device",
                    "qsv",
                ],
                ["-vf", "format=nv12,hwupload=extra_hw_frames=64"],
            ),
            ([], []),
        ]

    # NVENC, AMF and VideoToolbox all take system-memory frames and upload them
    # themselves, so there is no chain to get wrong.
    return [([], [])]


def _hw_codec_variants(encoder: str, options: dict[str, set[str]]) -> list[list[str]]:
    """Rate-control argument sets to try for one encoder, best first.

    Builds genuinely differ: an older NVENC rejects ``-preset p5`` outright, and a
    rejected option aborts the whole encode rather than being ignored. So every
    candidate set is filtered against what this encoder declares, and the probe
    confirms whichever survives. The final entry is always empty - encoder
    defaults still put the work on the GPU, just without finer quality control.
    """
    family = _hw_family(encoder)
    q = HW_QUALITY

    def flag(name: str, value: str | None = None) -> list[str]:
        if not _hw_accepts(options, name, value):
            return []
        return [name] if value is None else [name, value]

    preset_name = next(
        (
            name
            for name in HW_PRESET_PREFERENCES.get(family, ())
            if _hw_accepts(options, "-preset", name)
        ),
        None,
    )
    preset = ["-preset", preset_name] if preset_name else []
    # A build that declares no preset values at all is not saying "none of these
    # work" - it is saying nothing - so the first preference stands in for all of
    # them until the probe sorts it out.
    if preset_name is None and not options.get("preset"):
        fallback_preset = HW_PRESET_PREFERENCES.get(family, ())
        preset = ["-preset", fallback_preset[0]] if fallback_preset else []

    if family == "nvenc":
        # -cq under -rc vbr is constant quality; -b:v 0 stops a bitrate clamp
        # overriding it. Without -cq there is nothing for -b:v 0 to unclamp.
        quality = flag("-rc", "vbr") + flag("-cq", q)
        unclamp = ["-b:v", "0"] if quality else []
        declared = bool(options.get("preset"))
        if declared:
            # The build told us which names it accepts, so ask for exactly one.
            variants = [preset + quality + unclamp, preset + quality, quality, preset]
        else:
            # Silent help output - some builds print the encoder header and no
            # options at all. Then every plausible spelling deserves its own shot:
            # a build without the p1..p7 aliases rejects `-preset p5` outright, and
            # trying only that first name made a working card look unusable.
            variants = [
                ["-preset", name] + quality + unclamp
                for name in HW_PRESET_PREFERENCES.get(family, ())
            ]
            variants += [quality, preset]
    elif family == "vaapi":
        variants = [flag("-rc_mode", "ICQ") + ["-global_quality", q], ["-global_quality", q], []]
    elif family == "qsv":
        # VP9 (and AV1) over Quick Sync open on Intel's *low-power* encode path on much of
        # the silicon that has them, and asking for an ordinary MFX session is what made a
        # real vp9_qsv row read "no working flags". H.264/HEVC do not need it and are better
        # off without it, so it is offered per codec - as one more attempt the probe decides,
        # never as an assumption.
        low_power = flag("-low_power", "1") if _hw_codec_of(encoder) in ("vp9", "av1") else []
        variants = [
            preset + low_power + ["-global_quality", q],
            preset + ["-global_quality", q],
            low_power + ["-global_quality", q],
            ["-global_quality", q],
            preset,
            [],
        ]
    elif family == "amf":
        cqp = flag("-rc", "cqp")
        variants = [cqp + flag("-qp_i", q) + flag("-qp_p", q), cqp, ["-global_quality", q], []]
    elif family == "videotoolbox":
        variants = [["-q", q], ["-global_quality", q], []]
    else:
        variants = [[]]

    distinct: list[list[str]] = []
    for variant in variants:
        if variant and variant not in distinct:
            distinct.append(variant)
    # The plain-defaults attempt is always kept - it is the one that works on any
    # build, however old - so only the richer variants compete for the budget.
    return distinct[: max(0, HW_MAX_VARIANTS - 1)] + [[]]


def _hw_recipe(
    encoder: str, settings: dict | None = None, options: dict[str, set[str]] | None = None
) -> dict:
    """The preferred argument set for one hardware encoder, split by position.

    ``pre_input`` goes before ``-i`` (device selection), ``filters`` right after
    it (getting frames into GPU memory), ``codec_args`` after ``-c:v <encoder>``
    (rate control). Detection and conversion share this builder, so nothing can
    pass its test encode and then be driven differently later.
    """
    settings = settings or {}
    pre, filters = _hw_chains(encoder, settings)[0]
    codec_args = _hw_codec_variants(encoder, options or {})[0]
    return {"pre_input": pre, "filters": filters, "codec_args": codec_args}


def _ffmpeg_encoder_names(ffmpeg_resolved: str) -> set[str]:
    """Encoder names this ffmpeg build was compiled with (`-encoders` output).

    Used only to skip test encodes for codecs that cannot exist here; passing
    this filter is not proof that an encoder works.
    """
    try:
        proc = subprocess.run(
            [ffmpeg_resolved, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    names: set[str] = set()
    for line in (proc.stdout or "").splitlines():
        # A listing row is " V....D h264_nvenc   NVIDIA NVENC ...". The legend
        # rows printed above it (" V..... = Video") have no identifier where the
        # encoder name belongs, so they cannot match.
        match = re.match(r"^\sV[^ \t]{5}\s+([A-Za-z][\w-]{2,})", line)
        if match:
            names.add(match.group(1))
    return names


def _ffmpeg_version_line(ffmpeg_resolved: str) -> str:
    """First line of ``ffmpeg -version``, e.g. 'ffmpeg version 6.1.1 ...'.

    Worth one extra process per detection run: "FFmpeg is newer than your driver"
    can only be judged with the build in hand, and quoting it beats asking the
    user to go find out.
    """
    try:
        proc = subprocess.run(
            [ffmpeg_resolved, "-hide_banner", "-version"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    for line in (proc.stdout or "").splitlines():
        if line.strip():
            return line.strip()[:120]
    return ""


def _ffmpeg_advice(results: list[dict]) -> list[str]:
    """What to do about a failed probe, based on how it failed.

    "No GPU here" and "the GPU refused the session FFmpeg asked for" look identical
    in the status line but need opposite fixes, so they are spelled out separately.
    """
    kinds = {item.get("kind") for item in results if not item.get("usable")}
    working = [i["encoder"] for i in results if i.get("usable")]
    if working:
        # Nothing here needs fixing, so do not sound like it does: an NVIDIA-less
        # laptop with working Quick Sync would otherwise be told to go install a
        # driver it will never have.
        return [
            f"Video encoding can run on the GPU using {', '.join(working)}; "
            f"the other backends reported no device here and stay on the CPU."
        ]
    advice: list[str] = []
    if "driver_refused" in kinds:
        advice.append(
            "A GPU encoder was found and FFmpeg tried to use it, but the driver refused "
            "the encode setup (\u201cCannot get the preset configuration: unsupported param\u201d). "
            "No argument set fixes that: it usually means this FFmpeg was built against a "
            "newer NVENC API than the installed graphics driver supports. Update the driver, "
            "or replace FFmpeg with a build matched to it; conversions keep using libx264 until then."
        )
    if "device_missing" in kinds and "driver_refused" not in kinds:
        if os.name == "nt":
            # The container advice below is meaningless on a desktop Windows box.
            advice.append(
                "No GPU runtime was reachable from this process. On Windows that means the "
                "vendor driver is missing or too old for this FFmpeg build: NVIDIA needs its "
                "driver installed (nvenc), Intel Quick Sync needs the Intel graphics driver "
                "with media support, AMD needs the AMF runtime. VAAPI is a Linux backend and "
                "is not offered here at all."
            )
        else:
            advice.append(
                "No GPU runtime is reachable from this process. Inside a container the device "
                "has to be passed through (NVIDIA: nvidia-smi must work inside it; Intel/AMD: "
                "/dev/dri/renderD128 has to exist)."
            )
    if "session_failed" in kinds:
        advice.append(
            "A GPU was found but FFmpeg could not hold frames on it. That is often a device "
            "chain this build does not use rather than missing hardware - every chain tried is "
            "shown above. Updating the graphics driver, or using a full FFmpeg build instead "
            "of an essentials one, usually clears it."
        )
    if "timeout" in kinds:
        advice.append(
            "Some encoders were not finished within the time budget. Re-detect when the "
            "machine is otherwise idle - a driver initialising slowly can hold the run up."
        )
    return advice


def _ffmpeg_hwaccel_methods(ffmpeg_resolved: str) -> list[str]:
    """Hardware acceleration methods compiled into this build (informational)."""
    try:
        proc = subprocess.run(
            [ffmpeg_resolved, "-hide_banner", "-hwaccels"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    methods = []
    for line in (proc.stdout or "").splitlines():
        value = line.strip()
        if value and value.lower().startswith("hardware acceleration"):
            continue
        if value and " " not in value and re.fullmatch(r"[a-z0-9_]+", value):
            methods.append(value)
    return methods


# Signatures that mean "this device, driver or runtime is simply not here". Every
# argument set *and* every device chain fails identically against them, so neither
# retrying nor testing the rest of the family buys anything.
#
# Vendor runtimes are named differently per OS, and only the Linux spellings were
# ever seen here: a Windows box without an NVIDIA driver says `Cannot load
# nvcuda.dll`, not `libcuda.so.1`, and that went unrecognised - three NVENC rows
# got labelled "no working flags" and probed individually instead of once.
HW_DEVICE_MISSING_MARKERS = (
    # NVIDIA - Linux loader name and Windows DLL name, plus the encode API library.
    "cannot load libcuda",
    "cannot load nvcuda",
    "nvcuda.dll",
    "nvencodeapi",
    "no cuda device",
    "cuda driver",
    # VAAPI: no libva on Windows at all, and no render node in a Linux container.
    "no va display",
    "va_getdriverinfo",
    "drm available nodes",
    "failed to initialise vaapi",
    "unknown libva",
    "libva error",
    # Intel Quick Sync: no iGPU, or no media runtime/driver behind it.
    "mfx session",
    "oneapi",
    "d3d11va adapter",
    "dxva2",
    "no compatible gpu",
    # Generic device-open failures.
    "device creation failed",
    "could not find a valid device",
    "unsupported device",
    "failed to open",
    "no such file or directory",
    "module could not be found",
    "init_hw_device",
)


# The device exists and answered, but refused to set up an encode session. This is
# not something any argument fixes, and it needs different advice from "no GPU":
# usually FFmpeg built against a newer NVENC API than the installed driver.
HW_DRIVER_REFUSED_MARKERS = (
    "cannot get the preset configuration",
    "unsupported param",
    "nvenc initialization",
    "driver is too old",
    "encode api version",
)


# The device answered but could not be made to hold frames - often a wrong device
# chain rather than absent hardware, so other chains are still worth trying.
HW_SESSION_FAILED_MARKERS = (
    "child frames context",
    "hwframescontext",
    "error initializing a child",
    "cannot initialize hwframe",
    "failed to create",
    "unsupported configuration",
)


def _hw_failure_kind(reason: str) -> str:
    """Classify a failed probe so the panel can explain it, not just report it."""
    text = (reason or "").lower()
    if not text:
        return "unknown"
    if "timed out" in text:
        return "timeout"
    if _hw_is_device_missing(text):
        # Absent beats everything else: nothing further can be learned about it.
        return "device_missing"
    if any(marker in text for marker in HW_DRIVER_REFUSED_MARKERS):
        return "driver_refused"
    if any(marker in text for marker in HW_SESSION_FAILED_MARKERS):
        return "session_failed"
    return "arguments" if _hw_should_retry_variants(reason) else "unknown"


def _hw_is_device_missing(reason: str) -> bool:
    """Is the hardware (or its runtime) absent, rather than our flags being wrong?"""
    text = (reason or "").lower()
    return any(marker in text for marker in HW_DEVICE_MISSING_MARKERS)


def _hw_should_retry_variants(reason: str, timed_out: bool = False) -> bool:
    """Worth trying a simpler argument set?

    Anything the device itself did not refuse is worth one more try. This used to be
    a whitelist of option-parse messages, which misread
    `Cannot get the preset configuration: unsupported param (12)` - the NVIDIA driver
    rejecting the *preset*, while encoder defaults work fine - as a missing device,
    and so gave up after a single attempt on a machine with a real GPU.
    """
    if timed_out or not reason:
        return False
    return not _hw_is_device_missing(reason)


def _probe_error_text(proc) -> str:
    """The one line from ffmpeg that explains why an encode could not run."""
    lines = [
        ln.strip()
        for ln in ((proc.stderr or "") + "\n" + (proc.stdout or "")).splitlines()
        if ln.strip()
    ]
    for line in lines:
        if any(
            word in line
            for word in (
                "Cannot",
                "cannot",
                "Error",
                "error",
                "No ",
                "not found",
                "failed",
                "Failed",
                "Impossible",
            )
        ):
            return line[:220]
    return lines[0][:220] if lines else f"exit code {proc.returncode}"


def _probe_hw_encoder(
    ffmpeg_resolved: str, encoder: str, settings: dict, recipe: dict | None = None
) -> tuple[bool, str]:
    """Run a fraction of a second of real GPU encode and report the outcome.

    *recipe* is one entry from :func:`_hw_codec_variants` wrapped with the family's
    device chain; omit it to use the preferred set for this build.
    """
    if recipe is None:
        recipe = _hw_recipe(encoder, settings)
    cmd = [
        ffmpeg_resolved,
        "-hide_banner",
        "-nostats",
        "-loglevel",
        "error",
        *recipe["pre_input"],
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=256x256:r=10:d=0.5",
        *recipe["filters"],
        "-c:v",
        encoder,
        *recipe["codec_args"],
        "-frames:v",
        "8",
        "-an",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=HW_PROBE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, f"test encode timed out after {HW_PROBE_TIMEOUT}s"
    except OSError as exc:
        return False, f"could not run ffmpeg: {exc}"
    if proc.returncode == 0:
        return True, ""
    return False, _probe_error_text(proc)


def detect_hardware_encoders(settings: dict, on_progress=None) -> dict:
    """Probe every plausible hardware encoder on this host.

    Returns the raw detection result; whether the user switched the feature on
    is applied later by hardware_report() so a cached probe stays valid across
    settings changes.

    *on_progress* is called with a copy of the report after each encoder finishes.
    Detection can take tens of seconds on Windows - every candidate spawns ffmpeg,
    and a driver that has to load late is slower still - so the Settings panel
    shows what has been tested so far instead of a spinner until the last one is
    done. Without that, a slow machine looks identical to a hung one.
    """
    resolved = _binary_path(settings["ffmpeg_path"])
    report = {
        "ffmpeg": settings.get("ffmpeg_path", ""),
        "ffmpeg_resolved": resolved,
        "ffmpeg_found": bool(resolved) and Path(resolved).is_file(),
        "platform": platform.system(),
        "render_nodes": _vaapi_render_nodes(),
        "hwaccel_methods": [],
        "candidates": [],
        "available": [],
        "results": [],
        "encoder_args": {},
        "recipes": {},
        "skipped_families": [],
        "tested": 0,
        "pending": 0,
        "advice": [],
        "ffmpeg_version": "",
        "note": (
            "Hardware encoding applies to video only. Audio conversions "
            "(MP3/AAC/FLAC/WAV) have no GPU encoder to offload and always "
            "run on the CPU."
        ),
    }
    if not report["ffmpeg_found"]:
        report["error"] = f"ffmpeg not found at {resolved}"
        log.warning("hardware detection skipped: %s", report["error"])
        return report

    # Re-read every encoder's help: the binary may have been upgraded in place, and
    # a cached option list from the previous build would silently reintroduce flags
    # this one rejects.
    _HW_OPTIONS_CACHE.clear()
    started = time.monotonic()
    listed = _ffmpeg_encoder_names(resolved)
    report["hwaccel_methods"] = _ffmpeg_hwaccel_methods(resolved)
    report["ffmpeg_version"] = _ffmpeg_version_line(resolved)
    # Compiled-in first, so we do not waste a test encode per impossible codec.
    applicable = [name for name in HW_AUTO_ORDER if name in listed]
    # Then drop backends that cannot exist on this OS. Windows FFmpeg builds ship the
    # VAAPI encoders with no libva behind them, and every row failing there reads like
    # a GPU problem when it is simply an irrelevant code path.
    skipped_families = sorted(
        {_hw_family(name) for name in applicable if not _hw_family_applies(_hw_family(name))}
    )
    candidates = [name for name in applicable if _hw_family_applies(_hw_family(name))]
    candidates = candidates[:HW_MAX_PROBES]
    report["candidates"] = candidates
    report["skipped_families"] = [
        {
            "family": f,
            "label": HW_ENCODER_FAMILIES.get(f, f),
            "reason": f"not available on {platform.system()}",
        }
        for f in skipped_families
    ]
    report["pending"] = len(candidates)

    # Device-level verdicts per family, so "no NVIDIA runtime here" is discovered
    # once rather than re-proved for every codec that family offers.
    family_verdict: dict[str, str] = {}

    for position, encoder in enumerate(candidates):
        # A driver that hangs on open would otherwise stall the whole run, and the
        # panel would look broken from here. Say what was skipped instead.
        if position and time.monotonic() - started > HW_DETECT_DEADLINE:
            report["truncated"] = True
            report["skipped"] = list(candidates[position:])
            for encoder in candidates[position:]:
                report["results"].append(
                    {
                        "encoder": encoder,
                        "family": _hw_family(encoder),
                        "label": HW_ENCODER_FAMILIES.get(_hw_family(encoder), _hw_family(encoder)),
                        "codec": _hw_codec_of(encoder),
                        "usable": False,
                        "reason": f"not tested: detection stopped after {HW_DETECT_DEADLINE}s",
                        "args": [],
                        "variants_tried": 0,
                        "kind": "timeout",
                    }
                )
            break

        family = _hw_family(encoder)
        inherited = family_verdict.get(family)
        if inherited:
            report["results"].append(
                {
                    "encoder": encoder,
                    "family": family,
                    "label": HW_ENCODER_FAMILIES.get(family, family),
                    "codec": _hw_codec_of(encoder),
                    "usable": False,
                    "reason": f"not re-tested: {inherited}",
                    "args": [],
                    "variants_tried": 0,
                    "kind": _hw_failure_kind(inherited),
                    "inherited": True,
                }
            )
            report["tested"] = len(report["results"])
            report["pending"] = max(0, len(candidates) - report["tested"])
            if on_progress is not None:
                on_progress(dict(report, results=[dict(i) for i in report["results"]]))
            continue

        options = _ffmpeg_encoder_options(resolved, encoder)

        # Walk device chains and argument sets together, and keep whichever combo
        # actually opens. Both halves vary by build and driver: which device chain
        # Quick Sync needs differs between Linux and Windows, and which preset names
        # NVENC accepts differs between FFmpeg versions. The winning combination is
        # recorded so a conversion reuses the bytes proven here, not a fresh guess.
        ok, reason, winning = False, "", []
        winning_recipe: dict | None = None
        tried = 0
        chains = _hw_chains(encoder, settings)
        arg_sets = _hw_codec_variants(encoder, options)

        # Interleaved by preference depth rather than chain-major, because the usual
        # culprit is the device chain, not the preset: walking one chain's whole
        # argument list first can spend the entire budget there and never reach a
        # later chain that would have worked with the very first argument set.
        for depth in range(max(len(chains), len(arg_sets))):
            pre_input, filters = chains[depth] if depth < len(chains) else chains[0]
            codec_args = arg_sets[depth] if depth < len(arg_sets) else arg_sets[-1]
            recipe = {"pre_input": pre_input, "filters": filters, "codec_args": codec_args}
            tried += 1
            ok, reason = _probe_hw_encoder(resolved, encoder, settings, recipe)
            log.debug(
                "hardware probe %s attempt %d (%s): %s",
                encoder,
                tried,
                " ".join(pre_input + filters) or "sysmem",
                "ok" if ok else (reason or "failed")[:160],
            )
            if ok:
                winning = codec_args
                winning_recipe = recipe
                break
            timed_out = "timed out" in (reason or "")
            # Retry unless the device itself said no. A missing GPU/driver answers
            # identically whatever else is passed; a refusal aimed at one flag, or at
            # one device chain, may well succeed without it.
            if not _hw_should_retry_variants(reason, timed_out):
                break
            if tried >= HW_MAX_ATTEMPTS:
                reason = f"{reason} (attempt budget of {HW_MAX_ATTEMPTS} reached)"
                break
            if time.monotonic() - started > HW_DETECT_DEADLINE:
                reason = f"{reason} (further attempts stopped after {HW_DETECT_DEADLINE}s)"
                break

        item = {
            "encoder": encoder,
            "family": _hw_family(encoder),
            "label": HW_ENCODER_FAMILIES.get(_hw_family(encoder), _hw_family(encoder)),
            "codec": _hw_codec_of(encoder),
            "usable": ok,
            "reason": reason,
            "args": winning,
            "device": " ".join(winning_recipe["pre_input"]) if winning_recipe else "",
            "filters": " ".join(winning_recipe["filters"][1:]) if winning_recipe else "",
            "variants_tried": tried,
            "kind": "ok" if ok else _hw_failure_kind(reason),
        }
        if ok:
            report["recipes"][encoder] = winning_recipe
        if not ok and _hw_is_device_missing(reason):
            # "Cannot load libcuda.so.1" applies to hevc_nvenc and av1_nvenc as much
            # as to h264_nvenc; carrying the verdict forward skips three more test
            # encodes on a host where probing is already the slow part.
            family_verdict[family] = f"{encoder}: {reason}"
        report["results"].append(item)
        if ok:
            report["available"].append(encoder)
            report["encoder_args"][encoder] = winning
        report["advice"] = _ffmpeg_advice(report["results"])

        report["tested"] = len(report["results"])
        report["pending"] = max(0, len(candidates) - report["tested"])
        report["advice"] = _ffmpeg_advice(report["results"])
        if on_progress is not None:
            on_progress(dict(report, results=[dict(i) for i in report["results"]]))
    return report


# _HW_CACHE carries a generation number as well as the result. Every run started owns one
# generation, and only that run may write the cache: without it a probe that finishes late can
# overwrite the results of a newer run for the same ffmpeg (the Settings panel used to ask for
# a refresh once per poll, so two runs could genuinely be in flight at once).
_HW_LOCK = threading.Lock()
_HW_CACHE: dict = {
    "key": None,
    "status": "idle",
    "data": None,
    "error": None,
    "checked_at": None,
    "generation": 0,
}


def _hardware_cache_key(settings: dict) -> str:
    """Identity of what a probe result describes: OS, ffmpeg binary, its mtime.

    Keying on the modification time means replacing ffmpeg (an upgrade, or a new
    path in Settings) invalidates the old result instead of serving it forever.
    Results otherwise live until refreshed by hand: a TTL would let a conversion
    silently fall back to the CPU the moment the cache expired mid-session.
    """
    resolved = _binary_path(settings["ffmpeg_path"])
    try:
        stamp = int(Path(resolved).stat().st_mtime)
    except OSError:
        stamp = 0
    return f"{os.name}|{resolved}|{stamp}"


def _log_detection_result(report: dict) -> None:
    """One line per detection run: what was tried, what worked, how long it took."""
    log.info(
        "hardware detection: %d candidate(s), usable=%s ffmpeg=%s",
        len(report.get("candidates") or []),
        report.get("available") or "none",
        report.get("ffmpeg_version") or report.get("ffmpeg_resolved"),
    )


def _hardware_probe_worker(key: str, settings: dict, generation: int) -> None:
    """Run one detection pass and publish it, if it is still the run being watched.

    *generation* is this run's ticket. A superseded run (same ffmpeg key, started again while
    this one was still encoding) drops its results instead of stamping them over the newer
    run's partial rows - which is what made a repeated-refresh panel show a count that went
    back to zero.
    """

    def mine() -> bool:
        return _HW_CACHE["key"] == key and _HW_CACHE.get("generation") == generation

    def publish(partial: dict) -> None:
        """Hand finished rows to waiters while the run is still going."""
        with _HW_LOCK:
            if mine() and _HW_CACHE["status"] == "probing":
                _HW_CACHE["data"] = partial

    try:
        data = detect_hardware_encoders(settings, on_progress=publish)
        _log_detection_result(data)
        with _HW_LOCK:
            if mine():
                _HW_CACHE["status"] = "ready"
                _HW_CACHE["data"] = data
                _HW_CACHE["error"] = None
                _HW_CACHE["checked_at"] = datetime.now().isoformat(timespec="seconds")
    except Exception as exc:  # never leave the UI waiting on a dead thread
        with _HW_LOCK:
            if mine():
                _HW_CACHE["status"] = "failed"
                _HW_CACHE["error"] = str(exc)


def pick_hw_encoder(
    settings: dict, available: list[str], target_format: str | None = None
) -> str | None:
    """Which hardware encoder a conversion should use, or None for the CPU.

    A specific choice is honoured only when it actually passed its test encode;
    otherwise Auto picks the first usable one, so a stale HW_ENCODER value from
    another machine degrades to the best available rather than failing.

    ``target_format`` narrows the field to encoders whose codec the container may
    actually hold. Without it a machine that probed `h264_nvenc` green picks H.264
    for *every* job, and an H.264 stream cannot legally live in a WebM - so
    mp4 -> WebM fell back to a CPU VP9 encode even on a box with `av1_nvenc` green
    beside it. Choosing per target is what makes "convert on the GPU" mean what it
    says: H.264 for MP4, AV1/VP9 for WebM, whichever of them this machine proved.
    """
    if not available:
        return None
    candidates = available
    if target_format:
        candidates = [enc for enc in available if hw_encoder_matches_container(enc, target_format)]
        if not candidates:
            # Nothing on this machine can write a codec the container accepts.
            return None
    wanted = (settings.get("hw_encoder") or "").strip()
    if wanted and wanted in candidates:
        return wanted
    for encoder in HW_AUTO_ORDER:
        if encoder in candidates:
            return encoder
    return candidates[0]


def hardware_report(
    settings: dict | None = None, refresh: bool = False, start: bool = True
) -> dict:
    """Detection results plus the live settings view of them.

    Probing spawns ffmpeg repeatedly, so it runs in a background thread and this
    returns immediately with status "probing"; the caller polls until "ready".

    ``start=False`` reads whatever is already known and never launches a probe.
    Conversions use that: silently spawning test encodes while someone converts a
    video makes the app look like it is doing things it was never asked to do.
    """
    settings = settings or get_settings()
    key = _hardware_cache_key(settings)

    with _HW_LOCK:
        same_binary = _HW_CACHE["key"] == key
        cached = (
            same_binary
            and _HW_CACHE["status"] in ("ready", "failed", "probing")
            and not (refresh and _HW_CACHE["status"] != "probing")
        )
        if cached:
            status = _HW_CACHE["status"]
            data, error = _HW_CACHE["data"], _HW_CACHE["error"]
            checked_at = _HW_CACHE["checked_at"]
        elif not start:
            # Asked for something we do not know and may not go and find out.
            status = "idle"
            data, error, checked_at = None, None, None
        else:
            # Exactly one run per key at a time: the branch above already returns for a run
            # that is in flight, so reaching here means a new one is genuinely wanted.
            # .get() because a test may restore the cache from a dict that pre-dates this key.
            _HW_CACHE["generation"] = _HW_CACHE.get("generation", 0) + 1
            generation = _HW_CACHE["generation"]
            _HW_CACHE.update(
                {"key": key, "status": "probing", "data": None, "error": None, "checked_at": None}
            )
            status, data, error, checked_at = "probing", None, None, None
            threading.Thread(
                target=_hardware_probe_worker, args=(key, dict(settings), generation), daemon=True
            ).start()

    # Partial results are published while probing, so a slow host still shows the
    # encoders it has finished rather than an empty spinner.
    available = (data or {}).get("available") or []
    enabled = bool(settings.get("hw_accel_enabled"))
    selected = pick_hw_encoder(settings, available) if enabled else None
    # Per-target picks: the encoder a job would actually get for each container.
    # `selected` alone cannot say "AV1 for WebM while H.264 for MP4", and after
    # 0.6.0 that is exactly what a conversion does.
    selected_for = (
        {
            fmt: pick_hw_encoder(settings, available, fmt)
            for fmt in CONTAINER_VIDEO_CODECS
            if pick_hw_encoder(settings, available, fmt)
        }
        if enabled and available
        else {}
    )
    summary = {
        "status": status,
        "error": error,
        "checked_at": checked_at,
        "enabled": enabled,
        "configured_encoder": settings.get("hw_encoder") or "",
        "selected": selected,
        "selected_label": (HW_ENCODER_FAMILIES.get(_hw_family(selected), "") if selected else None),
        "selected_for": selected_for,
        "available": available,
        "audio_note": (
            (data or {}).get("note")
            or "Hardware encoding applies to video only; audio stays on the CPU."
        ),
    }
    if data:
        summary.update({k: v for k, v in data.items() if k != "note"})
    return summary


def hw_video_encode_plan(settings: dict, target_format: str | None = None) -> dict | None:
    """Arguments for a GPU video encode, or None when the CPU path should run.

    Called by /api/convert. Nothing here blocks: if detection has not finished
    yet the job simply uses libx264, and the next one gets the GPU.

    ``target_format`` decides *which* encoder is asked for, not merely whether the
    chosen one is legal. A hardware encoder produces one specific codec and a
    container holds a fixed set of them: h264_nvenc cannot write a WebM (VP8/VP9/AV1
    only), so on a box whose green rows are `h264_nvenc hevc_nvenc av1_nvenc` the
    H.264 one is simply not a candidate for that job - AV1 is. Falling back to the
    CPU is the honest answer when nothing green fits the container.
    """
    if not settings.get("hw_accel_enabled"):
        return None
    # Read-only: a conversion must never be what kicks off a round of test encodes.
    report = hardware_report(settings, start=False)
    if report.get("status") != "ready":
        return None
    encoder = pick_hw_encoder(settings, report.get("available") or [], target_format)
    if not encoder:
        return None
    # Use the exact arguments that passed the test encode. Re-deriving them here
    # would let a conversion differ from what was proven - and on an older NVENC
    # build that difference is a rejected `-preset p5` and a failed job.
    # Prefer the whole winning combination - device chain included - because which
    # chain opens is exactly the kind of thing that differs per build and OS.
    recipe = (report.get("recipes") or {}).get(encoder)
    if recipe is None:
        options = _ffmpeg_encoder_options(report.get("ffmpeg_resolved", ""), encoder)
        recipe = _hw_recipe(encoder, settings, options)
        winning = (report.get("encoder_args") or {}).get(encoder)
        if winning is not None:
            recipe["codec_args"] = winning
    return {
        "encoder": encoder,
        "label": HW_ENCODER_FAMILIES.get(_hw_family(encoder), encoder),
        **recipe,
    }


def hw_required_for(target_format: str) -> bool:
    """Does converting to this container mean re-encoding?

    MP4 and WebM cannot hold what a typical download already contains (WebM refuses
    H.264/AAC outright), so those conversions burn CPU minutes unless the GPU can do
    them. MKV is a stream copy and needs nothing.
    """
    return target_format in ("mp4", "webm")


def hw_known_unusable(settings: dict) -> bool:
    """True only when detection has finished and found nothing usable.

    An un-probed server answers False: refusing work because something has not been
    measured yet is worse than allowing it.
    """
    report = hardware_report(settings, start=False)
    return report.get("status") == "ready" and not (report.get("available") or [])


def hw_encoder_matches_container(encoder: str, target_format: str) -> bool:
    """Can this hardware encoder's codec legally live in this container?"""
    allowed = CONTAINER_VIDEO_CODECS.get(target_format)
    if allowed is None:
        return True
    return _hw_codec_of(encoder) in allowed


def _detect_os():
    """Detect operating system and architecture."""
    system = platform.system().lower()
    machine = platform.machine().lower()

    # Normalize architecture
    if machine in ("x86_64", "amd64"):
        arch = "amd64"
    elif machine in ("aarch64", "arm64"):
        arch = "arm64"
    elif machine in ("armv7l", "armv7"):
        arch = "armv7"
    else:
        arch = machine

    return system, arch


def _ffmpeg_probe_name() -> str:
    """Executable name to look for inside an extracted FFmpeg archive."""
    return "ffmpeg.exe" if os.name == "nt" else "ffmpeg"


def _ffprobe_sibling_name() -> str:
    """Name of the ffprobe that ships beside ffmpeg in every archive we download."""
    return "ffprobe.exe" if os.name == "nt" else "ffprobe"


def _ffprobe_path(ffmpeg_path: str) -> str:
    """Locate the ffprobe that sits next to the configured ffmpeg.

    Static builds (johnvansickle tar.xz, BtbN zip, evermeet zip) ship ffprobe
    beside ffmpeg and _extract_binary copies both into bin/, so resolve it relative
    to the configured binary first; PATH may contain neither tool.
    """
    try:
        sibling = Path(ffmpeg_path).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if sibling.is_file():
            return str(sibling)
    except (ValueError, OSError):
        pass
    for name in ("ffprobe", "ffprobe.exe"):
        found = shutil.which(name)
        if found:
            return found
    return "ffprobe"


def _chmod_exec(path: Path) -> None:
    """Make a downloaded file runnable where that concept exists.

    POSIX needs the executable bit; Windows has no such bit (chmod there only
    toggles the read-only flag), so it is skipped entirely.
    """
    if os.name == "nt":
        return
    try:
        path.chmod(path.stat().st_mode | 0o111)
    except OSError:
        pass


def _get_yt_dlp_download_url():
    """Get download URL for latest yt-dlp binary."""
    system, arch = _detect_os()

    if system == "windows":
        # Single arch-independent asset named exactly "yt-dlp.exe".
        ext = ".exe"
        url = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
    elif system == "darwin":
        ext = ""
        url = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_macos"
    else:  # Linux and others
        ext = ""
        url = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_linux"

    return url, ext


def _get_ffmpeg_download_url():
    """Get download URL for latest FFmpeg static build."""
    system, arch = _detect_os()

    if system == "windows":
        # Windows builds don't have a simple direct link, use GitHub releases
        if arch == "amd64":
            url = "https://github.com/BtbN/FFmpeg-Builds/releases/latest/download/ffmpeg-master-latest-win64-gpl.zip"
            extract_type = "zip"
        else:
            return None, None
    elif system == "darwin":
        url = "https://evermeet.cx/ffmpeg/getrelease/zip"
        extract_type = "zip"
    else:  # Linux
        if arch == "amd64":
            url = "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz"
            extract_type = "tarxz"
        elif arch == "arm64":
            url = "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-arm64-static.tar.xz"
            extract_type = "tarxz"
        else:
            return None, None

    return url, extract_type


def _extract_binary(download_url, extract_type, target_dir):
    """Download an archive and copy its ffmpeg (and ffprobe) into *target_dir*.

    Matching is OS-aware - ffmpeg.exe on Windows, ffmpeg elsewhere - and only
    regular files are considered, so directory entries such as the BtbN build's
    "bin/" folder can never be mistaken for the binary. ffprobe ships beside
    ffmpeg in every archive we download and /api/file-info needs it for bitrate
    reporting, so it is copied too; without it the Audio page silently shows no
    bitrate on hosts that have no system-wide ffprobe.
    """
    wanted = _ffmpeg_probe_name()
    wanted_probe = _ffprobe_sibling_name()

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpfile = Path(tmpdir) / "download"
        _download_file(download_url, tmpfile)

        extracted_bin = None
        companion_names: list[str] = []

        if extract_type == "zip":
            with zipfile.ZipFile(tmpfile, "r") as zf:
                names = [n for n in zf.namelist() if not n.endswith("/")]
                # Exact basename first, then anything containing "ffmpeg".
                exact = [n for n in names if Path(n).name.lower() == wanted]
                loose = [n for n in names if "ffmpeg" in Path(n).name.lower()]
                pick = exact or loose
                if pick:
                    extracted_bin = Path(tmpdir) / pick[0]
                    zf.extract(pick[0], tmpdir)
                companion_names = [n for n in names if Path(n).name.lower() == wanted_probe]
                for name in companion_names:
                    zf.extract(name, tmpdir)
        elif extract_type == "tarxz":
            with tarfile.open(tmpfile, "r:xz") as tf:
                members = [m for m in tf.getmembers() if m.isfile()]
                exact = [m for m in members if Path(m.name).name.lower() == wanted]
                loose = [m for m in members if "ffmpeg" in Path(m.name).name.lower()]
                pick = exact or loose
                if pick:
                    extracted_bin = Path(tmpdir) / pick[0].name
                    # filter='data' stops the archive writing outside tmpdir or
                    # restamping metadata; available on 3.12+ and backported to 3.10.
                    try:
                        tf.extract(pick[0], tmpdir, filter="data")
                    except TypeError:
                        tf.extract(pick[0], tmpdir)
                companions = [m for m in members if Path(m.name).name.lower() == wanted_probe]
                for member in companions:
                    try:
                        tf.extract(member, tmpdir, filter="data")
                    except TypeError:
                        tf.extract(member, tmpdir)
                    companion_names.append(member.name)
        else:
            # Direct binary (no extraction needed)
            extracted_bin = tmpfile

        if not (extracted_bin and extracted_bin.exists()):
            return None

        target_name = target_dir / extracted_bin.name
        shutil.copy2(str(extracted_bin), str(target_name))
        _chmod_exec(target_name)

        for name in companion_names:
            source = Path(tmpdir) / name
            if not source.is_file():
                continue
            sibling = target_dir / source.name
            shutil.copy2(str(source), str(sibling))
            _chmod_exec(sibling)

        return target_name


@app.route("/api/update-binary", methods=["POST"])
def api_update_binary():
    """Update yt-dlp or ffmpeg binary."""
    data = _json_body()
    binary_type = str(data.get("type", "")).lower()

    if binary_type not in ("yt-dlp", "ffmpeg"):
        return jsonify({"error": "Invalid binary type"}), 400

    _prune_jobs()
    job_id = str(uuid.uuid4())[:8]
    app.job_tracker[job_id] = {
        "url": f"update:{binary_type}",
        "status": "pending",
        "progress": 0,
        "log": "",
        "message": "",
        "is_convert": True,
    }

    def run_update(job_id, binary_type):
        try:
            app.job_tracker[job_id]["status"] = "running"
            app.job_tracker[job_id]["log"] = f"Starting {binary_type} update..."

            bin_dir = _project_root / "bin"
            bin_dir.mkdir(exist_ok=True)

            extract_type = None  # Default: direct download

            if binary_type == "yt-dlp":
                url, ext = _get_yt_dlp_download_url()
                target_name = f"yt-dlp{ext}"
            else:
                url, extract_type = _get_ffmpeg_download_url()
                if not url:
                    app.job_tracker[job_id]["status"] = "failed"
                    app.job_tracker[job_id]["message"] = (
                        f"Unsupported OS/architecture: {_detect_os()[0]}/{_detect_os()[1]}"
                    )
                    return
                target_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"

            app.job_tracker[job_id]["log"] += "\nDownloading..."

            if extract_type and extract_type != "none":
                extracted = _extract_binary(url, extract_type, bin_dir)
                if extracted:
                    final_path = bin_dir / target_name
                    shutil.move(str(extracted), str(final_path))
                    _chmod_exec(final_path)
                else:
                    raise Exception("Failed to extract binary")
            else:
                # Direct download
                final_path = bin_dir / target_name
                # Download beside the target and swap it in only once complete, so a
                # dropped connection cannot replace a working binary with a broken one.
                partial = final_path.with_name(final_path.name + ".part")
                try:
                    _download_file(url, partial)
                    _chmod_exec(partial)
                    os.replace(str(partial), str(final_path))
                finally:
                    if partial.exists():
                        try:
                            partial.unlink()
                        except OSError:
                            pass

            # Update .env with new path
            env_key = "YT_DLP_PATH" if binary_type == "yt-dlp" else "FFMPEG_PATH"
            set_env_value(ENV_PATH, env_key, f"bin/{target_name}")

            app.job_tracker[job_id]["progress"] = 100
            app.job_tracker[job_id]["status"] = "completed"
            app.job_tracker[job_id]["message"] = f"{binary_type} updated successfully!"

        except PermissionError:
            app.job_tracker[job_id]["status"] = "failed"
            app.job_tracker[job_id]["message"] = (
                f"Could not replace {binary_type}: the file is in use (a download or conversion "
                "is probably still running). Wait for it to finish and try again."
            )
        except Exception as e:
            app.job_tracker[job_id]["status"] = "failed"
            app.job_tracker[job_id]["message"] = str(e)

    t = threading.Thread(target=run_update, args=(job_id, binary_type), daemon=True)
    t.start()

    return jsonify({"job_id": job_id})


def _expected_output_stems(output_template: str, url: str) -> list[str]:
    """Ask yt-dlp which filenames it is about to write for this URL.

    ``--print title`` yields the *raw* title ("Big Buck Bunny 4K - Short") while
    ``--restrict-filenames`` writes "Big_Buck_Bunny_4K_-_Short.webm" to disk, so
    matching on the title never matched anything and re-download cleanup silently
    did nothing. ``--simulate --print filename`` reports the real path without
    downloading a byte; later WHEN stages (after_move/before_dl) *do* start a real
    download, so they must not be used here.

    Returns filename stems; an empty list means "unknown" and deletes nothing.
    """
    settings = get_settings()
    downloads = get_downloads_dir(settings)
    cmd = [
        _binary_path(settings["yt_dlp_path"]),
        "--simulate",  # no download, nothing written
        "--print",
        "filename",  # the path yt-dlp would write
        "-o",
        str(downloads / output_template),
        *js_runtime_args(settings),
        "--no-playlist",
        "--restrict-filenames",  # must mirror build_yt_dlp_cmd()
        "--",
        url,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []

    downloads_root = downloads.resolve()
    stems: list[str] = []
    for line in (proc.stdout or "").splitlines():
        candidate = line.strip()
        if not candidate or candidate == "NA":
            continue
        try:
            resolved = Path(candidate).resolve()
        except (OSError, ValueError):
            continue
        # Trust only paths that really live in the downloads directory.
        if resolved.parent != downloads_root:
            continue
        if resolved.stem and resolved.stem not in stems:
            stems.append(resolved.stem)
    return stems


def _remove_existing_files(output_template: str, url: str, job_tracker: dict):
    """Remove any existing files yt-dlp would overwrite for this URL.

    This allows re-downloading the same video in a different format without
    conflicts. Returns the number of files removed.
    """
    stems = _expected_output_stems(output_template, url)
    if not stems:
        return 0

    # Match by stem instead of a glob. Titles routinely carry [ ] ( ) which
    # fnmatch reads as character classes or wildcards, and a plain comparison can
    # never be coaxed into traversing a directory on any OS. This also clears the
    # video's own sidecars/partials (Title.f401.mp4.part, Title.info.json) while
    # leaving derived files such as Title_128kbps.mp3 alone.
    removed = 0
    try:
        # No settings local in this scope; get_downloads_dir() reads them itself.
        entries = list(get_downloads_dir().iterdir())
    except OSError:
        return 0
    for f in entries:
        if not any(f.stem == s or f.name.startswith(s + ".") for s in stems):
            continue
        if f.is_file():
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass

    if removed > 0:
        job_tracker["_removed_count"] = removed

    return removed


STASH_PREFIX = ".redownload-"


def _matches_stems(entry: Path, stems: list[str]) -> bool:
    """Same stem rule _remove_existing_files uses: exact stem, or stem + '.' (sidecars/partials)."""
    return any(entry.stem == s or entry.name.startswith(s + ".") for s in stems)


def _stash_existing_files(output_template: str, url: str, job_id: str) -> dict:
    """Move this video's existing files aside instead of deleting them.

    yt-dlp skips a download whose output already exists, so the old copy has to get out of
    the way before a re-download in another format. Deleting it first meant a failed
    download (network drop, geo-block, bad format) destroyed the only copy. Moving it into
    a hidden ``.redownload-<job>`` folder keeps the same effect for yt-dlp - the name is
    free - while leaving a way back: success discards the folder, failure restores it.
    """
    info: dict = {"stash": None, "moved": [], "stems": []}
    stems = _expected_output_stems(output_template, url)
    if not stems:
        return info
    info["stems"] = stems
    downloads = get_downloads_dir()
    try:
        entries = list(downloads.iterdir())
    except OSError:
        return info
    stash = downloads / f"{STASH_PREFIX}{job_id}"
    for entry in entries:
        if entry.name.startswith(STASH_PREFIX) or not entry.is_file():
            continue
        if not _matches_stems(entry, stems):
            continue
        try:
            stash.mkdir(exist_ok=True)
            os.replace(str(entry), str(stash / entry.name))
            info["moved"].append(entry.name)
            info["stash"] = stash
        except OSError:
            log.warning("job %s: could not move %s aside", job_id, entry.name)
    return info


def _restore_stashed_files(info: dict) -> int:
    """Failed download: clear its leftovers, then put the original files back."""
    stash = info.get("stash")
    if not stash:
        return 0
    downloads = stash.parent
    try:
        for entry in list(downloads.iterdir()):
            if (
                entry.is_file()
                and not entry.name.startswith(STASH_PREFIX)
                and _matches_stems(entry, info.get("stems", []))
            ):
                try:
                    entry.unlink()  # partial output of the failed run
                except OSError:
                    pass
    except OSError:
        pass
    restored = 0
    for name in info.get("moved", []):
        try:
            os.replace(str(stash / name), str(downloads / name))
            restored += 1
        except OSError:
            log.warning("could not restore %s from %s", name, stash)
    try:
        stash.rmdir()
    except OSError:
        pass
    return restored


def _discard_stashed_files(info: dict) -> int:
    """Successful download: the replaced copies are no longer wanted."""
    stash = info.get("stash")
    if not stash:
        return 0
    shutil.rmtree(str(stash), ignore_errors=True)
    return len(info.get("moved", []))


def recover_stashed_downloads() -> int:
    """Startup safety net: put back files stranded by a crash/kill mid re-download."""
    downloads = get_downloads_dir()
    recovered = 0
    try:
        stashes = [d for d in downloads.iterdir() if d.is_dir() and d.name.startswith(STASH_PREFIX)]
    except OSError:
        return 0
    for stash in stashes:
        for entry in stash.iterdir():
            target = downloads / entry.name
            if target.exists():
                continue  # a newer file took the name; leave the old one in the stash
            try:
                os.replace(str(entry), str(target))
                recovered += 1
            except OSError:
                pass
        try:
            stash.rmdir()
        except OSError:
            pass
    if recovered:
        log.warning("recovered %d file(s) left by an interrupted re-download", recovered)
    return recovered


def _remove_partials(stems: list[str]) -> None:
    """Delete whatever a cancelled download left behind (.part files, unmerged streams)."""
    if not stems:
        return
    try:
        for entry in list(get_downloads_dir().iterdir()):
            if (
                entry.is_file()
                and not entry.name.startswith(STASH_PREFIX)
                and _matches_stems(entry, stems)
            ):
                try:
                    entry.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def _run_download_job(
    job_id: str, url: str, settings: dict, job_tracker: dict, output_template: str
):
    """Run one queued download: move old copies aside, download, then discard or restore them."""
    stash_info: dict = {}
    try:
        stash_info = _stash_existing_files(output_template, url, job_id)
    except Exception:
        log.exception("job %s: could not prepare re-download", job_id)
    run_download(job_id, url, settings, job_tracker)
    job = job_tracker.get(job_id, {})
    status = job.get("status")
    moved = stash_info.get("moved")

    if status == "completed":
        if moved:
            n = _discard_stashed_files(stash_info)
            job["removed_files"] = n
            job["message"] = f"{job.get('message', '')} (replaced {n} existing file(s))".strip()
            log.info("job %s: replaced %d existing file(s)", job_id, n)
        return

    if status == "cancelled" and not moved:
        _remove_partials(stash_info.get("stems", []))  # nothing to restore, just tidy up
    if moved:
        n = _restore_stashed_files(stash_info)
        job["removed_files"] = 0
        job["message"] = f"{job.get('message', '')} - your existing file(s) were kept".strip()
        job["log"] = (job.get("log", "") + "\n[portal] original file(s) restored").strip()
        log.warning("job %s: %s; restored %d original file(s)", job_id, status, n)


# ---------------------------------------------------------------------------
# Download queue
# ---------------------------------------------------------------------------
# One worker thread drains app.download_queue, so only one yt-dlp runs at a time. The
# thread starts when something is queued and exits when nothing is left to run - there is
# no idle thread to leak.
QUEUE_WAITING_STATES = ("queued", "paused")


def enqueue_download(job_id: str, url: str, settings: dict) -> int:
    """Add a job to the queue; returns how many jobs are ahead of it (0 = starts now)."""
    with app.queue_lock:
        ahead = len(app.download_queue) + (1 if app.active_download else 0)
        app.download_specs[job_id] = {"url": url, "settings": settings}
        app.download_queue.append(job_id)
        _ensure_queue_worker()
        return ahead


def _ensure_queue_worker() -> None:
    """Start the worker if it is not running. Caller holds queue_lock."""
    worker = app.queue_worker
    if worker is not None and worker.is_alive():
        return
    worker = threading.Thread(target=_queue_worker_loop, daemon=True, name="download-queue")
    app.queue_worker = worker
    worker.start()


def _next_queued_job() -> str | None:
    """First job that is ready to run (paused jobs keep their place but are skipped)."""
    for job_id in app.download_queue:
        job = app.job_tracker.get(job_id)
        if job is not None and job.get("status") == "queued":
            return job_id
    return None


def _queue_worker_loop() -> None:
    while True:
        with app.queue_lock:
            job_id = _next_queued_job()
            if job_id is None:
                # Drop ids whose job vanished (e.g. /api/clear-jobs) and let the thread end.
                app.download_queue[:] = [j for j in app.download_queue if j in app.job_tracker]
                if app.queue_worker is threading.current_thread():
                    app.queue_worker = None
                return
            app.download_queue.remove(job_id)
            spec = app.download_specs.pop(job_id, None)
            job = app.job_tracker[job_id]
            job["status"] = "running"
            job["started_at"] = time.time()
            app.active_download = job_id
        try:
            if spec is not None:
                _run_download_job(
                    job_id,
                    spec["url"],
                    spec["settings"],
                    app.job_tracker,
                    spec["settings"]["output_template"],
                )
        except Exception:
            log.exception("job %s: queue worker error", job_id)
            job["status"] = "failed"
            job["message"] = job.get("message") or "Internal error while downloading"
        finally:
            with app.queue_lock:
                app.active_download = None


def queue_snapshot() -> dict:
    """What the Download page shows: the waiting list plus the current (or latest) job."""
    with app.queue_lock:
        waiting = []
        for position, job_id in enumerate(app.download_queue, start=1):
            job = app.job_tracker.get(job_id)
            if job is None:
                continue
            waiting.append(
                {
                    "job_id": job_id,
                    "url": job.get("url", ""),
                    "status": job.get("status"),
                    "position": position,
                }
            )
        active_id = app.active_download
    current = app.job_tracker.get(active_id) if active_id else None
    if current is None:
        # Nothing running: keep showing the most recent finished download so its result
        # (and log) stays on screen after the queue drains.
        for job_id in reversed(list(app.job_tracker)):
            job = app.job_tracker.get(job_id) or {}
            if (
                job.get("is_download")
                and job.get("status") in _TERMINAL_STATES
                and job.get("cancelled_while") != "queued"
            ):
                active_id, current = job_id, job
                break
    payload = dict(current) if current else None
    if payload is not None:
        payload["job_id"] = active_id
    return {"waiting": waiting, "current": payload, "busy": app.active_download is not None}


def _cancel_download(job_id: str, job: dict) -> str:
    """Cancel a waiting download (remove it) or the running one (stop yt-dlp)."""
    with app.queue_lock:
        if job.get("status") in QUEUE_WAITING_STATES:
            if job_id in app.download_queue:
                app.download_queue.remove(job_id)
            app.download_specs.pop(job_id, None)
            job["status"] = "cancelled"
            job["cancelled_while"] = "queued"
            job["message"] = "Removed from the queue"
            log.info("job %s: removed from queue - %s", job_id, job.get("url", ""))
            return "cancelled"
        if job.get("status") not in JOB_ACTIVE_STATES:
            return "finished"  # it completed in the instant before this request landed
    # Running (the worker may have picked it up an instant ago): flag it and stop the child.
    job["cancel_requested"] = True
    for proc in list((app.job_processes.get(job_id) or {}).values()):
        _terminate_process(proc)
    job["status"] = "cancelled"
    # The worker reacts to the killed child on its own thread and may already have added
    # "your existing file(s) were kept"; do not overwrite what it wrote.
    job["message"] = job.get("message") or "Download cancelled"
    return "cancelled"


def save_settings(data: dict):
    """Persist settings to .env.

    Only adds or updates keys that are present in *data*.  Existing
    entries that are omitted are left untouched so partial payloads
    (e.g. from the Download page) never wipe paths or templates.
    """
    mapping = {
        "yt_dlp_path": "YT_DLP_PATH",
        "ffmpeg_path": "FFMPEG_PATH",
        "node_path": "NODE_PATH",
        "default_format": "DEFAULT_FORMAT",
        "output_template": "OUTPUT_TEMPLATE",
        "subtitles": "SUBTITLES",
        "merge_output": "MERGE_OUTPUT",
        "postprocessor": "POSTPROCESSOR",
        "host": "HOST",
        "port": "PORT",
        "download_location": "DOWNLOAD_LOCATION",
        "ignore_url_parameters": "IGNORE_URL_PARAMETERS",
        "hw_accel_enabled": "HW_ACCEL_ENABLED",
        "hw_encoder": "HW_ENCODER",
        # Persistable so an API caller or a hand-edited payload can set them, but
        # applied only at startup - like HOST/PORT, they need a restart.
        "logging_enabled": "LOGGING_ENABLED",
        "log_level": "LOG_LEVEL",
        "log_dir": "LOG_DIR",
    }
    written = []
    for key, env_key in mapping.items():
        if key in data:
            val = data[key]
            if isinstance(val, bool):
                val = str(val).lower()
            # Written double-quoted; backslashes in Windows paths survive intact.
            set_env_value(ENV_PATH, env_key, val)
            written.append(key)
            log.debug("settings: %s = %r", key, val)
    # Key names only at INFO: paths and URLs are the user's business, and the log
    # file is the thing most likely to be pasted into a forum.
    log.info("settings saved: %s%s", ", ".join(sorted(written)) or "nothing", "" if written else "")
    if {"host", "port"} & set(written):
        log.info("HOST/PORT changed - restart required to rebind")
    if {"logging_enabled", "log_level", "log_dir"} & set(written):
        log.info("logging settings changed - restart required to apply them")


def _missing_binary_error(label: str, configured: str, resolved: str) -> dict | None:
    """Actionable error when a configured tool cannot be found.

    Without this the subprocess raises FileNotFoundError inside a worker thread
    and the UI only shows a bare errno string, which says nothing about the
    setting that caused it.
    """
    if resolved and Path(resolved).is_file():
        return None
    # Worth a log line: this is the failure users hit after moving the checkout or
    # forgetting to install a binary, and it is invisible without one.
    log.warning("%s not runnable (configured=%r resolved=%s)", label, configured, resolved)
    return {
        "error": (
            f"{label} not found at {resolved or repr(configured)}. "
            "Check Binary Paths in Settings; relative paths resolve against "
            f"{_project_root}."
        )
    }


# ---------------------------------------------------------------------------
# Tool status (About page, /api/diag)
# ---------------------------------------------------------------------------

# key in settings -> (label, arguments that print its version)
_TOOLS = (("yt_dlp", "yt-dlp", ["--version"]), ("ffmpeg", "FFmpeg", ["-version"]))

# resolved path -> ((mtime, size), version line). A replaced or updated binary has a
# different stamp, so the answer cannot go stale. Without this cache every About page
# visit spawned `yt-dlp --version`, which costs a whole second on a PyInstaller build.
_TOOL_VERSION_CACHE: dict[str, tuple[tuple[float, int], str]] = {}
_TOOL_VERSION_LOCK = threading.Lock()


def _tool_version_line(binary: str, args: list[str]) -> str:
    """First line of a tool's own version output, or "" when it cannot run.

    "Is the binary there" is only half the question: a 2019 FFmpeg is present,
    runnable, and useless for NVENC, so the version has to travel with the yes.
    """
    if not binary:
        return ""
    try:
        stamp = os.stat(binary).st_mtime, os.stat(binary).st_size
    except OSError:
        stamp = (0.0, -1)
    with _TOOL_VERSION_LOCK:
        hit = _TOOL_VERSION_CACHE.get(binary)
        if hit and hit[0] == stamp:
            return hit[1]

    try:
        proc = subprocess.run([binary, *args], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        line = ""
    else:
        if proc.returncode != 0:
            line = ""
        else:
            text = (proc.stdout or proc.stderr or "").strip()
            first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
            line = first[:120]

    with _TOOL_VERSION_LOCK:
        _TOOL_VERSION_CACHE[binary] = (stamp, line)
    return line


def _short_version(line: str) -> str:
    """'ffmpeg version 7.1.5-essentials_build Copyright ...' -> '7.1.5-essentials_build'.

    The build tag matters as much as the number: it is what told us a Windows box was
    running a 2019 FFmpeg that had no `-preset p5`.
    """
    stripped = re.sub(r"^(ffmpeg|ffprobe)\s+version\s+", "", line.strip(), flags=re.IGNORECASE)
    stripped = stripped.split(" Copyright")[0].strip()
    return stripped or line.strip()


def binary_status(settings: dict | None = None) -> dict:
    """Runnable + version for each external tool: yt-dlp, FFmpeg, Node.js.

    Every entry carries `configured` (what `.env` says), `resolved` (what was actually
    run), `found`, and a `note` explaining a no. A row that only says "missing" sends
    the user hunting; one that names the path it tried answers the question on the spot.
    """
    settings = settings or get_settings()
    tools: dict[str, dict] = {}

    for key, label, args in _TOOLS:
        configured = (settings.get(f"{key}_path") or "").strip()
        resolved = _binary_path(configured)
        line = _tool_version_line(resolved, args)
        present = bool(resolved) and Path(resolved).is_file()
        if line:
            note = ""
        elif not configured:
            note = "not configured - set it on the Settings page"
        elif present:
            note = f"found at {resolved} but it did not run"
        else:
            note = f"nothing runnable at {resolved or repr(configured)}"
        tools[key] = {
            "label": label,
            "configured": configured,
            "resolved": resolved,
            "present": present,
            "found": bool(line),
            "version": _short_version(line) if line else "",
            "version_line": line,
            "note": note,
        }

    # Node is tri-state, and the middle state is the one people miss: it is present,
    # runnable, and too old for YouTube. Saying "detected" there would be a lie.
    node = detect_node_runtime(settings)
    version = node.get("version") or ""
    min_version = ".".join(str(part) for part in MIN_NODE_VERSION)
    if not node["found"]:
        note = (
            f"nothing runnable at {node.get('resolved') or repr(node.get('configured') or '')} - "
            "YouTube extraction needs a JS runtime"
        )
    elif not node["meets_minimum"]:
        note = f"{version} is older than {min_version}, which YouTube requires"
    elif node.get("fallback_used"):
        note = (
            f"configured path {node.get('configured')!r} was not found; "
            f"using {node.get('resolved')} instead"
        )
    else:
        note = ""
    tools["nodejs"] = {
        "label": "Node.js",
        "configured": node.get("configured") or (settings.get("node_path") or ""),
        "resolved": node.get("resolved") or "",
        "present": bool(node["found"]),
        "found": bool(node["found"]),
        "version": version,
        "version_line": f"node {version}" if version else "",
        "meets_minimum": bool(node.get("meets_minimum")),
        "min_version": min_version,
        "fallback_used": bool(node.get("fallback_used")),
        "note": note,
    }

    return tools


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 5000


def _host_port(env: dict) -> tuple[str, int]:
    """Configured bind address and port, tolerant of junk in .env.

    An empty value - including a bare pair of quotes someone may type by hand -
    means "not set", so it falls back to localhost rather than binding to nothing
    and making the app unreachable.
    """

    def clean(key: str, fallback: str) -> str:
        value = (env.get(key) or "").strip().strip('"').strip("'").strip()
        return value or fallback

    host = clean("HOST", DEFAULT_HOST)
    raw_port = clean("PORT", str(DEFAULT_PORT))
    try:
        port = int(raw_port)
    except ValueError:
        print(f"Invalid PORT={raw_port!r} in .env; using {DEFAULT_PORT}")
        port = DEFAULT_PORT
    return host, port


def _lan_addresses() -> list[str]:
    """Best-effort list of this machine's IPv4 addresses for the startup banner."""
    found: list[str] = []
    try:
        info = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        for item in info:
            ip = item[4][0]
            if ip not in found:
                found.append(ip)
    except OSError:
        pass
    try:
        # Connecting a UDP socket does not send anything; it just reveals the
        # interface the OS would use to reach the outside world.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.5)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip not in found:
                found.append(ip)
    except OSError:
        pass
    return found


def build_yt_dlp_cmd(url: str, settings: dict) -> list[str]:
    """Build the yt-dlp command line from settings + URL.

    Keys come from ``get_settings()``, which returns lowercase names; reading
    them any other way silently dropped every option except the binary path.
    """
    cmd = [_binary_path(settings["yt_dlp_path"])]

    fmt = settings.get("default_format", "best")
    if fmt and fmt != "best":
        cmd.extend(["-f", fmt])

    out_tmpl = settings.get("output_template", "%(title)s.%(ext)s")
    cmd.extend(["-o", str(get_downloads_dir(settings) / out_tmpl)])

    if settings.get("subtitles"):
        cmd.extend(["--write-subs", "--write-auto-subs"])

    post = settings.get("postprocessor", "none")

    if settings.get("merge_output"):
        cmd.append("--merge-output-format")
        cmd.append("mkv" if post == "mkv" else "mp4")

    if post == "mp4":
        cmd.extend(["--postprocessor-args", "-c:a aac"])
    elif post == "mkv":
        cmd.extend(["--postprocessor-args", "-c:a libopus"])
    elif post == "audio":
        cmd.append("-x")

    # YouTube needs a JS runtime; pass ours only when it is runnable.
    cmd.extend(js_runtime_args(settings))

    # "--" ends option parsing so a pasted value can never be read as a yt-dlp flag.
    cmd.extend(["--no-playlist", "--restrict-filenames", "--", url])
    return cmd


def run_download(job_id: str, url: str, settings: dict, job_tracker: dict):
    """Run yt-dlp for one job and keep its tracker entry up to date.

    The child process is published in ``app.job_processes`` so /api/cancel can stop it; a
    cancel that lands before the process exists is honoured by the checks around Popen.
    """
    job = job_tracker[job_id]

    def finish_cancelled():
        job["status"] = "cancelled"
        job["message"] = job.get("message") or "Download cancelled"
        job["log"] = f"{job.get('log', '').rstrip()}\n[portal] {job['message']}".strip()
        log.info("job %s: download cancelled - %s", job_id, url)

    try:
        if job.get("cancel_requested"):
            finish_cancelled()
            return
        cmd = build_yt_dlp_cmd(url, settings)
        log.info("job %s: download started - %s", job_id, url)
        log.debug("job %s: command %s", job_id, " ".join(cmd))
        job["status"] = "running"
        job["progress"] = 0
        job["log"] = ""

        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
        )
        app.job_processes.setdefault(job_id, {})["download"] = proc
        if job.get("cancel_requested"):  # cancel arrived while the process was starting
            _terminate_process(proc)

        log_lines = []
        while True:
            line = proc.stdout.readline()
            if not line and proc.poll() is not None:
                break
            if line:
                stripped = line.strip()
                log_lines.append(stripped)
                pct = _parse_percent(stripped)
                if pct is not None:
                    job["progress"] = min(pct, 99)
                job["log"] = "\n".join(log_lines[-500:])

        proc.wait()
        if job.get("cancel_requested"):
            finish_cancelled()
            return
        if proc.returncode == 0:
            job["progress"] = 100
            job["status"] = "completed"
            job["message"] = "Download completed successfully!"
            saved = _downloaded_name(job.get("log", ""))
            log.info(
                "job %s: download completed - %s%s", job_id, url, f" -> {saved}" if saved else ""
            )
        else:
            job["status"] = "failed"
            job["message"] = f"Exit code {proc.returncode}"
            # The tail of yt-dlp's own output is what makes this line diagnosable;
            # the whole transcript stays in the job tracker for the UI.
            tail = " | ".join(job.get("log", "").splitlines()[-3:])
            log.warning(
                "job %s: download failed (exit %s) - %s | %s",
                job_id,
                proc.returncode,
                url,
                tail[:300],
            )

    except Exception as e:
        if job.get("cancel_requested"):
            finish_cancelled()
        else:
            job["status"] = "failed"
            job["message"] = str(e)
            log.exception("job %s: download crashed", job_id)
    finally:
        app.job_processes.pop(job_id, None)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
def get_downloads_dir(settings: dict | None = None) -> Path:
    """Resolve the configured downloads location.

    ``DOWNLOAD_LOCATION`` may be absolute (``D:\\Media`` or ``/srv/downloads``),
    start with ``~``, or be relative to the project root. Anything unusable falls
    back to ``<project root>/downloads`` so a typo cannot strand files somewhere
    the UI does not list.
    """
    settings = settings if settings is not None else get_settings()
    raw = (settings.get("download_location") or "").strip()

    if not raw:
        candidate = _project_root / "downloads"
    else:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = _project_root / candidate

    try:
        candidate.mkdir(parents=True, exist_ok=True)
    except OSError:
        fallback = _project_root / "downloads"
        try:
            fallback.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return fallback
    return candidate


# ---------------------------------------------------------------------------
# Logging - rotating files under logs/, level chosen in .env
# ---------------------------------------------------------------------------
# Until now everything went to stdout, so reading a log meant having redirected
# output before starting the app, and that file grew without limit. A capped
# rotation is the point: an unattended server left in debug mode should be able to
# fill its own log directory and nothing else.
LOG_FILE_NAME = "portal.log"
LOG_DIR_DEFAULT = "logs"
LOG_ENABLED_DEFAULT = False  # file logging is opt-in; the console always talks
LOG_MAX_MB_DEFAULT = 10
LOG_BACKUP_COUNT_DEFAULT = 5  # portal.log plus .1 ... .5
LOG_LEVELS = {
    "critical": logging.CRITICAL,
    "error": logging.ERROR,
    "warning": logging.WARNING,
    "warn": logging.WARNING,
    "info": logging.INFO,
    "debug": logging.DEBUG,
}
DEFAULT_LOG_LEVEL = "info"

# Named after this package, so Flask's app.logger ("yt_dlp_portal.app") and every
# module-level use land in the same place, while werkzeug keeps its own output.
log = logging.getLogger("yt_dlp_portal")
# Every HTTP request line (GET/POST ... -> 200) is logged under this child logger. It still
# goes to the console and the log file for troubleshooting, but the Logs page leaves it out
# unless asked: the page is for what the portal *did*, not which buttons were clicked.
HTTP_LOGGER_NAME = "yt_dlp_portal.http"
http_log = logging.getLogger(HTTP_LOGGER_NAME)
LOGGING_STATE: dict = {}


def _positive_int(raw, default: int, low: int, high: int) -> int:
    """Parse a size/count setting, falling back rather than refusing to start."""
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return min(max(value, low), high)


def get_log_dir(settings: dict | None = None) -> Path:
    """Resolve LOG_DIR the same way DOWNLOAD_LOCATION is resolved.

    Relative to the project root, absolute, or `~`-relative; unusable values fall
    back to <project root>/logs so a typo cannot hide the logs somewhere nobody
    looks.
    """
    settings = settings if settings is not None else get_settings()
    raw = (settings.get("log_dir") or "").strip()
    if not raw:
        return _project_root / LOG_DIR_DEFAULT
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = _project_root / candidate
    return candidate


def log_config() -> dict:
    """Effective logging settings, with anything invalid reported instead of hidden."""
    env = _read_env()
    requested = str(env.get("LOG_LEVEL") or DEFAULT_LOG_LEVEL).strip().lower()
    level = LOG_LEVELS.get(requested, logging.INFO)
    enabled = _as_bool(env.get("LOGGING_ENABLED"), LOG_ENABLED_DEFAULT)
    max_mb = _positive_int(env.get("LOG_MAX_MB"), LOG_MAX_MB_DEFAULT, 1, 1024)
    backups = _positive_int(env.get("LOG_BACKUP_COUNT"), LOG_BACKUP_COUNT_DEFAULT, 0, 50)
    directory = get_log_dir()
    return {
        "level": level,
        "level_name": logging.getLevelName(level).lower(),
        "level_requested": requested,
        "level_valid": requested in LOG_LEVELS,
        "enabled": enabled,
        "dir": str(directory),
        "file": str(directory / LOG_FILE_NAME),
        "max_bytes": max_mb * 1024 * 1024,
        "max_mb": max_mb,
        "backup_count": backups,
        "total_cap_mb": round(max_mb * (backups + 1), 1),
    }


def _convert_label(job: dict) -> str:
    """ "Video.mp4 -> Video.mp3" for a conversion job, for log lines."""
    return f"{job.get('source_file', '?')} -> {job.get('output_file', '?')}"


_OUTPUT_NAME_RES = (
    re.compile(r'^\[Merger\] Merging formats into "(.+)"\s*$'),
    re.compile(r"^\[ExtractAudio\] Destination: (.+?)\s*$"),
    re.compile(r"^\[download\] Destination: (.+?)\s*$"),
    re.compile(r"^\[download\] (.+?) has already been downloaded\s*$"),
)


def _downloaded_name(transcript: str) -> str:
    """Best guess at the file a finished yt-dlp run produced, from its own output.

    The last line that names a destination wins, because merging or audio extraction
    happens after the raw download and replaces its file. Empty when nothing matches.
    """
    found = ""
    for line in transcript.splitlines():
        for pattern in _OUTPUT_NAME_RES:
            m = pattern.match(line.strip())
            if m:
                found = os.path.basename(m.group(1).replace("\\", "/"))
                break
    return found


# In-memory copy of recent log records, always on - independent of LOGGING_ENABLED - so
# the Logs page has something to show even when file logging was never switched on.
LOG_BUFFER_SIZE = 2000
LOG_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
LOG_LEVEL_NUMBERS = {"debug": 10, "info": 20, "warning": 30, "error": 40, "critical": 50}
LOG_TAIL_BYTES = 1024 * 1024  # how much of a log file the Logs page reads from the end
LOG_VIEW_DEFAULT_LINES = 500
LOG_VIEW_MAX_LINES = 2000
_LOG_LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (\w+)\s+(\S+): (.*)$")


class _RingBufferHandler(logging.Handler):
    """Keeps the last N records as plain dicts for GET /api/logs."""

    def __init__(self, capacity: int):
        super().__init__()
        self.name = "portal-memory"
        self.entries: collections.deque = collections.deque(maxlen=capacity)
        self._seq = 0

    def emit(self, record: logging.LogRecord) -> None:
        if record.name == HTTP_LOGGER_NAME:
            return  # web traffic would push real events out of the 2000-line buffer
        try:
            message = record.getMessage()
            if record.exc_info:
                message += "\n" + logging.Formatter().formatException(record.exc_info)
            self._seq += 1  # emit() runs under the handler lock
            self.entries.append(
                {
                    "seq": self._seq,
                    "time": time.strftime(LOG_TIME_FORMAT, time.localtime(record.created)),
                    "level": record.levelname.lower(),
                    "logger": record.name,
                    "message": message,
                }
            )
        except Exception:  # a logging handler must never take the app down
            self.handleError(record)

    def snapshot(self) -> list[dict]:
        self.acquire()
        try:
            return list(self.entries)
        finally:
            self.release()


_LOG_BUFFER = _RingBufferHandler(LOG_BUFFER_SIZE)


def _build_file_handler(path: Path, max_bytes: int, backup_count: int) -> logging.Handler | None:
    """A rotating file handler, or None when the file cannot be written.

    Split out so the rotation limits are testable without waiting for 10 MB.
    """
    try:
        # Only touched once, at setup.
        path.parent.mkdir(parents=True, exist_ok=True)
        # delay=True: importing this module should not leave an empty log file
        # behind on a machine that never logs anything.
        handler = RotatingFileHandler(
            str(path), maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8", delay=True
        )
    except OSError as exc:
        print(f"WARNING: cannot write logs to {path}: {exc}", file=sys.stderr)
        return None
    handler.name = "portal-file"
    return handler


def setup_logging(force: bool = False) -> dict:
    """Attach console + rotating file handlers to the package logger.

    Called at import and again from main() once the working directory is anchored.
    Re-running replaces our own handlers instead of stacking duplicates, which is
    what a doubled-up handler does to a log file: every line written N times.
    """
    global LOGGING_STATE
    config = log_config()

    if force:
        for handler in list(log.handlers):
            if getattr(handler, "name", "") in ("portal-console", "portal-file"):
                try:
                    handler.close()
                finally:
                    log.removeHandler(handler)

    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    if not any(getattr(h, "name", "") == "portal-console" for h in log.handlers):
        console = logging.StreamHandler(sys.stderr)
        console.name = "portal-console"
        console.setFormatter(formatter)
        log.addHandler(console)

    if _LOG_BUFFER not in log.handlers:
        log.addHandler(_LOG_BUFFER)

    file_path = Path(config["file"])
    file_handler = None
    if config["enabled"]:
        if not any(getattr(h, "name", "") == "portal-file" for h in log.handlers):
            file_handler = _build_file_handler(
                file_path, config["max_bytes"], config["backup_count"]
            )
            if file_handler is not None:
                file_handler.setFormatter(formatter)
                log.addHandler(file_handler)
        else:
            file_handler = next(h for h in log.handlers if getattr(h, "name", "") == "portal-file")
    # When disabled there is nothing to warn about: the console keeps working, which
    # is all systemd/journal setups ever had, and no log directory appears next to a
    # checkout that never asked for one.

    log.setLevel(config["level"])
    log.propagate = False  # otherwise the root logger prints it all again

    global _LOGGING_READY
    _LOGGING_READY = True
    LOGGING_STATE = dict(config)
    LOGGING_STATE["file_active"] = file_handler is not None
    if file_handler is not None:
        LOGGING_STATE["file_off_reason"] = ""
    elif not config["enabled"]:
        LOGGING_STATE["file_off_reason"] = "off (LOGGING_ENABLED=false)"
    else:
        LOGGING_STATE["file_off_reason"] = f"could not write to {file_path}"
    if not config["level_valid"]:
        log.warning("unknown LOG_LEVEL=%r; using %s", config["level_requested"], DEFAULT_LOG_LEVEL)
    return LOGGING_STATE


def logging_summary() -> dict:
    """Current logging state for /api/diag and the About page."""
    state = LOGGING_STATE or log_config()
    try:
        size = Path(state["file"]).stat().st_size if state.get("file") else 0
    except OSError:
        size = 0
    rotated = []
    try:
        directory = Path(state["dir"])
        rotated = (
            sorted(p.name for p in directory.glob(LOG_FILE_NAME + "*") if p.is_file())
            if directory.is_dir()
            else []
        )
    except OSError:
        pass
    return {
        "dir": state.get("dir"),
        "file": state.get("file"),
        "file_active": state.get("file_active", False),
        "enabled": state.get("enabled", LOG_ENABLED_DEFAULT),
        "level": state.get("level_name"),
        "level_requested": state.get("level_requested"),
        "level_valid": state.get("level_valid", True),
        "max_mb": state.get("max_mb"),
        "backup_count": state.get("backup_count"),
        "total_cap_mb": state.get("total_cap_mb"),
        "current_size_kb": round(size / 1024, 1),
        "files": rotated,
    }


_LOGGING_READY = False


def ensure_logging() -> dict:
    """Set logging up on first actual use, not at import.

    Loading the module should leave nothing behind: `yt-dlp-portal --version` imported
    the package, configured the file handler, and thereby created `logs/` in a checkout
    that had never served a request. Harmless, but wrong - and visible to anyone
    diffing their working tree.
    """
    global _LOGGING_READY
    if not _LOGGING_READY:
        return setup_logging(force=True)
    return LOGGING_STATE


# Every request is recorded: method, route, status, duration. Werkzeug's own access
# line stays where it is; this one goes to the file, which is the copy someone sends
# in from a machine they cannot sit at.
@app.before_request
def _log_ensure_and_time():
    ensure_logging()
    request._started_at = time.perf_counter()
    return


@app.after_request
def _log_request(response):
    elapsed_ms = (time.perf_counter() - getattr(request, "_started_at", time.perf_counter())) * 1000
    rule = request.url_rule.rule if request.url_rule else request.path
    # Static assets are requested on every page load; logging them at INFO would
    # bury the operations anyone actually reads back through.
    # The Logs page polls /api/logs every few seconds; logging that would make the
    # viewer fill the very log it is showing.
    quiet = request.path.startswith("/static/") or request.path == "/api/logs"
    level = logging.DEBUG if quiet else logging.INFO
    http_log.log(
        level, "%s %s -> %s (%.0f ms)", request.method, rule, response.status_code, elapsed_ms
    )
    if http_log.isEnabledFor(logging.DEBUG) and not quiet:
        # Query strings carry the URLs people paste; full detail is a debug-only
        # thing to keep on disk.
        http_log.debug("           url=%s args=%s", request.url, dict(request.args))
    return response


@app.errorhandler(Exception)
def _log_unhandled_error(exc):
    """Record the traceback, then answer in the shape the UI already understands.

    Flask routes HTTPExceptions here too, and a missing page is not an incident:
    re-raising one made Flask log its own traceback for a plain 404. Returning it
    lets the normal status page happen, and the request line above already recorded
    the code.
    """
    if isinstance(exc, HTTPException):
        return exc
    log.exception("unhandled error on %s %s", request.method, request.path)
    return jsonify({"error": f"internal server error: {exc}"}), 500


def _bytes_to_gb(value: int) -> float:
    return round(value / (1024**3), 2)


def storage_info(directory: Path | None = None) -> dict:
    """Total/free space for the drive holding *directory* (defaults to downloads)."""
    directory = directory or get_downloads_dir()
    info = {
        "path": str(directory),
        "exists": directory.is_dir(),
        "writable": directory.is_dir() and os.access(str(directory), os.W_OK),
        "total_gb": None,
        "free_gb": None,
        "used_gb": None,
        "percent_used": None,
    }
    try:
        # disk_usage takes a path argument across all OSes; str() for older Pythons.
        usage = shutil.disk_usage(str(directory))
    except OSError:
        return info
    info["total_gb"] = _bytes_to_gb(usage.total)
    info["free_gb"] = _bytes_to_gb(usage.free)
    info["used_gb"] = _bytes_to_gb(usage.used)
    info["percent_used"] = round((usage.used / usage.total) * 100, 1) if usage.total else None
    return info


def scrub_url(url: str, ignore_parameters: bool = True) -> str:
    """Strip everything from the first ``&`` onwards when asked to.

    Pasted links carry session/tracking junk that yt-dlp does not need
    (``watch?v=ID&t=30s&si=xyz``). Cutting at the first ``&`` keeps the parameter
    that identifies the video while dropping the rest. A lone ``?`` left hanging at
    the end is trimmed too. Controlled by IGNORE_URL_PARAMETERS.
    """
    cleaned = (url or "").strip()
    if not ignore_parameters or not cleaned:
        return cleaned
    head, separator, _tail = cleaned.partition("&")
    if separator:
        cleaned = head.rstrip("?&")
    return cleaned


def _file_audio_bitrate(path: Path, ffprobe: str) -> int | None:
    """Audio bitrate in bits/s for *path*, or None when it cannot be determined."""
    cmd = [ffprobe, "-v", "quiet", "-print_format", "json", "-show_streams", str(path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    for stream in data.get("streams", []):
        if stream.get("codec_type") == "audio":
            bitrate = stream.get("bit_rate")
            if bitrate:
                try:
                    return int(bitrate)
                except (TypeError, ValueError):
                    return None
    return None


@app.after_request
def _no_stale_assets(response):
    """Never let a browser keep an old copy of the UI.

    Without an explicit Cache-Control, browsers fall back to heuristic caching:
    app.js and index.html were being served from cache after an upgrade, so a new
    template paired with old JavaScript rendered pages blank (the About page was
    reported empty on Windows for exactly this reason). Revalidation is cheap on a
    LAN app; the version query string is the belt to these braces.
    """
    path = request.path or ""
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    elif path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/")
def index():
    # app_version is appended to the /static/ URLs as ?v=... so an upgraded build
    # cannot be served from a stale browser cache (see the note in after_request).
    return render_template(
        "index.html", settings=get_settings(), app_version=yt_dlp_portal.__version__
    )


@app.route("/api/settings", methods=["GET"])
def api_get_settings():
    return jsonify(get_settings())


@app.route("/api/settings", methods=["POST"])
def api_save_settings():
    data = _json_body()
    if not data:
        return jsonify({"error": "JSON object body required"}), 400
    save_settings(data)
    return jsonify({"ok": True})


@app.route("/api/download", methods=["POST"])
def api_start_download():
    data = _json_body()
    raw_url = str(data.get("url") or "").strip()
    if not raw_url:
        return jsonify({"error": "URL is required"}), 400
    if _bad_url(raw_url):
        return jsonify({"error": "Invalid URL"}), 400

    settings = get_settings()
    missing = _missing_binary_error(
        "yt-dlp", settings["yt_dlp_path"], _binary_path(settings["yt_dlp_path"])
    )
    if missing:
        return jsonify(missing), 400

    # Drop tracking/query junk (&t=30s&si=...) unless the user turned that off.
    url = scrub_url(raw_url, settings["ignore_url_parameters"])
    _prune_jobs()
    job_id = str(uuid.uuid4())[:8]
    app.job_tracker[job_id] = {
        "job_id": job_id,
        "is_download": True,
        "url": url,
        "original_url": raw_url,
        "status": "queued",
        "progress": 0,
        "log": "",
        "message": "",
        "removed_files": 0,
        "queued_at": time.time(),
    }

    # The download runs when it reaches the front of the queue. Existing copies of the
    # video are moved aside by the worker (so this request returns at once instead of
    # waiting on yt-dlp's --simulate), deleted only once the new download succeeds and
    # put back if it fails or is cancelled.
    ahead = enqueue_download(job_id, url, settings)
    log.info("job %s: download queued - %s (%d ahead)", job_id, url, ahead)

    return jsonify(
        {
            "job_id": job_id,
            "url": url,
            "scrubbed": url != raw_url,
            "ahead": ahead,
            "queued": ahead > 0,
        }
    )


@app.route("/api/queue")
def api_queue():
    return jsonify(queue_snapshot())


@app.route("/api/queue/<job_id>/pause", methods=["POST"])
def api_queue_pause(job_id):
    with app.queue_lock:
        job = app.job_tracker.get(job_id)
        if job is None:
            return jsonify({"error": "Job not found"}), 404
        if job.get("status") == "paused":
            return jsonify({"job_id": job_id, "status": "paused"})
        if job.get("status") != "queued" or job_id not in app.download_queue:
            return jsonify({"error": "Only a waiting download can be paused"}), 409
        job["status"] = "paused"
    return jsonify({"job_id": job_id, "status": "paused"})


@app.route("/api/queue/<job_id>/resume", methods=["POST"])
def api_queue_resume(job_id):
    with app.queue_lock:
        job = app.job_tracker.get(job_id)
        if job is None:
            return jsonify({"error": "Job not found"}), 404
        if job.get("status") == "queued":
            return jsonify({"job_id": job_id, "status": "queued"})
        if job.get("status") != "paused" or job_id not in app.download_queue:
            return jsonify({"error": "That download is not paused"}), 409
        job["status"] = "queued"
        _ensure_queue_worker()  # the worker may have gone idle while everything was paused
    return jsonify({"job_id": job_id, "status": "queued"})


@app.route("/api/job/<job_id>")
def api_job_status(job_id):
    job = app.job_tracker.get(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    return jsonify(job)


@app.route("/api/cancel/<job_id>", methods=["POST"])
def api_cancel_job(job_id):
    """Stop a running conversion and delete whatever it left half-written.

    Idempotent: hitting Stop twice reports the same outcome, and a job that already
    finished keeps its output - only an interrupted job's incomplete file is removed.
    """
    job, outcome = _cancel_job(job_id)
    if outcome == "not_found":
        return jsonify({"error": "Job not found"}), 404
    if outcome == "not_cancellable":
        return (
            jsonify(
                {
                    "error": (
                        "Only downloads and conversions can be stopped; "
                        "this kind of job has no Stop."
                    )
                }
            ),
            409,
        )
    payload = {
        "job_id": job_id,
        "outcome": outcome,
        "status": job.get("status"),
        "message": job.get("message", ""),
        "removed_files": job.get("removed_files", []),
    }
    if outcome == "finished":
        payload["error"] = "That job already finished, so nothing was stopped or deleted."
    return jsonify(payload)


@app.route("/api/downloads")
def api_list_downloads():
    files = []
    downloads = get_downloads_dir()
    try:
        entries = list(downloads.iterdir())
    except OSError:
        return jsonify(files)
    for f in entries:
        try:
            if f.is_file():
                st = f.stat()
                files.append({"name": f.name, "size": st.st_size, "modified": st.st_mtime})
        except OSError:
            continue  # removed or unreadable while we were listing
    files.sort(key=lambda item: item["modified"], reverse=True)
    return jsonify(files)


def _downloads_child(filename: str, base: Path | None = None) -> Path | None:
    """Resolve *filename* inside the downloads directory, or None if it escapes.

    The browser sends bare filenames taken from /api/downloads, so anything with
    a separator or a ".." segment is rejected instead of being joined onto the
    downloads directory (which silently allowed ../HANDOFF.md to be deleted).
    """
    name = (filename or "").strip()
    if not name or "/" in name or "\\" in name:
        return None
    if Path(name).name != name:
        return None
    downloads_root = (base or get_downloads_dir()).resolve()
    candidate = (downloads_root / name).resolve()
    if candidate == downloads_root or candidate.parent != downloads_root:
        return None
    return candidate


@app.route("/api/file-info")
def api_file_info():
    """Get bitrate information for a file using ffprobe."""
    filename = request.args.get("filename", "")
    if not filename:
        return jsonify({"error": "Filename required"}), 400

    filepath = _downloads_child(filename)
    if filepath is None or not filepath.is_file():
        return jsonify({"error": "File not found"}), 404

    settings = get_settings()
    ffprobe = _ffprobe_path(_binary_path(settings["ffmpeg_path"]))
    return jsonify({"bitrate": _file_audio_bitrate(filepath, ffprobe), "filename": filename})


@app.route("/download/<path:filename>")
def serve_download(filename):
    return send_from_directory(str(get_downloads_dir()), filename)


@app.route("/api/delete-download", methods=["DELETE"])
def api_delete_download():
    """Delete a downloaded file."""
    filename = request.args.get("filename", "")
    if not filename:
        return jsonify({"error": "Filename required"}), 400

    # Bare filenames only: no separators, no escaping the downloads folder.
    filepath = _downloads_child(filename)
    if filepath is None:
        # Rejected because it tried to leave the downloads folder. Loud on purpose:
        # this is the line that tells you something is probing the API.
        log.warning("delete refused for %r (outside the downloads folder)", filename[:200])
        return jsonify({"error": "File not found"}), 404
    if not filepath.is_file():
        return jsonify({"error": "File not found"}), 404

    try:
        filepath.unlink()
        log.info("file deleted: %s", filename)
        return jsonify({"ok": True, "deleted": filename})
    except Exception as e:
        log.warning("could not delete %s: %s", filename, e)
        return jsonify({"error": str(e)}), 500


# ---------------------------------------------------------------------------
# Conversion targets
# ---------------------------------------------------------------------------
AUDIO_TARGETS = ("mp3", "wav", "flac", "aac")
LOSSLESS_TARGETS = ("wav", "flac")
# Which video codecs a container may hold, and what audio goes with them. WebM
# is the awkward one: FFmpeg refuses H.264/AAC inside it, so asking for WebM has
# to mean VP9 + Opus rather than "the same command with another extension".
CONTAINER_VIDEO_CODECS = {
    "mp4": ("h264",),
    "mkv": ("h264", "hevc", "av1", "vp9", "vp8"),
    "webm": ("vp9", "vp8", "av1"),
}
CONTAINER_AUDIO_CODECS = {"mp4": "aac", "mkv": "aac", "webm": "libopus"}
WEBM_VIDEO_CODEC_ARGS = ["-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0", "-row-mt", "1"]
# Containers whose contents FFmpeg can repack by copying packets instead of decoding
# them. Matroska takes almost anything (H.264, HEVC, VP9, AV1, AAC, Opus, AC3, DTS,
# subtitles), so "convert to MKV" should never have re-encoded: measured on a 30 s
# clip, `-c copy` took 115 ms where the old re-encode took 3498 ms - and discarded
# quality doing it. MP4 and WebM are deliberately absent; MP4 refuses most streams it
# was not designed for and WebM rejects H.264/AAC outright, so those genuinely need an
# encode (which is why they are offered only when the GPU can do the work).
REMUX_TARGETS = ("mkv",)
AUDIO_CODECS = {"mp3": "libmp3lame", "wav": "pcm_s16le", "flac": "flac", "aac": "aac"}
# Bitrate used when the caller does not ask for one.
DEFAULT_AUDIO_KBPS = {"mp3": 320, "aac": 256}
DEFAULT_VIDEO_AUDIO_KBPS = 128


def _resolve_output_path(directory: Path, stem: str, out_ext: str, kbps: int | None = None) -> Path:
    """Pick an output name without clobbering anything that already exists.

    The clean name is ``Title.mp3`` — no ``_converted`` noise. Only when that is
    taken (usually a re-encode of the same file) do we qualify it with the bitrate,
    then with a counter, so nothing is silently overwritten by ffmpeg's ``-y``.
    """

    def candidate(name: str) -> Path:
        return directory / f"{name}{out_ext}"

    first = candidate(stem)
    if not first.exists():
        return first

    if kbps:
        labelled = candidate(f"{stem}_{kbps}kbps")
        if not labelled.exists():
            return labelled

    suffix = f"_{kbps}kbps" if kbps else ""
    counter = 2
    while True:
        attempt = candidate(f"{stem}{suffix}_{counter}")
        if not attempt.exists():
            return attempt
        counter += 1


# ---------------------------------------------------------------------------
# Stopping a running conversion
# ---------------------------------------------------------------------------
# Until now a conversion could not be interrupted at all: the ffmpeg handle lived only
# inside the worker thread, so the popup's × removed the UI while the encode carried on
# with nothing left to control it. The live process is recorded per job so it can be
# terminated on request, and whatever it had written but never finished is deleted.

JOB_ACTIVE_STATES = ("pending", "queued", "paused", "running")


def _terminate_process(proc: subprocess.Popen) -> None:
    """Ask one child process to stop, then force it if it ignores the request.

    terminate() first because that is the polite exit; ffmpeg still writes a *valid but
    truncated* file when it dies on a signal, which is why _discard_unfinished_output()
    has to run afterwards no matter how the process actually went.
    """
    try:
        if proc.poll() is None:
            if os.name == "nt":
                _kill_process_tree(proc)
            else:
                proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
    except (OSError, subprocess.SubprocessError):
        # Already gone, or refused to be waited on - either way it is not running.
        pass


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """Stop a process and everything it started (Windows).

    terminate() on Windows ends only that one process. When the configured binary is a
    launcher - a .cmd/.bat wrapper, a Scoop or Chocolatey shim, or the yt-dlp.exe that pip
    installs, which starts python.exe as a child - the real work keeps running and keeps
    the output pipe open, so a Stop would leave the encode going. taskkill /T takes the
    whole tree; if it cannot run, fall back to ending just the process we hold.
    """
    try:
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    if proc.poll() is None:
        proc.terminate()


def _discard_unfinished_output(job_id: str, job: dict) -> list[str]:
    """Delete the file a stopped job was still writing. Returns the names removed.

    Only the job's own ``output_file`` is touched, and only if it exists: that name was
    chosen by _resolve_output_path() against files that existed *before* the job started,
    so anything on disk under it now came from this job. The file being converted **from**
    is never removed - stopping a conversion must not destroy the download it read.
    """
    name = job.get("output_file") or ""
    target = _downloads_child(name)
    if target is None or not target.is_file():
        return []
    try:
        target.unlink()
    except OSError as exc:
        log.warning("job %s: could not delete unfinished output %s: %s", job_id, name, exc)
        return []
    return [name]


def _cancel_job(job_id: str) -> tuple[dict | None, str]:
    """Stop one conversion and clean up after it. Returns (job, outcome).

    Outcomes: ``cancelled`` (stopped now), ``finished`` (it had already completed or
    failed - its output belongs to the user and is left alone), ``not_cancellable``
    (a download, which has no Stop button yet), ``not_found``.
    """
    job = app.job_tracker.get(job_id)
    if job is None:
        return None, "not_found"

    status = job.get("status")
    if status not in JOB_ACTIVE_STATES:
        # completed/failed/cancelled already own their outcome *and* their files.
        return job, "finished"

    if job.get("is_download"):
        return job, _cancel_download(job_id, job)

    if not job.get("is_convert"):
        return job, "not_cancellable"

    # The worker thread checks this flag between reads and before any CPU retry, so it
    # cannot restart the very encode the user just aborted.
    job["cancel_requested"] = True

    # Snapshot first: the worker thread drops its own entry from job_processes in a
    # `finally` the moment the process it was reading dies, which is exactly while this
    # loop is terminating it. Iterating the live dict raised "dictionary changed size
    # during iteration" and left the encode running.
    slots = list((app.job_processes.get(job_id) or {}).values())
    for proc in slots:
        _terminate_process(proc)

    removed = _discard_unfinished_output(job_id, job)
    job["status"] = "cancelled"
    job["cancelled_while"] = status
    job["removed_files"] = removed
    if removed:
        job["message"] = f"Stopped \u2014 {removed[0]} was incomplete and has been deleted"
    else:
        job["message"] = "Stopped before any output was written"
    # The message alone only reaches a toast, which disappears in seconds. Writing it into
    # the log too is what lets the tray row keep explaining what the Stop actually did.
    job["log"] = f"{job.get('log', '').rstrip()}\n[portal] {job['message']}".strip()
    log.info(
        "job %s: conversion cancelled while %s - %s (%d unfinished file(s) removed)",
        job_id,
        status,
        _convert_label(job),
        len(removed),
    )
    return job, "cancelled"


@app.route("/api/convert", methods=["POST"])
def api_convert():
    """Convert a downloaded file to a different format using ffmpeg."""
    data = _json_body()
    filename = str(data.get("filename") or "")
    target_format = str(data.get("format") or "mp4").lower()
    target_bitrate = data.get("bitrate")  # Optional bitrate in kbps

    if not filename or not target_format:
        return jsonify({"error": "Filename and format required"}), 400

    filepath = _downloads_child(filename)
    if filepath is None or not filepath.is_file():
        return jsonify({"error": "File not found"}), 404

    ext_map = {
        "mp4": ".mp4",
        "mkv": ".mkv",
        "webm": ".webm",
        "mp3": ".mp3",
        "wav": ".wav",
        "flac": ".flac",
        "aac": ".aac",
    }
    out_ext = ext_map.get(target_format)
    if not out_ext:
        return jsonify({"error": f"Unsupported format: {target_format}"}), 400

    settings = get_settings()
    missing = _missing_binary_error(
        "FFmpeg", settings["ffmpeg_path"], _binary_path(settings["ffmpeg_path"])
    )
    if missing:
        return jsonify(missing), 400

    # Mirror what the Videos page hides, so the rule holds for anything calling the
    # API directly too. Only enforced once detection has actually answered - refusing
    # work because nothing has been measured yet would be its own bug.
    if hw_required_for(target_format) and hw_known_unusable(settings):
        return jsonify(
            {
                "error": (
                    f"Converting to {target_format.upper()} means re-encoding the video, and no "
                    "hardware encoder was detected on this machine. Convert to MKV instead - that "
                    "copies the existing streams and needs no encoder - or enable a GPU encoder in "
                    "Settings \u2192 Hardware Acceleration."
                )
            }
        ), 400

    downloads = get_downloads_dir(settings)
    ffprobe = _ffprobe_path(_binary_path(settings["ffmpeg_path"]))

    # --- bitrate: never aim above what the source actually carries -----------
    # Re-encoding a 128 kbps file at 320 kbps only inflates the size; the quality
    # is already gone. So the source bitrate caps the target unless the user asked
    # for something lower. Lossless targets (wav/flac) take no bitrate at all.
    source_bits = _file_audio_bitrate(filepath, ffprobe)
    source_kbps = max(1, round(source_bits / 1000)) if source_bits else None

    requested_kbps = None
    if target_bitrate not in (None, "", 0, "0"):
        try:
            requested_kbps = int(target_bitrate)
        except (TypeError, ValueError):
            requested_kbps = None

    is_audio_target = target_format in AUDIO_TARGETS
    if target_format in LOSSLESS_TARGETS:
        effective_kbps = None
    else:
        fallback = (
            DEFAULT_AUDIO_KBPS.get(target_format) if is_audio_target else DEFAULT_VIDEO_AUDIO_KBPS
        )
        effective_kbps = requested_kbps or fallback
        if source_kbps:
            effective_kbps = min(effective_kbps, source_kbps)

    # --- remux when the container allows it --------------------------------
    # MKV needs a different job, not a slower one: copying the packets keeps the
    # video bit-identical and finishes in milliseconds. A bitrate request cannot
    # apply to a copy, so it is dropped rather than silently ignored.
    remux = target_format in REMUX_TARGETS and not is_audio_target
    if remux:
        effective_kbps = None
        audio_args = []

    # --- name: Title.ext, no "_converted" ----------------------------------
    out_filepath = _resolve_output_path(downloads, filepath.stem, out_ext, effective_kbps)
    out_filename = out_filepath.name
    if out_filepath == filepath:
        return jsonify({"error": f"{filename} is already {target_format.upper()}"}), 400

    # ``-y`` is safe only because _resolve_output_path() picked a name that does
    # not exist yet.
    ffmpeg_bin = _binary_path(settings["ffmpeg_path"])
    head = [ffmpeg_bin, "-y"]
    audio_args = ["-b:a", f"{effective_kbps}k"] if effective_kbps else []

    # GPU offload concerns the video stream. An audio target has no video to hand
    # over — and no GPU audio encoder exists to hand it to — so it always runs on
    # the CPU.
    plan = None if is_audio_target else hw_video_encode_plan(settings, target_format)
    # The CPU encode a failed GPU attempt falls back to must match the container
    # too, so both are built from the same per-target recipe.
    cpu_video = WEBM_VIDEO_CODEC_ARGS if target_format == "webm" else CPU_VIDEO_CODEC_ARGS
    cpu_audio = CONTAINER_AUDIO_CODECS.get(target_format, "aac")

    def video_command(pre: list[str], filters: list[str], codec: list[str]) -> list[str]:
        return (
            head
            + pre
            + ["-i", str(filepath)]
            + filters
            + codec
            + ["-c:a", cpu_audio, *audio_args, str(out_filepath)]
        )

    if is_audio_target:
        cmd = head + [
            "-i",
            str(filepath),
            "-vn",
            "-c:a",
            AUDIO_CODECS[target_format],
            *audio_args,
            str(out_filepath),
        ]
        fallback_cmd = None
        encoder_label = f"{AUDIO_CODECS[target_format]} (CPU)"
    elif remux:
        # -map 0 keeps every stream, including subtitle tracks - the usual reason
        # someone wants an MKV in the first place.
        cmd = head + ["-i", str(filepath), "-map", "0", "-c", "copy", str(out_filepath)]
        # Some streams genuinely cannot live in Matroska (or the source is odd),
        # so fall back to the encode path rather than failing the job.
        fallback_cmd = (
            plan
            and video_command(
                plan["pre_input"], plan["filters"], ["-c:v", plan["encoder"], *plan["codec_args"]]
            )
            or video_command([], [], cpu_video)
        )
        encoder_label = "stream copy (remux)"
    elif plan:
        cmd = video_command(
            plan["pre_input"], plan["filters"], ["-c:v", plan["encoder"], *plan["codec_args"]]
        )
        # A GPU encoder can still fail on real work: session limits, an unsupported
        # source resolution, another process holding the device. Repeating the job
        # on the CPU costs nothing but time and still delivers the file.
        fallback_cmd = video_command([], [], cpu_video)
        encoder_label = f"{plan['encoder']} ({plan['label']})"
    else:
        cmd = video_command([], [], cpu_video)
        fallback_cmd = None
        encoder_label = f"{cpu_video[1]} (CPU)"

    # Start conversion in background thread
    _prune_jobs()
    job_id = str(uuid.uuid4())[:8]
    app.job_tracker[job_id] = {
        "job_id": job_id,
        "url": f"convert:{filename}",
        "source_file": filename,
        "status": "pending",
        "progress": 0,
        "log": "",
        "message": "",
        "is_convert": True,
        "output_file": out_filename,
        "target_bitrate_kbps": effective_kbps,
        "source_bitrate_kbps": source_kbps,
        "encoder": encoder_label,
        # A remux never touches an encoder, so claiming hardware acceleration for it
        # would be true of the plan but false of the job.
        "hw_accel": bool(plan) and not remux,
        "mode": "remux" if remux else ("audio" if is_audio_target else "re-encode"),
    }

    def run_conversion(job_id, cmd, fallback):
        def stream(command, note=None, slot="primary"):
            """Run one ffmpeg command, streaming its output into the job log.

            The handle is published in ``app.job_processes`` before the first read so a
            Stop can reach a process that is already encoding, and cleared when it exits
            so finished jobs do not accumulate dead handles.
            """
            proc = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
            )
            app.job_processes.setdefault(job_id, {})[slot] = proc

            log_lines = [note] if note else []
            try:
                while True:
                    line = proc.stdout.readline()
                    if not line and proc.poll() is not None:
                        break
                    # A Stop terminated the process above; abandon the read loop instead of
                    # letting this thread report a normal completion for an aborted job.
                    if app.job_tracker.get(job_id, {}).get("cancel_requested"):
                        _terminate_process(proc)
                        break
                    if line:
                        stripped = line.strip()
                        log_lines.append(stripped)
                        # Extract progress from ffmpeg
                        pct = _parse_percent(stripped)
                        if pct is not None:
                            app.job_tracker[job_id]["progress"] = min(pct, 99)
                        app.job_tracker[job_id]["log"] = "\n".join(log_lines[-500:])
            finally:
                handles = app.job_processes.get(job_id) or {}
                handles.pop(slot, None)
                if not handles:
                    app.job_processes.pop(job_id, None)

            proc.wait()
            return proc.returncode

        try:
            # A Stop can land before this thread even starts (the job was still "pending"
            # with no process to kill). Without this the thread would overwrite
            # status="cancelled" with "running" and encode anyway.
            if app.job_tracker[job_id].get("cancel_requested"):
                log.info(
                    "job %s: conversion never started \u2014 stopped while still queued (%s)",
                    job_id,
                    _convert_label(app.job_tracker[job_id]),
                )
                return
            app.job_tracker[job_id]["status"] = "running"
            returncode = stream(cmd)

            if app.job_tracker[job_id].get("cancel_requested"):
                # /api/cancel already terminated the process, deleted the partial output
                # and set status/message. Nothing here may overwrite that verdict.
                log.info("job %s: conversion stopped before it could finish", job_id)
                return

            if returncode != 0 and fallback:
                # A failed attempt (a GPU encoder that cannot open its device) leaves a
                # 0-byte output behind, which used to make the retry condition false.
                # _resolve_output_path() chose a name that did not exist, so whatever is
                # there now is this job's own leftover and is safe to clear.
                try:
                    out_filepath.unlink()
                except OSError:
                    pass
                # A Stop during the first attempt must not be answered by starting a
                # second encode the user just asked to stop.
                if app.job_tracker[job_id].get("cancel_requested"):
                    log.info("job %s: CPU retry skipped \u2014 the job was stopped", job_id)
                    return
                # Either the GPU refused this file or the streams could not be
                # copied into the container. Say so, then finish the job with a
                # plain encode; both cost time but neither loses the file.
                log.warning(
                    "job %s: %s refused this file (exit %s); retrying with %s",
                    job_id,
                    encoder_label,
                    returncode,
                    cpu_video[1],
                )
                app.job_tracker[job_id]["encoder"] = f"{encoder_label} → {cpu_video[1]} (CPU)"
                returncode = stream(
                    fallback,
                    note=(
                        f"[portal] {encoder_label} failed on this file "
                        f"(exit {returncode}); retrying with {cpu_video[1]} on the CPU"
                    ),
                )

            if app.job_tracker[job_id].get("cancel_requested"):
                log.info("job %s: conversion stopped before it could finish", job_id)
                return

            app.job_tracker[job_id]["progress"] = 100

            if returncode == 0:
                app.job_tracker[job_id]["status"] = "completed"
                app.job_tracker[job_id]["message"] = f"Converted to {out_filename}"
                log.info(
                    "job %s: converted %s to %s (%s) using %s",
                    job_id,
                    filename,
                    out_filename,
                    target_format.upper(),
                    app.job_tracker[job_id].get("encoder"),
                )
            else:
                app.job_tracker[job_id]["status"] = "failed"
                app.job_tracker[job_id]["message"] = f"Exit code {returncode}"
                # Do not leave a truncated/empty file in the Videos list.
                try:
                    if out_filepath.exists():
                        out_filepath.unlink()
                except OSError:
                    pass
                tail = " | ".join(app.job_tracker[job_id].get("log", "").splitlines()[-3:])
                log.warning(
                    "job %s: conversion failed (exit %s) %s", job_id, returncode, tail[:300]
                )

        except Exception as e:
            app.job_tracker[job_id]["status"] = "failed"
            app.job_tracker[job_id]["message"] = str(e)
            log.exception("job %s: conversion crashed", job_id)

    log.info(
        "job %s: conversion queued - %s -> %s using %s",
        job_id,
        filename,
        out_filename,
        encoder_label,
    )
    log.debug("job %s: command %s", job_id, " ".join(cmd))
    t = threading.Thread(target=run_conversion, args=(job_id, cmd, fallback_cmd), daemon=True)
    t.start()

    return jsonify(
        {
            "job_id": job_id,
            "output_file": out_filename,
            "target_bitrate_kbps": effective_kbps,
            "source_bitrate_kbps": source_kbps,
            "encoder": encoder_label,
            "hw_accel": bool(plan) and not remux,
            "mode": "remux" if remux else ("audio" if is_audio_target else "re-encode"),
            "capped": bool(source_kbps and requested_kbps and source_kbps < requested_kbps),
        }
    )


@app.route("/api/hardware")
def api_hardware():
    """GPU / hardware-encoding capability of the machine running the app.

    Detection runs test encodes, so it happens once in a background thread and
    the caller polls: status is "probing" until the results are in.

    ``?probe=0`` reads whatever is already known without starting anything. The
    Videos page needs to know whether MP4/WebM conversion is viable, and opening a
    file list must not spawn encoder tests in the background.
    """
    refresh = request.args.get("refresh", "").lower() in ("1", "true", "yes", "on")
    probing = request.args.get("probe", "1").lower() not in ("0", "false", "no", "off")
    return jsonify(hardware_report(refresh=refresh, start=probing))


@app.route("/api/clear-jobs", methods=["POST"])
def api_clear_jobs():
    # Finished jobs only: wiping a queued or running download out of the tracker would
    # leave its worker writing to a job nobody can see.
    for job_id, job in list(app.job_tracker.items()):
        if job.get("status") not in JOB_ACTIVE_STATES:
            app.job_tracker.pop(job_id, None)
    return jsonify({"ok": True})


@app.route("/api/version")
def api_version():
    """Return the current package version."""
    return jsonify(
        {
            "version": yt_dlp_portal.__version__,
            "name": PROJECT_NAME,
            "title": PROJECT_TITLE,
            "repo_url": REPO_URL,
        }
    )


STARTED_AT = datetime.now().isoformat(timespec="seconds")


def _asset_stamp(rel: str) -> str:
    """Modified time of a shipped asset, so 'am I running the build I installed?'
    is answerable from another machine without opening a debugger."""
    try:
        target = PACKAGE_DIR.joinpath(*rel.split("/"))
        return datetime.fromtimestamp(float(target.stat().st_mtime)).isoformat(timespec="seconds")
    except (OSError, ValueError):
        return "unavailable"


@app.route("/api/diag")
def api_diag():
    """The remote diagnostic: build, resolved paths, `.env` discovery, bind state,
    storage, asset stamps, logging and hardware state.

    This is the whole answer to "am I running what I installed?" and "did it find its
    settings?" from another machine - nothing else has to be shipped to report them.
    """
    downloads = get_downloads_dir()
    return jsonify(
        {
            "version": yt_dlp_portal.__version__,
            "name": PROJECT_NAME,
            "repo_url": REPO_URL,
            "pid": os.getpid(),
            "started_at": STARTED_AT,
            "python": platform.python_version(),
            "executable": sys.executable,
            "os": platform.system(),
            "os_release": platform.release(),
            "machine": platform.machine(),
            "package_dir": str(PACKAGE_DIR),
            "project_root": str(_project_root),
            "env_file": str(ENV_PATH),
            "env_found": ENV_PATH.is_file(),
            "env_example_found": ENV_PATH.with_name(".env.example").is_file(),
            "stray_env_txt": ENV_PATH.with_name(ENV_PATH.name + ".txt").exists(),
            "downloads": str(downloads),
            "binaries": binary_status(),
            "storage": storage_info(downloads),
            "logging": logging_summary(),
            # Read-only on purpose: a diagnostic endpoint must not start test encodes.
            "hardware": hardware_report(start=False),
            "network": network_summary(),
            "assets": {
                "index_html": _asset_stamp("templates/index.html"),
                "app_js": _asset_stamp("static/js/app.js"),
                "style_css": _asset_stamp("static/css/style.css"),
                "favicon_svg": _asset_stamp("static/img/favicon.svg"),
            },
            "modules": {
                "flask": getattr(__import__("flask"), "__version__", None),
                "werkzeug": getattr(__import__("werkzeug"), "__version__", None),
            },
        }
    )


@app.route("/api/storage")
def api_storage():
    """Downloads location plus total/free space of the drive holding it."""
    return jsonify(storage_info())


def network_summary() -> dict:
    """What the app is bound to right now, and the URLs that should work."""
    env = _read_env()
    host, port = _host_port(env)
    urls = [f"http://127.0.0.1:{port}", f"http://localhost:{port}"]
    for ip in _lan_addresses():
        urls.append(f"http://{ip}:{port}")
    return {
        "configured_host": host,
        "configured_port": port,
        # Binding to one interface means 127.0.0.1 stops answering; saying so
        # here saves a confusing debugging session.
        "bound_to_one_interface": host not in ("0.0.0.0", "::"),
        "urls_to_try": sorted(set(urls)),
        "lan_addresses": _lan_addresses(),
    }


@app.route("/api/network")
def api_network():
    return jsonify(network_summary())


@app.route("/api/about")
def api_about():
    """Everything the About page shows: identity, tool status, hardware encoding,
    runtime, modules and storage.

    The hardware half is read-only (`start=False`): opening About must never be what
    spawns a round of test encodes. Since 0.6.4 the page carries no control that could ask
    for one either - it says "not tested yet" and points at Settings -> Re-detect, which is
    the only client allowed to request a fresh probe.
    """

    def module_version(dist_name: str, fallback=None) -> str | None:
        try:
            from importlib.metadata import version as _version

            return _version(dist_name)
        except Exception:
            return fallback

    try:
        import flask as _flask

        flask_version = getattr(_flask, "__version__", None) or module_version("flask")
    except Exception:
        flask_version = module_version("flask")

    downloads = get_downloads_dir()
    settings = get_settings()
    return jsonify(
        {
            "name": PROJECT_NAME,
            "title": PROJECT_TITLE,
            "version": yt_dlp_portal.__version__,
            "repo_url": REPO_URL,
            "license": LICENSE,
            "python": platform.python_version(),
            "modules": {
                "flask": flask_version,
                "python-dotenv": module_version("python-dotenv"),
                "werkzeug": module_version("werkzeug"),
                "yt-dlp": "external binary",
            },
            "system": {
                "os": platform.system(),
                "release": platform.release(),
                "machine": platform.machine(),
            },
            "paths": {
                "project_root": str(_project_root),
                "downloads": str(downloads),
                "env_file": str(ENV_PATH),
            },
            "binaries": binary_status(settings),
            # Read-only: About reports what detection already knows, never probes.
            "hardware": hardware_report(settings, start=False),
            "storage": storage_info(downloads),
            "logging": logging_summary(),
            "min_node_version": ".".join(str(part) for part in MIN_NODE_VERSION),
            "network": network_summary(),
            "env_file_found": ENV_PATH.is_file(),
            "generated_at": datetime.now().isoformat(timespec="seconds"),
        }
    )


def _parse_log_file(path: Path) -> list[dict]:
    """Read the tail of a log file back into entries (continuation lines such as
    tracebacks are folded into the entry above them)."""
    size = path.stat().st_size
    with open(path, "rb") as fh:
        if size > LOG_TAIL_BYTES:
            fh.seek(size - LOG_TAIL_BYTES)
            fh.readline()  # the first line is probably cut in half
        text = fh.read().decode("utf-8", errors="replace")
    entries: list[dict] = []
    for line in text.splitlines():
        m = _LOG_LINE_RE.match(line)
        if m:
            entries.append(
                {
                    "seq": len(entries) + 1,
                    "time": m.group(1),
                    "level": m.group(2).lower(),
                    "logger": m.group(3),
                    "message": m.group(4),
                }
            )
        elif entries:
            entries[-1]["message"] += "\n" + line
    return entries


@app.route("/api/logs")
def api_logs():
    """Recent log lines for the Logs page.

    ?source=memory (default): this run, from the in-memory buffer - works even with
    file logging off.  ?source=file[&file=portal.log.1]: the log file on disk, which
    also holds earlier runs.  Filters: ?level=info (that level and above), ?q=text,
    ?limit=N (newest N matches, shown oldest first).
    """
    source = request.args.get("source", "memory")
    if source not in ("memory", "file"):
        return jsonify({"error": "source must be 'memory' or 'file'"}), 400
    level = request.args.get("level", "debug").lower()
    if level not in LOG_LEVEL_NUMBERS:
        return jsonify({"error": "unknown level"}), 400
    minimum = LOG_LEVEL_NUMBERS[level]
    show_requests = request.args.get("requests", "").lower() in ("1", "true", "yes")
    needle = request.args.get("q", "").strip().lower()
    try:
        limit = int(request.args.get("limit", LOG_VIEW_DEFAULT_LINES))
    except ValueError:
        return jsonify({"error": "limit must be a number"}), 400
    limit = min(max(limit, 1), LOG_VIEW_MAX_LINES)

    ensure_logging()
    summary = logging_summary()
    file_name = LOG_FILE_NAME
    note = ""
    entries: list[dict] = []

    if source == "memory":
        entries = _LOG_BUFFER.snapshot()
    else:
        file_name = request.args.get("file", LOG_FILE_NAME)
        # Only names that really sit in the log folder are accepted - never a path.
        if file_name != LOG_FILE_NAME and file_name not in summary["files"]:
            return jsonify({"error": "unknown log file"}), 400
        target = Path(summary["dir"] or "") / file_name
        try:
            if target.is_file():
                entries = _parse_log_file(target)
            elif not summary["enabled"]:
                note = "File logging is off. Enable it under Settings > Logging (needs a restart)."
            else:
                note = "No log file yet - nothing has been written."
        except OSError as exc:
            note = f"Could not read {file_name}: {exc}"

    # The log file also holds one line per HTTP request; leave those out unless asked.
    requests_hidden = 0
    if not show_requests:
        before = len(entries)
        entries = [e for e in entries if e["logger"] != HTTP_LOGGER_NAME]
        requests_hidden = before - len(entries)
    entries = [e for e in entries if LOG_LEVEL_NUMBERS.get(e["level"], 0) >= minimum]
    if needle:
        entries = [
            e for e in entries if needle in e["message"].lower() or needle in e["logger"].lower()
        ]
    matched = len(entries)
    return jsonify(
        {
            "source": source,
            "file": file_name if source == "file" else None,
            "entries": entries[-limit:],
            "matched": matched,
            "returned": min(matched, limit),
            "requests_hidden": requests_hidden,
            "buffer_capacity": LOG_BUFFER_SIZE,
            "level_setting": summary["level"],
            "file_logging_enabled": summary["enabled"],
            "files": summary["files"],
            "note": note,
        }
    )


@app.route("/api/play", methods=["POST"])
def api_play():
    """Get direct video URL for in-browser playback."""
    data = _json_body()
    raw_url = str(data.get("url") or "").strip()
    if not raw_url:
        return jsonify({"error": "URL is required"}), 400
    if _bad_url(raw_url):
        return jsonify({"error": "Invalid URL"}), 400

    settings = get_settings()
    missing = _missing_binary_error(
        "yt-dlp", settings["yt_dlp_path"], _binary_path(settings["yt_dlp_path"])
    )
    if missing:
        return jsonify(missing), 400

    url = scrub_url(raw_url, settings["ignore_url_parameters"])
    cmd = [
        _binary_path(settings["yt_dlp_path"]),
        "--print",
        "url",
        *js_runtime_args(settings),
        "--no-playlist",
        "--",
        url,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if proc.returncode == 0 and proc.stdout.strip():
            video_url = proc.stdout.strip().split("\n")[0]
            return jsonify({"url": video_url})
        err = proc.stderr.strip() or "Could not extract video URL"
        return jsonify({"error": err}), 400
    except subprocess.TimeoutExpired:
        return jsonify({"error": "Request timed out"}), 504
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _list_windows_drives() -> list[dict]:
    """Return available drive letters on Windows (A:\\ through Z:\\).

    Only mapped/prepared letters pass ``is_dir()``, so absent and network drives
    are filtered out. Wrapped broadly because removable drives can raise errors
    other than OSError while being probed.
    """
    import string

    drives = []
    for letter in string.ascii_uppercase:
        candidate = f"{letter}:\\"
        try:
            if Path(candidate).is_dir():
                drives.append({"name": candidate, "is_dir": True, "path": candidate})
        except OSError:
            continue
        except Exception:
            # e.g. a removable/network drive that errors while probing.
            continue
    return drives


def _parent_of(directory: Path) -> str | None:
    """Parent path string, or None when already at a filesystem/drive root."""
    try:
        parent = directory.parent
    except Exception:
        return None
    p = str(parent)
    # Unchanged parent means we are at a root (e.g. "C:\\" -> "C:\\", "/" -> "/")
    if p == str(directory):
        return None
    return p


def _is_executable(path: Path) -> bool:
    """Heuristic: does this file look runnable on the current OS?

    Windows has no executable permission bit, so extension is the only signal;
    a plain .txt/.log there must not be offered as a binary. On POSIX the mode
    bit is authoritative and extensions are ignored.
    """
    name = path.name.lower()
    if os.name == "nt":
        return name.endswith((".exe", ".cmd", ".bat", ".com"))
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


@app.route("/api/browse-directory")
def api_browse_directory():
    """List a directory on the host running the app.

    Cross-platform: on Windows an empty path returns the drive list, on
    POSIX it returns the filesystem root. ``executables_only`` filters the
    file column to runnable binaries, which is what the Settings page needs.
    """
    raw_path = request.args.get("path", "")
    executables_only = request.args.get("executables_only", "").lower() in ("1", "true", "yes")

    # Reject obviously hostile input before touching the filesystem.
    if "\x00" in raw_path:
        return jsonify({"error": "Invalid path"}), 400

    is_windows = platform.system() == "Windows"

    # No path supplied -> show top level (drives on Windows, / elsewhere).
    if raw_path.strip() == "":
        if is_windows:
            return jsonify(
                {
                    "current": "",
                    "parent": None,
                    "at_root": True,
                    "directories": _list_windows_drives(),
                    "files": [],
                }
            )
        raw_path = "/"

    try:
        target = Path(raw_path).expanduser().resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        return jsonify({"error": f"Cannot resolve path: {exc}"}), 400

    if not target.exists():
        return jsonify({"error": f"Not found: {target}"}), 404
    if not target.is_dir():
        return jsonify({"error": f"Not a directory: {target}"}), 400

    directories: list[dict] = []
    files: list[dict] = []

    try:
        entries = sorted(target.iterdir(), key=lambda p: p.name.lower())
    except PermissionError:
        return jsonify({"error": f"Permission denied: {target}"}), 403
    except OSError as exc:
        return jsonify({"error": str(exc)}), 500

    for entry in entries:
        # Individual unreadable entries are skipped rather than failing the
        # whole listing (common with system/junction paths on Windows).
        try:
            if entry.is_dir():
                # Report reparse points / hidden dirs but keep them navigable.
                directories.append({"name": entry.name, "is_dir": True, "path": str(entry)})
                continue

            if not entry.is_file():
                continue
            if executables_only and not _is_executable(entry):
                continue

            try:
                size = entry.stat().st_size
            except OSError:
                size = 0
            files.append({"name": entry.name, "is_dir": False, "path": str(entry), "size": size})
        except (OSError, PermissionError):
            continue

    return jsonify(
        {
            "current": str(target),
            "parent": _parent_of(target),
            "at_root": _parent_of(target) is None,
            "directories": directories,
            "files": files,
        }
    )


@app.route("/api/updates")
def api_updates():
    """Check local versions of yt-dlp, ffmpeg, nodejs, and this project's latest version.

    API-only since 0.6.4: the Binaries page that used to render this was removed, and the
    same verdicts now reach the browser through /api/about's `binaries` key. Kept because
    it is also the only endpoint that reports each setting's *resolved* path plus the
    upstream "latest" versions.
    """
    result = {
        "yt_dlp_portal": {"local": None, "latest": None, "up_to_date": False},
        "yt_dlp": {"local": None, "latest": None, "up_to_date": False, "path": None},
        "ffmpeg": {"local": None, "latest": None, "up_to_date": False, "path": None},
        "nodejs": {
            "local": None,
            "latest": None,
            "up_to_date": False,
            "found": False,
            "meets_minimum": False,
            "min_version": None,
            "path": None,
        },
    }

    # --- Local yt-dlp-portal version ---
    result["yt_dlp_portal"]["local"] = yt_dlp_portal.__version__

    # --- Latest yt-dlp-portal version from GitHub ---
    try:
        repo_slug = REPO_URL.split("github.com/")[-1].strip("/")
        releases_url = f"https://api.github.com/repos/{repo_slug}/releases/latest"
        req = urllib.request.Request(
            releases_url, headers={"Accept": "application/vnd.github.v3+json"}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
            result["yt_dlp_portal"]["latest"] = data.get("tag_name", "v0.0.0").lstrip("v")
            result["yt_dlp_portal"]["up_to_date"] = (
                result["yt_dlp_portal"]["local"] == result["yt_dlp_portal"]["latest"]
            )
    except Exception:
        result["yt_dlp_portal"]["latest"] = None
        result["yt_dlp_portal"]["up_to_date"] = False

    # --- Local yt-dlp version ---
    settings = get_settings()
    # Show the resolved location, not just the raw setting, so a bad relative path
    # is obvious wherever these rows are read.
    result["yt_dlp"]["path"] = settings["yt_dlp_path"]
    result["yt_dlp"]["resolved"] = _binary_path(settings["yt_dlp_path"])
    result["ffmpeg"]["path"] = settings["ffmpeg_path"]
    result["ffmpeg"]["resolved"] = _binary_path(settings["ffmpeg_path"])
    try:
        proc = subprocess.run(
            [_binary_path(settings["yt_dlp_path"]), "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0:
            result["yt_dlp"]["local"] = proc.stdout.strip()
    except Exception:
        result["yt_dlp"]["local"] = None

    # --- Local ffmpeg version ---
    try:
        proc = subprocess.run(
            [_binary_path(settings["ffmpeg_path"]), "-version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0:
            first_line = proc.stdout.splitlines()[0] if proc.stdout else ""
            # Extract version number like "7.1.5" from "ffmpeg version 7.1.5..."
            m = re.search(r"(?:version)?\s*([\d]+\.?[\d]*\.?[\d]*)", first_line, re.IGNORECASE)
            result["ffmpeg"]["local"] = m.group(1) if m else first_line.strip()
    except Exception:
        result["ffmpeg"]["local"] = None

    # --- Local nodejs version (yt-dlp needs >= 22.0.0 for YouTube) ---
    node = detect_node_runtime(settings)
    result["nodejs"]["local"] = node["version"]
    # Show the configured path (what Settings displays) plus what we actually used.
    result["nodejs"]["path"] = node.get("configured") or node["path"]
    result["nodejs"]["resolved"] = node.get("resolved")
    result["nodejs"]["found"] = node["found"]
    result["nodejs"]["meets_minimum"] = node["meets_minimum"]
    result["nodejs"]["min_version"] = ".".join(str(part) for part in MIN_NODE_VERSION)
    if node["found"] and not node["meets_minimum"]:
        result["nodejs"]["warning"] = (
            f"Node.js {node['version']} is older than the required "
            f"{result['nodejs']['min_version']}; YouTube extraction may fail"
        )
    elif node["found"] and node.get("fallback_used"):
        # The configured path was unusable but something else worked - say so, or
        # About looks green while Settings is still wrong.
        result["nodejs"]["warning"] = (
            f"Configured Node.js path {node['configured']!r} was not found; "
            f"using {node['resolved']} instead. Update it on the Settings page."
        )

    return jsonify(result)


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------
def main():
    """CLI entry point."""
    # README documents `yt-dlp-portal --version`; honour it without starting Flask.
    if "--version" in sys.argv[1:] or "-V" in sys.argv[1:]:
        print(f"{PROJECT_NAME} {yt_dlp_portal.__version__}")
        return
    # Read host/port from the .env file (same live-read path as the Settings page),
    # falling back to real environment variables and then the defaults.
    env = _read_env()
    # Same parser the Settings page reads through, so what you see is what binds.
    host, port = _host_port(env)

    # Relative binary paths (bin/yt-dlp, bin/ffmpeg) are resolved by the OS against
    # the working directory. Anchoring it to the project root makes them work no
    # matter how the app is started: CLI, `python -m`, or a systemd unit.
    try:
        os.chdir(_project_root)
    except OSError:
        pass

    # Set up before anything else so the startup lines below land in the file too,
    # and after the chdir because LOG_DIR may be relative to the project root.
    state = setup_logging(force=True)
    try:
        recover_stashed_downloads()
    except Exception:
        log.exception("could not check for interrupted re-downloads")

    # Diagnose the classic "my settings are ignored" cases before printing the
    # banner: wrong/missing .env file. On Windows, Notepad happily saves ".txt".
    if not ENV_PATH.exists():
        print(f"WARNING: no .env at {ENV_PATH}")
        log.warning("no settings file at %s; starting on built-in defaults", ENV_PATH)
        stray = ENV_PATH.with_name(ENV_PATH.name + ".txt")
        if stray.exists():
            print(f"         found {stray.name} instead - rename it to {ENV_PATH.name}")
        example = ENV_PATH.with_name(".env.example")
        if example.exists():
            print(
                f"         copy {example.name} to {ENV_PATH.name}; editing "
                f"{example.name} has no effect"
            )
        print("         starting with built-in defaults (HOST=127.0.0.1, PORT=5000)")

    # Show binding info based on host
    if host == "127.0.0.1":
        access_msg = "Local access only (localhost)"
    elif host in ("0.0.0.0", "::"):
        access_msg = "Network access enabled (all interfaces)"
    else:
        access_msg = f"Bound to {host} only - http://127.0.0.1:{port} will NOT answer"

    print(f"Starting {PROJECT_TITLE} on http://{host}:{port}")
    print(f"Access: {access_msg}")
    if host in ("0.0.0.0", "::"):
        for ip in _lan_addresses():
            print(f"  From another device: http://{ip}:{port}")
        print(f"  On this machine:     http://127.0.0.1:{port}")
    print(f"Settings file: {ENV_PATH}")
    print(
        f"Log file:      {state['file']} (level={state['level_name']}, "
        f"{state['max_mb']} MB x {state['backup_count'] + 1})"
    )

    log.info(
        "%s v%s starting (python %s, %s %s)",
        PROJECT_TITLE,
        yt_dlp_portal.__version__,
        platform.python_version(),
        platform.system(),
        platform.release(),
    )
    log.info(
        "project root=%s settings=%s logging=%s level=%s",
        _project_root,
        ENV_PATH,
        state["dir"],
        state["level_name"],
    )
    log.info("listening on http://%s:%d (%s)", host, port, access_msg)
    if not state["file_active"]:
        log.warning("file logging unavailable; output is console-only")
    if state["level_name"] == "debug":
        # Debug keeps full command lines and pasted URLs, which is the point of it
        # and also the reason to say so out loud in the file itself.
        log.info("debug level: logs will contain full URLs and command lines")

    try:
        app.run(host=host, port=port, debug=False)
        log.info("http server stopped")
    except Exception:
        log.exception("http server crashed")
        raise


if __name__ == "__main__":
    main()

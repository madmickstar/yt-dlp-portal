#!/usr/bin/env python3
"""File logging: rotating files under logs/, level chosen in .env.

Run:  python tests/test_logging.py

Checks the things that only matter at 3am on a machine nobody is sitting at: that a
log file exists where the docs say, that it stops growing at the configured size
instead of eating the disk, that an INFO log records what happened without recording
the user's URLs and command lines, and that a crash leaves a traceback somewhere
someone can read.
"""

import logging
import os
import subprocess
import sys
import time
from pathlib import Path

from _common import FOREIGN_CWD, ROOT, Results, load_app, posix_only, scratch_dir, seed_env

os.chdir(FOREIGN_CWD)
app = load_app()
r = Results()

# Importing must configure nothing on disk. The version flag is the cleanest proof:
# it loads the module, prints, and exits without ever serving a request.
r.check(
    "importing the app creates no log file or directory",
    not (ROOT / "logs").exists() or bool(app.LOGGING_STATE),
    str(sorted(p.name for p in (ROOT / "logs").iterdir()))
    if (ROOT / "logs").exists()
    else "absent",
)
# Run the CLI in a directory of its own and let that process report whether a logs
# folder appeared where it ran - checking from here would look in the wrong place.
probe_dir = scratch_dir()
version_run = subprocess.run(
    [
        sys.executable,
        "-c",
        "import sys, os; sys.path.insert(0, r'" + str(ROOT / "src") + "');"
        "os.environ.pop('LOG_DIR', None); os.environ.pop('LOG_LEVEL', None);"
        "sys.argv = ['yt-dlp-portal', '--version'];"
        "from yt_dlp_portal.app import main; main();"
        "print('LOGDIR_CREATED=' + str(os.path.isdir('logs')))",
    ],
    cwd=str(probe_dir),
    capture_output=True,
    text=True,
    timeout=120,
    env={k: v for k, v in os.environ.items() if not k.startswith("LOG_")},
)
r.check(
    "`--version` still reports the version",
    "0." in version_run.stdout,
    version_run.stdout.strip().splitlines()[:1],
)
r.check(
    "and does not configure logging while doing so",
    version_run.returncode == 0 and "LOGDIR_CREATED=False" in version_run.stdout,
    version_run.stdout.strip()[-60:],
)
r.check(
    "nothing was written into that directory either",
    not list(probe_dir.iterdir()),
    str(sorted(p.name for p in probe_dir.iterdir())),
)

# Real use does configure it, into the temp directory _common chose.
state = app.ensure_logging()
r.check(
    "first actual use sets logging up",
    bool(state.get("file")) and state["level_name"] in ("info", "debug", "warning"),
    str(state.get("dir")),
)
r.check("calling it again changes nothing", app.ensure_logging()["file"] == state["file"], "")

_real_env_snapshot = Path(app.ENV_PATH).read_bytes() if Path(app.ENV_PATH).exists() else None

scratch_env = scratch_dir() / ".env"
# Seed like every other suite, so this scratch config carries the same LOG_* lines a
# real one would and cannot fall back to a relative "logs" under the checkout.
seed_env(scratch_env)
for key, value in (
    ("HOST", "127.0.0.1"),
    ("PORT", "5000"),
    ("FFMPEG_PATH", "ffmpeg"),
    ("YT_DLP_PATH", "yt-dlp"),
    ("DOWNLOAD_LOCATION", str(scratch_dir() / "downloads")),
):
    app.set_env_value(scratch_env, key, value)
real_env = app.ENV_PATH
app.ENV_PATH = scratch_env
app.app.config["TESTING"] = True
c = app.app.test_client()

LOG_DIR = Path(os.environ["LOG_DIR"])


def assert_no_repo_logging() -> None:
    """However settings are rearranged below, nothing may land in the checkout."""
    if (ROOT / "logs").exists():
        raise AssertionError(
            f"a test wrote logs into the checkout (dir={app.LOGGING_STATE.get('dir')})"
        )


def read_log() -> str:
    app.log.info("--flush-marker--")
    for h in app.log.handlers:
        h.flush()
    path = Path(app.LOGGING_STATE["file"])
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""


_base_env = None


def reconfigure(level=None, directory=None, max_mb=None, backups=None, enabled=None):
    """Point the logger at fresh settings, then put it back afterwards.

    Written into a throwaway config file rather than the process environment:
    .env values win over environment variables, so setting os.environ here would
    have been silently ignored - which is exactly how one of these checks came to
    pass for the wrong reason.
    """
    global _base_env
    if _base_env is None:
        _base_env = {
            k: v for k, v in app.dotenv_values(scratch_env).items() if k.startswith("LOG_")
        }
    wanted = dict(_base_env)
    wanted["LOG_DIR"] = str(directory) if directory is not None else os.environ["LOG_DIR"]
    wanted["LOGGING_ENABLED"] = (
        ("true" if enabled else "false")
        if enabled is not None
        else _base_env.get("LOGGING_ENABLED", "true")
    )
    if level is not None:
        wanted["LOG_LEVEL"] = level
    if max_mb is not None:
        wanted["LOG_MAX_MB"] = str(max_mb)
    if backups is not None:
        wanted["LOG_BACKUP_COUNT"] = str(backups)

    temp_env = scratch_dir() / ".env"
    temp_env.write_text("".join(f'{k}="{v}"\n' for k, v in wanted.items()), encoding="utf-8")
    saved_path = app.ENV_PATH
    app.ENV_PATH = temp_env
    try:
        return app.setup_logging(force=True)
    finally:
        app.ENV_PATH = saved_path


# ═════════════════════════════ defaults are the requested ones ════════════════
r.check(
    "default rotation is 10 MB per file", app.LOG_MAX_MB_DEFAULT == 10, str(app.LOG_MAX_MB_DEFAULT)
)
r.check(
    "default is five rotated backups",
    app.LOG_BACKUP_COUNT_DEFAULT == 5,
    str(app.LOG_BACKUP_COUNT_DEFAULT),
)
config = app.log_config()
r.check(
    "total footprint is stated, not discovered by filling a disk",
    config["total_cap_mb"] == round(config["max_mb"] * (config["backup_count"] + 1), 1),
    f"{config['total_cap_mb']} MB across {config['backup_count'] + 1} files",
)
r.check(
    "log file name is stable and predictable",
    config["file"].endswith("logs" + os.sep + "portal.log")
    or config["file"].endswith("portal.log"),
    config["file"],
)
r.check(
    "default level is info",
    app.log_config()["level_name"] in ("info", "debug"),
    str(app.log_config()["level_name"]),
)

# ══════════════════════════════ level parsing ═════════════════════════════════
r.check(
    "debug and info both selectable",
    app.LOG_LEVELS["debug"] == logging.DEBUG and app.LOG_LEVELS["info"] == logging.INFO,
)
r.check(
    "warning accepts both spellings",
    app.LOG_LEVELS["warn"] == app.LOG_LEVELS["warning"] == logging.WARNING,
)
for raw, expect in (
    ("DEBUG", logging.DEBUG),
    ("  Info ", logging.INFO),
    ("critical", logging.CRITICAL),
    ("error", logging.ERROR),
):
    cfg_level = app.LOG_LEVELS.get(raw.strip().lower())
    r.check(f"LOG_LEVEL={raw!r} parses", cfg_level == expect, str(cfg_level))

state = reconfigure(level="verbose-nonsense")
r.check(
    "an unknown level falls back to info rather than going silent",
    state["level"] == logging.INFO and state["level_valid"] is False,
    f"{state['level_name']} valid={state['level_valid']}",
)
r.check("and says so in the log", "unknown LOG_LEVEL" in read_log(), "")
reconfigure(level="debug")
r.check("debug takes effect on the live logger", app.log.isEnabledFor(logging.DEBUG) is True)
reconfigure(level="warning")
r.check(
    "warning silences info lines",
    app.log.isEnabledFor(logging.INFO) is False and app.log.isEnabledFor(logging.WARNING) is True,
)
reconfigure(level="info")

# ═════════════════════ file logging is off unless asked for ═════════════
# A checkout should not grow a logs/ directory because something imported the
# package, and a server should not fill a disk because nobody set a flag.
try:
    off = reconfigure(enabled=False)
    r.check(
        "LOGGING_ENABLED=false means no file handler",
        off["file_active"] is False and off["enabled"] is False,
        str(off["file_active"]),
    )
    r.check(
        "and the state says why",
        "LOGGING_ENABLED" in off.get("file_off_reason", ""),
        str(off.get("file_off_reason")),
    )
    r.check(
        "the console keeps working either way",
        any(getattr(h, "name", "") == "portal-console" for h in app.log.handlers),
    )
    r.check("logging still functions with the file off", app.log.isEnabledFor(logging.INFO) is True)
finally:
    reconfigure(enabled=True)

r.check(
    "the shipped default is off",
    app.LOG_ENABLED_DEFAULT is False
    and 'LOGGING_ENABLED="false"' in (ROOT / ".env.example").read_text(encoding="utf-8"),
    str(app.LOG_ENABLED_DEFAULT),
)

assert_no_repo_logging()

settings_back = app.get_settings()
r.check(
    "get_settings exposes the switch",
    "logging_enabled" in settings_back and isinstance(settings_back["logging_enabled"], bool),
    str(settings_back.get("logging_enabled")),
)
c.post("/api/settings", json={"logging_enabled": True, "log_level": "debug", "log_dir": "logs"})
written_env = app.dotenv_values(scratch_env)
r.check(
    "the Settings page can persist all three",
    written_env.get("LOGGING_ENABLED") == "true"
    and written_env.get("LOG_LEVEL") == "debug"
    and written_env.get("LOG_DIR") == "logs",
    str({k: v for k, v in written_env.items() if k.startswith("LOG_")}),
)
r.check(
    "a logging change is reported as needing a restart",
    "logging settings changed" in read_log(),
    "",
)

# ═════════════════════════ size/count clamping ═══════════════════════════════
r.check(
    "junk sizes fall back instead of crashing",
    app._positive_int("ten", 10, 1, 1024) == 10
    and app._positive_int("", 10, 1, 1024) == 10
    and app._positive_int(None, 5, 0, 50) == 5,
)
r.check(
    "zero megabytes cannot be configured (that would disable logging)",
    app._positive_int(0, 10, 1, 1024) == 1,
    str(app._positive_int(0, 10, 1, 1024)),
)
r.check(
    "absurd values are clamped, not honoured",
    app._positive_int(999999, 10, 1, 1024) == 1024 and app._positive_int(-5, 5, 0, 50) == 0,
)

# ══════════════════════════ directory resolution ═════════════════════════════
root_before = app._project_root
r.check(
    "relative LOG_DIR resolves under the project root, not the CWD",
    str(app.get_log_dir({"log_dir": "mylogs"})) == str(root_before / "mylogs"),
    str(app.get_log_dir({"log_dir": "mylogs"})),
)
r.check(
    "absolute LOG_DIR is used as given",
    str(app.get_log_dir({"log_dir": "/somewhere/else"})) == "/somewhere/else"
    or str(app.get_log_dir({"log_dir": "C:/elsewhere"})) == "C:/elsewhere",
    str(app.get_log_dir({"log_dir": "/somewhere/else"})),
)
r.check(
    "~ is expanded",
    "~" not in str(app.get_log_dir({"log_dir": "~/portal-logs"})),
    str(app.get_log_dir({"log_dir": "~/portal-logs"})),
)
r.check(
    "empty LOG_DIR means <root>/logs",
    app.get_log_dir({"log_dir": ""}) == root_before / "logs",
    str(app.get_log_dir({"log_dir": ""})),
)

# An unusable directory must degrade to console logging, not stop the app.
if posix_only(r, "unwritable LOG_DIR is survivable"):
    locked = scratch_dir() / "locked"
    locked.mkdir()
    os.chmod(locked, 0o500)  # r-x: no writes
    try:
        broken = reconfigure(directory=locked / "logs")
        r.check(
            "a refused log directory disables file logging quietly",
            broken["file_active"] is False,
            str(broken["file_active"]),
        )
        r.check(
            "and names the path that refused",
            "could not write" in broken.get("file_off_reason", ""),
            str(broken.get("file_off_reason")),
        )
        r.check(
            "the logger still works on the console alone",
            app.log.isEnabledFor(logging.INFO) is True,
        )
    finally:
        os.chmod(locked, 0o700)
        reconfigure(directory=LOG_DIR)


# ═════════════════════════ handlers are not stacked ═══════════════════════════
def our_handlers():
    return [h for h in app.log.handlers if getattr(h, "name", "").startswith("portal-")]


# Explicit settings everywhere: a bare setup_logging() here would inherit whatever
# ENV_PATH an earlier section left behind, which is how one run quietly pointed the
# file handler at <checkout>/logs.
before = len(our_handlers())
reconfigure()
reconfigure()
r.check(
    "calling setup twice does not duplicate handlers",
    len(our_handlers()) == before,
    f"{before} -> {len(our_handlers())}",
)
reconfigure()
r.check(
    "force replaces rather than adds (memory buffer + console + file)",
    len(our_handlers()) == 3,
    str([getattr(h, "name", "") for h in our_handlers()]),
)
r.check(
    "console output goes to stderr, like werkzeug's",
    any(
        getattr(h, "name", "") == "portal-console" and getattr(h, "stream", None) is sys.stderr
        for h in our_handlers()
    ),
)
r.check(
    "records are not also sent to the root logger (no double printing)",
    app.log.propagate is False,
    str(app.log.propagate),
)

# ═════════════════════════ rotation really rotates ═══════════════════════════
rot_dir = scratch_dir() / "rotate"
handler = app._build_file_handler(rot_dir / "portal.log", 4096, 3)
if handler is None:
    r.check("rotating handler could be created", False, "handler is None")
else:
    r.check(
        "rotating handler honours the configured cap",
        getattr(handler, "maxBytes", None) == 4096 and handler.backupCount == 3,
        f"{handler.maxBytes}/{handler.backupCount}",
    )
    test_logger = logging.getLogger("yt_dlp_portal.rotation_probe")
    test_logger.handlers = [handler]
    test_logger.propagate = False
    test_logger.setLevel(logging.INFO)
    for i in range(400):
        test_logger.info("line %04d %s", i, "x" * 80)
    handler.close()
    files = sorted(p.name for p in rot_dir.glob("portal.log*"))
    r.check(
        "rotation produced numbered backups",
        "portal.log.1" in files and "portal.log.2" in files,
        str(files),
    )
    r.check(
        "rotation stops at backupCount", "portal.log.4" not in files and len(files) <= 4, str(files)
    )
    biggest = max(p.stat().st_size for p in rot_dir.glob("portal.log*"))
    r.check(
        "no single file ran past its cap by more than one record",
        biggest <= 4096 + 200,
        f"{biggest} bytes",
    )

# A plain file where a directory would have to be: fails the same way on every OS
# without depending on permissions or /proc existing.
not_a_dir = scratch_dir() / "regular-file"
not_a_dir.write_text("stop")
r.check(
    "an impossible log path returns no handler rather than raising",
    app._build_file_handler(not_a_dir / "portal.log", 1024, 1) is None,
)

# ═════════════════════════ what actually gets logged ═════════════════════════
reconfigure(level="info")
c.get("/api/version")
lines = read_log()
r.check(
    "requests are recorded with method, route, status and timing",
    "GET /api/version -> 200" in lines and "ms)" in lines,
    [ln for ln in lines.splitlines() if "/api/version" in ln][-1][:80],
)
r.check(
    "INFO does not write the full URL",
    "http://127.0.0.1" not in lines.split("--flush-marker--")[0],
    "",
)

c.get("/static/css/style.css")
at_info = read_log()
r.check(
    "static assets do not add INFO noise",
    not [ln for ln in at_info.splitlines() if "INFO" in ln and "/static/" in ln],
    str([ln for ln in at_info.splitlines() if "static" in ln][-1:])[:120],
)

reconfigure(level="debug")
c.get("/static/css/style.css")
c.get("/api/settings?probe=1")
at_debug = read_log()
r.check("at debug the same requests do appear", "/static/" in at_debug, "")
r.check(
    "and query strings are visible there",
    "probe=1" in at_debug,
    str([ln for ln in at_debug.splitlines() if "probe" in ln][:1]),
)
reconfigure(level="info")

c.get("/api/does-not-exist")
missing = read_log()
r.check(
    "a 404 is recorded as a status, not as a server error",
    "-> 404" in missing and "Traceback" not in missing.split("--flush-marker--")[0],
    str([ln for ln in missing.splitlines() if "404" in ln][-1:]),
)


# Flask refuses new routes after the first request, and the handler needs a live
# exception the way Flask would supply one, so drive it directly inside a request
# context rather than pretending to add an endpoint.
with app.app.test_request_context("/_boom", method="GET"):
    try:
        raise RuntimeError("deliberate failure")
    except RuntimeError as exc:
        handled = app._log_unhandled_error(exc)
crash = read_log()
r.check(
    "an unhandled error logs a traceback",
    "Traceback" in crash and "deliberate failure" in crash,
    "",
)
r.check(
    "and answers in the JSON shape the UI reads",
    isinstance(handled, tuple)
    and handled[1] == 500
    and "internal server error" in handled[0].get_json()["error"],
    str(handled[1]),
)

with app.app.test_request_context("/missing", method="GET"):
    from werkzeug.exceptions import NotFound

    passthrough = app._log_unhandled_error(NotFound())
r.check(
    "a 404 is passed through instead of being logged as an incident",
    isinstance(passthrough, NotFound),
    str(type(passthrough)),
)
r.check(
    "and no traceback was written for it",
    read_log().count("Traceback") == crash.count("Traceback"),
    "",
)


# Jobs: queued, completed, and the GPU-to-CPU retry warning.
class _FakeStdout:
    def __init__(self):
        self._lines = iter(["frame=   12 fps=0.0 q=23 time=00:00:02.00 bitrate=N/A\n"])

    def readline(self):
        return next(self._lines, "")


recorded = []


class Recorder:
    fail_when = None

    def __init__(self, cmd, **kwargs):
        self.cmd = [str(x) for x in cmd]
        self.args = self.cmd
        self.stdout = _FakeStdout()
        self.returncode = (
            1 if (Recorder.fail_when and any(a in self.cmd for a in Recorder.fail_when)) else 0
        )
        if "-y" in self.cmd:
            recorded.append(self.cmd)

    def poll(self):
        return self.returncode

    def wait(self):
        return self.returncode

    def communicate(self, input=None, timeout=None):
        return ("", "")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


dl = app.get_downloads_dir()
(dl / "LoggedSrc.mp4").write_bytes(b"fake input; the subprocess is replaced")
_popen_backup = app.subprocess.Popen
app.subprocess.Popen = Recorder
try:
    # webm, not mkv: MKV is a stream copy and logs no encoder, and mp4 would be
    # rejected outright as "already MP4".
    res = c.post("/api/convert", json={"filename": "LoggedSrc.mp4", "format": "webm"}).get_json()
    job = {}
    deadline = time.time() + 15
    while job.get("status") not in ("completed", "failed") and time.time() < deadline:
        time.sleep(0.2)
        job = c.get(f"/api/job/{res['job_id']}").get_json()
    conversion_log = read_log()
    r.check(
        "a queued conversion names its encoder",
        "conversion queued - LoggedSrc.mp4 -> LoggedSrc.webm" in conversion_log
        and "libvpx-vp9" in conversion_log,
        str([ln for ln in conversion_log.splitlines() if "conversion queued" in ln][-1:])[:1],
    )
    r.check("its completion is recorded too", "converted LoggedSrc.mp4 to LoggedSrc.webm" in conversion_log, "")
    r.check(
        "a remux is reported as a remux, with no encoder claimed",
        c.post("/api/convert", json={"filename": "LoggedSrc.mp4", "format": "mkv"})
        .get_json()
        .get("mode")
        == "remux"
        and "stream copy" in read_log(),
        "",
    )

    # Now make the GPU attempt fail so the fallback writes a WARNING.
    app._HW_CACHE.clear()
    app._HW_CACHE.update(
        {
            "key": app._hardware_cache_key(app.get_settings()),
            "status": "ready",
            "data": {
                "candidates": ["h264_nvenc"],
                "available": ["h264_nvenc"],
                "recipes": {},
                "encoder_args": {"h264_nvenc": ["-preset", "p5"]},
                "results": [
                    {
                        "encoder": "h264_nvenc",
                        "family": "nvenc",
                        "label": "NVIDIA NVENC",
                        "codec": "h264",
                        "usable": True,
                        "reason": "",
                        "args": ["-preset", "p5"],
                        "kind": "ok",
                    }
                ],
                "render_nodes": [],
                "hwaccel_methods": [],
                "tested": 1,
                "pending": 0,
                "advice": [],
                "ffmpeg": "ffmpeg",
                "ffmpeg_resolved": "ffmpeg",
                "ffmpeg_found": True,
                "platform": "TestOS",
                "note": "video only",
            },
            "error": None,
            "checked_at": "now",
        }
    )
    app.set_env_value(scratch_env, "HW_ACCEL_ENABLED", True)
    Recorder.fail_when = ["h264_nvenc"]
    res2 = c.post("/api/convert", json={"filename": "LoggedSrc.mp4", "format": "mp4"}).get_json()
    job2 = {}
    deadline = time.time() + 15
    while job2.get("status") not in ("completed", "failed") and time.time() < deadline:
        time.sleep(0.2)
        job2 = c.get(f"/api/job/{res2['job_id']}").get_json()
    Recorder.fail_when = None
    retry_log = read_log()
    r.check(
        "a GPU refusing a file is logged as a warning before the retry",
        any("refused this file" in ln and "WARNING" in ln for ln in retry_log.splitlines()),
        str([ln for ln in retry_log.splitlines() if "refused" in ln][:1])[:120],
    )
finally:
    app.subprocess.Popen = _popen_backup
    app.set_env_value(scratch_env, "HW_ACCEL_ENABLED", False)
    for leftover in dl.glob("Logged*"):
        leftover.unlink(missing_ok=True)
    restore = dict(app._HW_CACHE)
    app._HW_CACHE.clear()
    app._HW_CACHE.update(
        {"key": None, "status": "idle", "data": None, "error": None, "checked_at": None}
    )

# Settings: key names yes, values no (at INFO).
secret_path = str(scratch_dir() / "Private Bin" / "ffmpeg.exe")
c.post("/api/settings", json={"ffmpeg_path": secret_path})
settings_log = read_log()
r.check(
    "saving settings is recorded",
    "settings saved" in settings_log and "ffmpeg_path" in settings_log,
    str([ln for ln in settings_log.splitlines() if "settings saved" in ln][-1:])[:90],
)
r.check(
    "but the value is not written at INFO",
    secret_path not in settings_log.split("--flush-marker--")[0],
    "",
)
reconfigure(level="debug")
c.post("/api/settings", json={"ffmpeg_path": secret_path})
r.check("at debug the value is available, which is the point of debug", "Private Bin" in read_log())
reconfigure(level="info")

# Host/port changes are worth an explicit reminder in the file.
c.post("/api/settings", json={"host": "0.0.0.0", "port": "5055"})
r.check("a bind change logs that a restart is needed", "restart required" in read_log(), "")

# ═════════════════════════════ .env plumbing ══════════════════════════════════
app.set_env_value(scratch_env, "LOG_LEVEL", "debug")
app.set_env_value(scratch_env, "LOG_DIR", "various/logs")
back = app.get_settings()
r.check(
    "get_settings exposes the logging keys",
    back["log_level"] == "debug" and back["log_dir"] == "various/logs",
    str(back["log_level"]),
)
r.check(
    "values stay double-quoted on disk",
    'LOG_LEVEL="debug"' in scratch_env.read_text(encoding="utf-8"),
    "",
)
r.check(
    "relative LOG_DIR flows through to the resolved directory",
    str(app.get_log_dir(back)).endswith("various/logs"),
    str(app.get_log_dir(back)),
)
c.post("/api/settings", json={"log_level": "info"})
r.check(
    "the settings endpoint can persist LOG_LEVEL",
    app.dotenv_values(scratch_env).get("LOG_LEVEL") == "info",
    str(app.dotenv_values(scratch_env).get("LOG_LEVEL")),
)
# The file wins over the environment, so the fallback needs a config that does not
# mention logging at all - which is also exactly what a fresh checkout looks like.
no_log_env = scratch_dir() / ".envnolog"
no_log_env.write_text('HOST="127.0.0.1"\nPORT="5000"\nFFMPEG_PATH="ffmpeg"\n', encoding="utf-8")
saved_env = dict(os.environ)
saved_path = app.ENV_PATH
try:
    app.ENV_PATH = no_log_env
    os.environ["LOG_LEVEL"] = "warning"
    r.check(
        "the process environment sets the level when .env has none",
        app.log_config()["level_requested"] == "warning",
        str(app.log_config()["level_requested"]),
    )
    os.environ["LOG_DIR"] = str(scratch_dir() / "from-env")
    r.check("and the directory too", app.get_log_dir().name == "from-env", str(app.get_log_dir()))
    del os.environ["LOG_LEVEL"]
    r.check(
        "with neither present, the default is info",
        app.log_config()["level_requested"] == "info" and app.log_config()["level_valid"] is True,
        str(app.log_config()["level_requested"]),
    )
finally:
    app.ENV_PATH = saved_path
    os.environ.clear()
    os.environ.update(saved_env)

# ═════════════════════════ endpoints describe the logging ═════════════════════
diag = c.get("/api/diag").get_json()
r.check(
    "/api/diag reports where the logs are",
    "logging" in diag and bool(diag["logging"].get("dir")),
    str(diag.get("logging"))[:90],
)
r.check(
    "including the caps, so disk usage is answerable remotely",
    all(
        k in diag["logging"]
        for k in ("level", "max_mb", "backup_count", "total_cap_mb", "current_size_kb", "files")
    ),
    str(sorted(diag["logging"])),
)
about = c.get("/api/about").get_json()
r.check(
    "/api/about carries the same block",
    about.get("logging", {}).get("file", "").endswith("portal.log"),
    str(about.get("logging"))[:60],
)
r.check(
    "and says whether file logging is actually live",
    isinstance(about["logging"].get("file_active"), bool),
    str(about["logging"].get("file_active")),
)

assert_no_repo_logging()

# ═════════════════════════════ shipped docs ══════════════════════════════════
gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
r.check("logs/ is gitignored", "\nlogs/" in gitignore, "")
example = (ROOT / ".env.example").read_text(encoding="utf-8")
for key in ("LOGGING_ENABLED", "LOG_LEVEL", "LOG_DIR", "LOG_MAX_MB", "LOG_BACKUP_COUNT"):
    r.check(f".env.example documents {key}", f"{key}=" in example, key)
r.check(
    ".env.example states the default rotation",
    'LOG_MAX_MB="10"' in example and 'LOG_BACKUP_COUNT="5"' in example,
    "",
)
# The requested layout rule: a comment block never butts up against the value above
# it - there is always a blank line first.
crashers = []
previous = ""
for line in example.splitlines():
    if not line.strip():
        previous = ""  # a blank line is the separator
    elif line.startswith("#") and previous and not previous.startswith("#"):
        crashers.append(previous)
    else:
        previous = line.strip()
r.check(
    ".env.example separates every comment block from the value above it",
    not crashers,
    str(crashers[:3]),
)
readme = (ROOT / "README.md").read_text(encoding="utf-8")
r.check(
    "README documents the log location and rolling limits",
    "logs/portal.log" in readme and "10 MB" in readme,
    "",
)
r.check(
    "README says debug keeps URLs and command lines",
    "command line" in readme.lower() or "command lines" in readme,
    "",
)
src_main = app.__dict__["main"].__code__.co_consts
r.check(
    "startup prints where the log file is",
    any(isinstance(x, str) and "Log file:" in x for x in src_main),
    "",
)

if _real_env_snapshot is not None:
    r.check(
        "project .env left byte-identical by this suite",
        Path(real_env).read_bytes() == _real_env_snapshot,
    )

app.ENV_PATH = real_env
raise SystemExit(r.summary())

"""Shared helpers for the yt-dlp-portal test suite.

Everything here is OS-neutral so the same tests run on Linux (deployment target)
and Windows (testing target). Anything genuinely platform-specific is marked with
`posix_only()` / `windows_only()` and skipped on the other side rather than failing.
"""

import os
import pathlib
import re
import shutil
import sys
import tempfile

TESTS_DIR = pathlib.Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent  # project root (contains .env, bin/, downloads/)
SRC = ROOT / "src"

IS_WINDOWS = os.name == "nt"

# Windows pipes and consoles default to a legacy code page (cp1252), which cannot print every
# character a check name or detail may contain (an arrow, for one). A failed print must never
# take a whole suite down, so unencodable characters are replaced instead of raising.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

# A directory that is definitely NOT the project root: proves nothing in the app
# depends on being started from the project folder.
FOREIGN_CWD = pathlib.Path(tempfile.gettempdir())


def load_app():
    """Import yt_dlp_portal.app straight from the source tree (no install needed).

    Logging is pointed at a temporary directory first. The app configures its file
    handler at import time, so without this every suite would create a real `logs/`
    inside the checkout just by importing it.
    """
    log_sandbox()
    # Suites read the log file back to check what was recorded, so the file handler
    # has to exist; it is off by default because a checkout should not grow a logs
    # directory just because someone imported the package.
    os.environ.setdefault("LOGGING_ENABLED", "true")
    sys.path.insert(0, str(SRC))
    import yt_dlp_portal.app as app

    return app


class Results:
    """Collects pass/fail and exits non-zero if anything failed."""

    def __init__(self):
        self.rows = []

    def check(self, name, cond, detail=""):
        self.rows.append((name, bool(cond)))
        print(f"{'PASS' if cond else 'FAIL'}  {name}  {detail}")
        return bool(cond)

    def skip(self, name, reason):
        self.rows.append((name, True))
        print(f"SKIP  {name}  ({reason})")

    def summary(self):
        failed = [n for n, ok in self.rows if not ok]
        print(f"\n{len(self.rows) - len(failed)} passed, {len(failed)} failed")
        if failed:
            print("FAILED:", *failed, sep="\n  ")
        return 1 if failed else 0


def unlink_retry(path, seconds: float = 5.0):
    """Delete a file, retrying briefly while another process still has it open.

    Windows refuses to delete a file that a running process holds open (WinError 32),
    where POSIX just unlinks it. Test cleanup should not fail because an encoder that
    was already told to stop has not quite exited yet.
    """
    import time

    end = time.time() + seconds
    while True:
        try:
            pathlib.Path(path).unlink(missing_ok=True)
            return
        except PermissionError:
            if time.time() >= end:
                raise
            time.sleep(0.1)


def posix_only(r: Results, name: str):
    """Return True when the check should run; otherwise record a skip."""
    if IS_WINDOWS:
        r.skip(name, "POSIX-only behaviour")
        return False
    return True


def windows_only(r: Results, name: str):
    if not IS_WINDOWS:
        r.skip(name, "Windows-only behaviour")
        return False
    return True


def system_bin_dir() -> pathlib.Path:
    """A directory that exists on this OS and holds executables."""
    if IS_WINDOWS:
        # os.environ is case-insensitive on Windows, so the canonical spelling works.
        return pathlib.Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
    for candidate in ("/usr/bin", "/bin"):
        if pathlib.Path(candidate).is_dir():
            return pathlib.Path(candidate)
    return pathlib.Path(sys.executable).parent


def which_or_none(name: str):
    return shutil.which(name)


def scratch_dir() -> pathlib.Path:
    return pathlib.Path(tempfile.mkdtemp())


def log_sandbox() -> pathlib.Path:
    """The directory this test run should log into."""
    path = pathlib.Path(os.environ.get("LOG_DIR") or tempfile.mkdtemp(prefix="portal-test-logs-"))
    os.environ["LOG_DIR"] = str(path)
    return path


def logging_enabled(value: bool) -> None:
    """Turn file logging on/off for the process-env reader."""
    os.environ["LOGGING_ENABLED"] = "true" if value else "false"


def _redirect_logging(dest: pathlib.Path) -> None:
    """Point a scratch config at the sandbox and switch file logging on.

    The shipped example keeps both off by default - correct for a real install, wrong
    for a suite that wants to read back what the app recorded.
    """
    text = dest.read_text(encoding="utf-8")
    wanted = {
        "LOG_DIR": f'LOG_DIR="{log_sandbox().as_posix()}"',
        "LOGGING_ENABLED": 'LOGGING_ENABLED="true"',
    }
    for key, line in wanted.items():
        if re.search(rf"(?m)^{key}=", text):
            text = re.sub(rf"(?m)^{key}=.*$", line, text)
        else:
            text = text.rstrip("\n") + "\n" + line + "\n"
    dest.write_text(text, encoding="utf-8")


def shipped_env() -> pathlib.Path | None:
    """The config file this checkout actually ships.

    A release archive contains `.env.example` but never `.env` — the app writes one
    when Settings is first saved — so "the project's .env" is not a thing in a fresh
    extract. Suites must assert against whichever file exists instead of assuming,
    which is what made them crash when run straight out of an archive.
    """
    for candidate in (ROOT / ".env", ROOT / ".env.example"):
        if candidate.is_file():
            return candidate
    return None


def seed_env(dest: pathlib.Path) -> pathlib.Path | None:
    """Put a parseable config at *dest* and report where it came from.

    Copies the real `.env` when there is one, otherwise the shipped `.env.example`,
    otherwise writes a minimal stand-in. Never raises: a suite that cannot start on
    a clean checkout is a packaging bug, not a test failure.
    """
    source = shipped_env()
    if source is not None:
        shutil.copy2(source, dest)
        # A config copied from the checkout says LOG_DIR="logs", and file values win
        # over the environment - which would have every suite write real logs into the
        # project it is testing. Point them at the temp directory instead.
        _redirect_logging(dest)
        return source
    dest.write_text(
        'HOST="127.0.0.1"\nPORT="5000"\n'
        'YT_DLP_PATH="bin/yt-dlp"\nFFMPEG_PATH="bin/ffmpeg"\nNODE_PATH="node"\n'
        'DEFAULT_FORMAT="bestvideo+bestaudio/best"\nOUTPUT_TEMPLATE="%(title)s.%(ext)s"\n'
        'SUBTITLES="false"\nMERGE_OUTPUT="true"\nPOSTPROCESSOR="mkv"\n'
        'DOWNLOAD_LOCATION="downloads"\nIGNORE_URL_PARAMETERS="true"\n'
        'HW_ACCEL_ENABLED="false"\nHW_ENCODER=""\n',
        encoding="utf-8",
    )
    return None

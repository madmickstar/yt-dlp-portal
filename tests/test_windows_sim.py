#!/usr/bin/env python3
"""Simulate the Windows branches of app.py without a Windows machine.

Swaps in `os.name == "nt"` semantics and a Windows-path flavour of Path so the
`if os.name == "nt"` code paths that never execute on Linux actually run. This is
a smoke test, not a replacement for testing on real Windows.

Run:  python tests/test_windows_sim.py   (works from Linux or Windows)
"""

import os
import pathlib
import tempfile

from _common import FOREIGN_CWD, Results, load_app
from dotenv import dotenv_values, set_key

# Run from a directory that contains no bin/ of its own, otherwise a relative
# setting could accidentally resolve against the real project tree and hide bugs.
os.chdir(FOREIGN_CWD)
app = load_app()
r = Results()

FAKE_ROOT = tempfile.mkdtemp()  # POSIX directory that C:\ is mapped onto


class FakeOS:
    """Stand-in for the `os` module with nt semantics."""

    name = "nt"
    sep = "\\"
    path = os.path

    def __init__(self, real):
        self._real = real

    def __getattr__(self, item):
        return getattr(self._real, item)


class WinPath(pathlib.PureWindowsPath):
    """Windows-flavoured Path; C:\\ is mapped onto FAKE_ROOT so existence works."""

    fake_dirs = {"C:\\", "D:\\"}
    fake_files = {
        r"C:\tools\ffmpeg-master\bin\ffmpeg.exe",
        r"C:\tools\ffmpeg-master\bin\ffprobe.exe",
    }

    def _posix(self):
        mapped = str(self).replace("\\", "/")
        if mapped.startswith("C:/"):
            mapped = FAKE_ROOT + mapped[2:]
        return pathlib.Path(mapped)

    def expanduser(self):
        return self

    def is_dir(self):
        return str(self) in self.fake_dirs or self._posix().is_dir()

    def is_file(self):
        return str(self) in self.fake_files or self._posix().is_file()


real_os, real_path, real_platform = app.os, app.Path, app.platform

try:
    app.os = FakeOS(real_os)
    app.Path = WinPath

    # --- Node default command on Windows ------------------------------------
    r.check(
        "windows node default is 'node'",
        app._default_node_command() == "node",
        app._default_node_command(),
    )

    # --- executable naming ---------------------------------------------------
    r.check("ffmpeg name is ffmpeg.exe", app._ffmpeg_probe_name() == "ffmpeg.exe")
    r.check("ffprobe sibling name is ffprobe.exe", app._ffprobe_sibling_name() == "ffprobe.exe")

    # --- ffprobe derived from the configured ffmpeg --------------------------
    p = app._ffprobe_path(r"C:\tools\ffmpeg-master\bin\ffmpeg.exe")
    r.check(
        "ffprobe sibling derived for a drive path",
        str(p) == r"C:\tools\ffmpeg-master\bin\ffprobe.exe",
        p,
    )
    p2 = app._ffprobe_path("ffmpeg.exe")
    # A bare name has no folder to take a sibling from, so the answer comes from PATH or is
    # the bare name itself. A real ffprobe on PATH may live on C:, so only rule out the
    # fake sibling above leaking in.
    r.check(
        "bare ffmpeg.exe name handled",
        "ffprobe" in str(p2).lower() and str(p2) != r"C:\tools\ffmpeg-master\bin\ffprobe.exe",
        p2,
    )

    # --- executable filtering is extension-based on Windows ------------------
    r.check(
        ".txt is not executable", app._is_executable(WinPath(r"C:\tools\ffmpeg\notes.txt")) is False
    )
    r.check(".log is not executable", app._is_executable(WinPath(r"C:\tools\x.log")) is False)
    r.check(
        ".exe is executable", app._is_executable(WinPath(r"C:\tools\ffmpeg\ffmpeg.exe")) is True
    )
    r.check(".cmd is executable", app._is_executable(WinPath(r"C:\tools\node\node.cmd")) is True)
    r.check(".bat is executable", app._is_executable(WinPath(r"C:\tools\node\run.bat")) is True)

    # --- chmod helper must do nothing on Windows -----------------------------
    tmp = pathlib.Path(tempfile.mkdtemp()) / "tool"
    tmp.write_text("x")
    before = tmp.stat().st_mode
    app._chmod_exec(tmp)
    r.check("chmod skipped on windows", tmp.stat().st_mode == before, oct(tmp.stat().st_mode))

    # --- drive listing -------------------------------------------------------
    WinPath.fake_dirs = {"C:\\", "D:\\"}
    drives = app._list_windows_drives()
    r.check(
        "drive list returns only present drives",
        [d["path"] for d in drives] == ["C:\\", "D:\\"],
        str(drives),
    )
    r.check(
        "drive entries shaped like browse rows",
        all(d["is_dir"] and d["name"] for d in drives),
        str(drives[:1]),
    )

    WinPath.fake_dirs = {"C:\\"}
    r.check(
        r"C:\ reports no parent (at_root)",
        app._parent_of(WinPath("C:\\")) is None,
        repr(app._parent_of(WinPath("C:\\"))),
    )
    r.check(
        r"C:\Windows has C:\ as parent",
        app._parent_of(WinPath(r"C:\Windows")) == "C:\\",
        repr(app._parent_of(WinPath(r"C:\Windows"))),
    )

    # --- binary path resolution: separators and implicit .exe ----------------
    root = pathlib.Path(FAKE_ROOT)
    (root / "proj" / "bin").mkdir(parents=True, exist_ok=True)
    (root / "proj" / "bin" / "yt-dlp.exe").write_text("x")
    (root / "proj" / "bin" / "ffmpeg.exe").write_text("x")
    winroot = "C:\\proj"
    real_root = app._project_root
    app._project_root = WinPath(winroot)
    try:
        r1 = app._binary_path(r"bin\yt-dlp")
        r.check(
            "backslash relative path gets .exe appended", r1 == winroot + "\\bin\\yt-dlp.exe", r1
        )
        r2 = app._binary_path(r"bin\ffmpeg")
        r.check("second relative binary also resolves", r2 == winroot + "\\bin\\ffmpeg.exe", r2)
        r3 = app._binary_path(r"C:\Tools\node.exe")
        r.check("absolute path left untouched even if absent", r3 == r"C:\Tools\node.exe", r3)
        r4 = app._binary_path("bin/not-installed")
        r.check(
            "missing binary yields an absolute path for errors",
            r4 == winroot + "\\bin\\not-installed",
            r4,
        )
    finally:
        app._project_root = real_root

    # --- download URLs per OS/arch ------------------------------------------
    def fake_platform(system, machine):
        return type(
            "P",
            (),
            {
                "system": staticmethod(lambda s=system: s),
                "machine": staticmethod(lambda m=machine: m),
            },
        )()

    for system, arch, want_ext in (
        ("windows", "amd64", ".exe"),
        ("linux", "aarch64", ""),
        ("darwin", "x86_64", ""),
    ):
        app.platform = fake_platform(system, arch)
        url, ext = app._get_yt_dlp_download_url()
        r.check(
            f"yt-dlp url for {system}/{arch}",
            ext == want_ext and url.startswith("https://github.com/yt-dlp"),
            f"{url} ext={ext!r}",
        )

    for system, arch, expect in (
        ("windows", "amd64", "win64-gpl.zip"),
        ("linux", "arm64", "arm64-static.tar.xz"),
        ("darwin", "x86_64", "getrelease/zip"),
        ("linux", "riscv64", None),
    ):
        app.platform = fake_platform(system, arch)
        out = app._get_ffmpeg_download_url()
        if expect is None:
            r.check(
                f"unsupported ffmpeg target {system}/{arch} handled", out == (None, None), str(out)
            )
        else:
            r.check(f"ffmpeg url for {system}/{arch}", expect in (out[0] or ""), str(out))
    app.platform = real_platform

    # --- .env round-trip for a Windows path ---------------------------------
    envp = pathlib.Path(tempfile.mkdtemp()) / ".env"
    winpath = r"C:\Users\me\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg\ffmpeg.exe"
    set_key(str(envp), "FFMPEG_PATH", winpath)
    back = dotenv_values(str(envp))["FFMPEG_PATH"]
    r.check("windows path round-trips through .env", back == winpath, repr(back))

finally:
    app.os, app.Path, app.platform = real_os, real_path, real_platform

raise SystemExit(r.summary())

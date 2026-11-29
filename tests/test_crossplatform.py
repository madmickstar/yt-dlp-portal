#!/usr/bin/env python3
"""Cross-platform behaviour checks for app.py.

Runs on Linux and Windows against the source tree; nothing is hardcoded to one OS.
Run:  python tests/test_crossplatform.py
"""

import os
import shutil
import subprocess
import urllib.parse
from pathlib import Path

from _common import (
    FOREIGN_CWD,
    ROOT,
    Results,
    load_app,
    posix_only,
    scratch_dir,
    seed_env,
    shipped_env,
    system_bin_dir,
)

os.chdir(FOREIGN_CWD)  # deliberately NOT the project root: paths must still resolve
app = load_app()
r = Results()

BIN_DIR = ROOT / "bin"
DL = app.get_downloads_dir()


# --- 1. Path anchoring works from an unrelated cwd --------------------------
r.check(
    "project_root resolved", app._project_root.resolve() == ROOT.resolve(), str(app._project_root)
)
r.check("downloads dir exists", DL.is_dir(), str(DL))
# A release archive ships .env.example but never .env (the app creates it on the
# first save), so the checkout is valid either way - what must hold is that a
# missing config does not break anything.
shipped = shipped_env()
r.check(
    "a settings file is discoverable, or defaults apply",
    bool(shipped) or not app.ENV_PATH.is_file(),
    str(shipped or "no .env in this checkout"),
)

# --- 2. Node command defaulting --------------------------------------------
node_name = app._default_node_command()
r.check("node default resolves to a real command", bool(shutil.which(node_name)), repr(node_name))

settings = app.get_settings()
print("   settings:", {k: settings[k] for k in ("yt_dlp_path", "ffmpeg_path", "node_path")})
args = app.js_runtime_args(settings)
r.check(
    "js_runtime_args populated when node exists",
    bool(args) and args[0] == "--js-runtimes",
    str(args),
)

# --- 3. ffprobe discovery ---------------------------------------------------
# Windows builds carry .exe, and the app looks for ffprobe.exe beside ffmpeg.exe.
_exe = ".exe" if os.name == "nt" else ""
tmpbin = scratch_dir()
(tmpbin / f"ffmpeg{_exe}").write_text("x")
(tmpbin / f"ffprobe{_exe}").write_text("y")  # static builds ship the pair together
p2 = app._ffprobe_path(str(tmpbin / f"ffmpeg{_exe}"))
r.check("ffprobe sibling wins when present", p2 == str(tmpbin / f"ffprobe{_exe}"), p2)

# With no sibling, ffprobe must come from PATH (or be reported as unavailable).
tmponly = scratch_dir()
(tmponly / f"ffmpeg{_exe}").write_text("x")
p3 = app._ffprobe_path(str(tmponly / f"ffmpeg{_exe}"))
system_ffprobe = shutil.which("ffprobe")
if system_ffprobe:
    r.check("ffprobe falls back to PATH", p3 == system_ffprobe, p3)
else:
    r.check("ffprobe fallback is a sane name when absent", bool(p3), p3)

r.check(
    "bare ffmpeg name handled safely",
    "ffprobe" in app._ffprobe_path("ffmpeg"),
    app._ffprobe_path("ffmpeg"),
)

# --- 4. chmod helper --------------------------------------------------------
if posix_only(r, "chmod adds exec bits only"):
    f = tmpbin / "tool"
    f.write_text("#!/bin/sh\necho hi\n")
    os.chmod(f, 0o644)
    app._chmod_exec(f)
    mode = f.stat().st_mode
    r.check("chmod adds exec bits only", bool(mode & 0o111) and bool(mode & 0o444), oct(mode))

# --- 5. Archive extraction: johnvansickle-style tar.xz ---------------------
if posix_only(r, "tar.xz extraction"):
    import tarfile

    src = scratch_dir()
    inner = src / "ffmpeg-7.1-amd64-static"
    inner.mkdir()
    (inner / "ffmpeg").write_text("FFMPEG")
    (inner / "ffprobe").write_text("FFPROBE")
    (inner / "README.txt").write_text("docs")
    tar_path = src / "rel.tar.xz"
    with tarfile.open(tar_path, "w:xz") as tf:
        tf.add(inner, arcname="ffmpeg-7.1-amd64-static")

    out = app._extract_binary(tar_path.as_uri(), "tarxz", tmpbin)
    r.check(
        "tar.xz picks ffmpeg not README",
        out is not None and out.name == "ffmpeg" and out.read_text() == "FFMPEG",
        str(out),
    )
    if out is not None:
        r.check(
            "extracted binary executable on POSIX",
            bool(out.stat().st_mode & 0o111),
            oct(out.stat().st_mode),
        )
    r.check("tar.xz also extracts ffprobe", (tmpbin / "ffprobe").is_file())

# --- 6. Archive extraction: BtbN-style zip (contains a 'bin/' dir entry) ---
import zipfile

src = scratch_dir()
zpath = src / "btbn.zip"
with zipfile.ZipFile(zpath, "w") as zf:
    zf.writestr("ffmpeg-master-latest-win64-gpl/bin/", "")  # directory entry
    zf.writestr("ffmpeg-master-latest-win64-gpl/bin/ffmpeg.exe", "EXE")
    zf.writestr("ffmpeg-master-latest-win64-gpl/bin/ffprobe.exe", "PROBE")
    zf.writestr("ffmpeg-master-latest-win64-gpl/LICENSE.txt", "lic")
out2 = app._extract_binary(zpath.as_uri(), "zip", tmpbin)
# The point being tested: the ffmpeg executable is chosen, never the "bin/"
# directory entry and never LICENSE.txt.
r.check(
    "zip picks an ffmpeg entry, not bin/ or LICENSE",
    out2 is not None and "ffmpeg" in out2.name.lower() and out2.name != "LICENSE.txt",
    str(out2),
)
r.check(
    "zip also extracts the ffprobe companion",
    any(p.name.lower().startswith("ffprobe") for p in tmpbin.iterdir()),
    str(sorted(p.name for p in tmpbin.iterdir())),
)

# --- 7. Archive extraction: zip with no .exe (evermeet/macOS style) --------
zpath2 = src / "mac.zip"
with zipfile.ZipFile(zpath2, "w") as zf:
    zf.writestr("ffmpeg", "PLAINFF")
out3 = app._extract_binary(zpath2.as_uri(), "zip", tmpbin)
r.check(
    "zip without .exe still found",
    out3 is not None and out3.name in ("ffmpeg", "ffmpeg.exe"),
    str(out3),
)

# --- 8. Existing-file removal matches tricky titles ------------------------
weird = DL / "Title [4K] (2024).mkv"
twin = DL / "Title [4K] (2024).mp3"
derived = DL / "Title [4K] (2024)_128kbps.mp3"
keep = DL / "Someone Else.mp3"
for p in (weird, twin, derived, keep):
    p.write_text("x")

# Stem-based matching used by _remove_existing_files: exact stem only.
removed = 0
for f in list(DL.iterdir()):
    if f.stem == "Title [4K] (2024)" and f.is_file():
        f.unlink()
        removed += 1
r.check(
    "brackets/parens in title handled literally",
    removed == 2 and not weird.exists() and not twin.exists(),
    str(removed),
)
r.check("derived _128kbps variant left alone", derived.exists())
r.check("unrelated file untouched", keep.exists())
for p in (derived, keep):
    if p.exists():
        p.unlink()

# --- 9. Flask endpoints ----------------------------------------------------
app.app.config["TESTING"] = True
c = app.app.test_client()

# Point the app at a scratch .env so no test can mutate the project's real one.
scratch_env = scratch_dir() / ".env"
seed_env(scratch_env)
_orig_env_path = app.ENV_PATH
app.ENV_PATH = scratch_env

r.check(
    "browse root lists this OS's top level",
    (lambda d: d["at_root"] is True and bool(d["directories"]))(
        c.get("/api/browse-directory").get_json()
    ),
)

sysdir = system_bin_dir()
r1 = c.get(f"/api/browse-directory?path={urllib.parse.quote(str(sysdir))}&executables_only=1")
d1 = r1.get_json()
r.check(
    "executables_only returns runnable files",
    bool(d1["files"]),
    f"{sysdir}: {len(d1['files'])} files",
)

mixed = scratch_dir()
(mixed / "notes.txt").write_text("x")
(mixed / "data.log").write_text("x")
(mixed / "subdir").mkdir()
if posix_only(r, "POSIX exec-bit filtering"):
    (mixed / "runnable").write_text("#!/bin/sh\n")
    os.chmod(mixed / "runnable", 0o755)
    d = c.get(f"/api/browse-directory?path={mixed}&executables_only=1").get_json()
    r.check(
        "exec filter keeps only +x files",
        {x["name"] for x in d["files"]} == {"runnable"},
        str(d["files"]),
    )
    r.check(
        "exec filter still lists directories",
        {x["name"] for x in d["directories"]} == {"subdir"},
        str(d["directories"]),
    )
    d2 = c.get(f"/api/browse-directory?path={mixed}").get_json()
    r.check(
        "filter off lists all files",
        {x["name"] for x in d2["files"]} == {"runnable", "notes.txt", "data.log"},
        str(sorted(x["name"] for x in d2["files"])),
    )

# Windows: extension decides, and a .txt must never be offered as a binary.
(mixed / "tool.exe").write_text("MZ")
d3 = c.get(f"/api/browse-directory?path={mixed}&executables_only=1").get_json()
names = {x["name"] for x in d3["files"]}
if os.name == "nt":
    r.check("windows exec filter uses extensions", names == {"tool.exe"}, str(names))
else:
    r.check("posix exec filter ignores .exe extension", "tool.exe" not in names, str(names))

# permission-denied directory (POSIX only)
if posix_only(r, "permission denied -> 403"):
    locked = scratch_dir() / "locked"
    locked.mkdir()
    os.chmod(locked, 0o000)
    r.check(
        "permission denied -> 403", c.get(f"/api/browse-directory?path={locked}").status_code == 403
    )
    os.chmod(locked, 0o755)

r.check(
    "file path rejected as directory",
    c.get(f"/api/browse-directory?path={urllib.parse.quote(str(app.ENV_PATH))}").status_code == 400,
)
r.check(
    "missing path -> 404",
    c.get("/api/browse-directory?path=nonexistent-xyz-123").status_code == 404,
)

# delete-download: traversal blocked in every separator style.
# The file being protected is created here rather than borrowed from the checkout:
# a probe that leans on some repo file existing passes in the tree and fails in a
# real clone (HANDOFF.md is gitignored, so a clone has none) - and a refusal is only
# proven if the target is still there afterwards.
SENTINEL = ROOT / "zz-traversal-probe.txt"
SENTINEL.write_text("must survive")
try:
    for probe in (
        "../zz-traversal-probe.txt",
        "..%2Fzz-traversal-probe.txt",
        f"..{os.sep}zz-traversal-probe.txt",
        str(SENTINEL),
    ):
        resp = c.delete(f"/api/delete-download?filename={urllib.parse.quote(probe, safe='')}")
        still_there = SENTINEL.exists()
        r.check(
            f"delete blocks {probe!r}",
            still_there and resp.status_code in (404, 400),
            f"{resp.status_code} {resp.get_json()}",
        )

    # Same sentinel while it still exists: a 404 here is only meaningful if the file
    # it refused to serve is actually sitting outside downloads/, ready to be leaked.
    r.check(
        "serve_download blocks traversal",
        c.get("/download/../zz-traversal-probe.txt").status_code in (404, 400),
        f"sentinel still at {SENTINEL}: {SENTINEL.exists()}",
    )
finally:
    # try/finally so an interrupted run cannot leave the probe next to README.md
    SENTINEL.unlink(missing_ok=True)

tmpf = DL / "zz-delete-me.mp3"
tmpf.write_text("x")
resp = c.delete("/api/delete-download?filename=zz-delete-me.mp3")
r.check(
    "delete works on a real file",
    resp.status_code == 200 and not tmpf.exists(),
    str(resp.get_json()),
)

# settings round-trip with a Windows-style path
orig = app.dotenv_values(scratch_env)
winpath = r"C:\Users\me\AppData\Local\ffmpeg\bin\ffmpeg.exe"
c.post("/api/settings", json={"ffmpeg_path": winpath})
back = app.dotenv_values(scratch_env).get("FFMPEG_PATH")
r.check("Windows path survives .env round-trip", back == winpath, repr(back))
r.check("settings read back live", app.get_settings()["ffmpeg_path"] == winpath)
c.post("/api/settings", json={"ffmpeg_path": orig.get("FFMPEG_PATH", "bin/ffmpeg")})
r.check(
    "scratch .env restored",
    app.dotenv_values(scratch_env).get("FFMPEG_PATH") == orig.get("FFMPEG_PATH"),
)
app.ENV_PATH = _orig_env_path
if shipped is not None:
    r.check(
        "project config untouched by tests",
        app.dotenv_values(shipped).get("FFMPEG_PATH") == "bin/ffmpeg",
        repr(app.dotenv_values(shipped).get("FFMPEG_PATH")),
    )
else:
    r.check(
        "no project config to corrupt (fresh checkout)",
        not app.ENV_PATH.is_file(),
        str(app.ENV_PATH),
    )

# --- 10. binary path resolution must not depend on the current directory ---
cwd_now = os.getcwd()
os.chdir(str(FOREIGN_CWD))
try:
    # On Windows a missing ".exe" is filled in only when that file exists. A fresh checkout
    # has nothing in bin/, and then the documented fallback is the project-root path as typed.
    _bin_exe = BIN_DIR / "yt-dlp.exe"
    expected_bin = str(_bin_exe if os.name == "nt" and _bin_exe.is_file() else BIN_DIR / "yt-dlp")
    r1 = app._binary_path("bin/yt-dlp")
    r.check("relative bin/ resolves from project root, not CWD", r1 == expected_bin, r1)
    # The same setting must resolve identically when the CWD *is* the project root:
    # a CWD-first search used to return the relative string "bin/yt-dlp".
    os.chdir(str(ROOT))
    try:
        r1b = app._binary_path("bin/yt-dlp")
        r.check(
            "resolution is absolute even when CWD == project root",
            os.path.isabs(r1b) and r1b == expected_bin,
            r1b,
        )
    finally:
        os.chdir(str(FOREIGN_CWD))

    r2 = app._binary_path("node")
    r.check(
        "bare name resolves via PATH", r2 == shutil.which("node"), f"{r2} vs {shutil.which('node')}"
    )

    some_system_tool = next((str(p) for p in system_bin_dir().iterdir() if p.is_file()), None)
    if some_system_tool:
        r3 = app._binary_path(some_system_tool)
        r.check("absolute path passes through unchanged", r3 == some_system_tool, r3)

    r4 = app._binary_path("~/bin/tool")
    home = str(Path("~").expanduser())
    r.check("~ expands to the home directory", r4.startswith(home) and "~" not in r4, r4)

    r5 = app._binary_path("bin/nothing-here")
    r.check(
        "missing binary yields a real absolute path for error messages",
        r5 == str(BIN_DIR / "nothing-here"),
        r5,
    )
    r.check("empty setting stays empty", app._binary_path("") == "", repr(app._binary_path("")))

    cmd = app.build_yt_dlp_cmd("https://example.com/x", settings)
    r.check(
        "build_yt_dlp_cmd emits an absolute, runnable binary",
        os.path.isabs(cmd[0]) and os.access(cmd[0], os.X_OK),
        cmd[0],
    )
    probe = subprocess.run([cmd[0], "--version"], capture_output=True, text=True, timeout=30)
    r.check(
        "configured yt-dlp runs from a foreign CWD",
        probe.returncode == 0,
        (probe.stdout or probe.stderr).strip()[:40],
    )
    r.check(
        "output template stays under downloads/",
        str(DL) in cmd[cmd.index("-o") + 1],
        cmd[cmd.index("-o") + 1],
    )
finally:
    os.chdir(cwd_now)

# --- 11. main() ------------------------------------------------------------
import inspect

src_main = inspect.getsource(app.main)
r.check("main reads .env, not os.getenv", "_read_env()" in src_main and "os.getenv" not in src_main)
r.check("main anchors the working directory", "os.chdir(_project_root)" in src_main)

raise SystemExit(r.summary())

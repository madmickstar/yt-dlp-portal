#!/usr/bin/env python3
"""Exercise /api/update-binary for real: download, extract, place, update .env.

Works against a scratch copy of the project so bin/ and .env in the real tree are
never touched. Requires internet; skips itself when a download source is
unreachable so it never reports a code failure for a network problem.

Run:  python tests/test_update_binary.py
"""

import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from _common import FOREIGN_CWD, ROOT, Results, load_app, seed_env, shipped_env

os.chdir(FOREIGN_CWD)  # foreign cwd on purpose
app = load_app()
r = Results()

PROJ = pathlib.Path(tempfile.mkdtemp()) / "project"
PROJ.mkdir()
shutil.copytree(ROOT / "downloads", PROJ / "downloads")
# The real config is snapshotted first so the scratch copy can be mutated freely
# while a byte comparison at the end proves the project's own file was not touched.
_real_config = shipped_env()
_real_config_bytes = _real_config.read_bytes() if _real_config else None
seed_env(PROJ / ".env")

# Point the app at the scratch project.
app._project_root = PROJ
app.ENV_PATH = PROJ / ".env"
# The routes resolve the downloads folder from settings, so tell the scratch
# project where its own copy lives.
app.set_env_value(app.ENV_PATH, "DOWNLOAD_LOCATION", str(PROJ / "downloads"))
DL = app.get_downloads_dir()
app.app.config["TESTING"] = True
c = app.app.test_client()


def wait_job(job_id, limit=240):
    deadline = time.time() + limit
    while time.time() < deadline:
        job = c.get(f"/api/job/{job_id}").get_json()
        if job.get("status") in ("completed", "failed"):
            return job
        time.sleep(2)
    return {"status": "timeout", "message": "timed out"}


def reachable(url):
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "curl/8"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status == 200
    except Exception:
        return False


# --- yt-dlp update (direct binary download) ---------------------------------
url, _ext = app._get_yt_dlp_download_url()
if not reachable(url):
    print(f"SKIP  {url} unreachable — skipping the real-download test")
else:
    resp = c.post("/api/update-binary", json={"type": "yt-dlp"})
    job_id = resp.get_json().get("job_id")
    r.check("yt-dlp update job started", bool(job_id), str(resp.get_json()))
    job = wait_job(job_id)
    r.check("yt-dlp update completed", job["status"] == "completed", job.get("message", "")[:120])

    placed = sorted((PROJ / "bin").iterdir()) if (PROJ / "bin").is_dir() else []
    binary = PROJ / "bin" / ("yt-dlp.exe" if os.name == "nt" else "yt-dlp")
    if not binary.exists() and placed:
        binary = placed[0]
    r.check("yt-dlp binary placed in bin/", binary.is_file(), str(binary))
    if binary.is_file():
        probe = subprocess.run(
            [str(binary), "--version"], capture_output=True, text=True, timeout=60
        )
        r.check(
            "downloaded yt-dlp actually runs",
            probe.returncode == 0,
            (probe.stdout or probe.stderr).strip()[:40],
        )
        if os.name != "nt":
            r.check(
                "downloaded binary is executable",
                bool(binary.stat().st_mode & 0o111),
                oct(binary.stat().st_mode),
            )

    env = app.dotenv_values(app.ENV_PATH)
    r.check(
        ".env updated to bin/yt-dlp",
        env.get("YT_DLP_PATH") == "bin/yt-dlp",
        repr(env.get("YT_DLP_PATH")),
    )
    resolved = app._binary_path(env.get("YT_DLP_PATH"))
    r.check("new setting resolves to the new file", resolved == str(binary), resolved)

# --- ffmpeg update (archive extraction, must also bring ffprobe) ------------
ff_url, _kind = app._get_ffmpeg_download_url()
if not ff_url or not reachable(ff_url):
    print(f"SKIP  ffmpeg source unreachable ({ff_url!r}) — skipping extraction test")
else:
    resp = c.post("/api/update-binary", json={"type": "ffmpeg"})
    job_id = resp.get_json().get("job_id")
    r.check("ffmpeg update job started", bool(job_id), str(resp.get_json()))
    job = wait_job(job_id)
    r.check("ffmpeg update completed", job["status"] == "completed", job.get("message", "")[:200])

    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    probe_name = "ffprobe.exe" if os.name == "nt" else "ffprobe"
    ff = PROJ / "bin" / exe
    fp = PROJ / "bin" / probe_name
    r.check(f"{exe} extracted into bin/", ff.is_file(), str(ff))
    r.check(f"{probe_name} copied alongside it", fp.is_file(), str(fp))

    if ff.is_file():
        out = subprocess.run([str(ff), "-version"], capture_output=True, text=True, timeout=30)
        r.check(
            "extracted ffmpeg runs",
            out.returncode == 0,
            (out.stdout or "").splitlines()[0][:60] if out.stdout else "",
        )
        if os.name != "nt":
            r.check(
                "ffmpeg executable bit set", bool(ff.stat().st_mode & 0o111), oct(ff.stat().st_mode)
            )
    if fp.is_file():
        out = subprocess.run([str(fp), "-version"], capture_output=True, text=True, timeout=30)
        r.check(
            "extracted ffprobe runs",
            out.returncode == 0,
            (out.stdout or "").splitlines()[0][:60] if out.stdout else "",
        )

    env = app.dotenv_values(app.ENV_PATH)
    r.check(
        ".env updated to bin/ffmpeg",
        env.get("FFMPEG_PATH") == "bin/ffmpeg",
        repr(env.get("FFMPEG_PATH")),
    )

    found = app._ffprobe_path(app._binary_path("bin/ffmpeg"))
    r.check("_ffprobe_path prefers the bin/ companion", found == str(fp), found)

# --- input validation (no network needed) ----------------------------------
r.check(
    "unknown binary type rejected",
    c.post("/api/update-binary", json={"type": "nodejs"}).status_code == 400,
    str(c.post("/api/update-binary", json={"type": "nodejs"}).get_json()),
)

# The scratch project's .env was mutated; the real one must not be. Compare bytes
# taken before and after - comparing the file with itself would always pass.
if _real_config is not None:
    after = _real_config.read_bytes() if _real_config.exists() else None
    r.check(
        "project config left byte-identical by this test",
        after == _real_config_bytes,
        "REAL CONFIG WAS MODIFIED" if after != _real_config_bytes else str(_real_config),
    )
else:
    r.check("no project config existed to modify", not (ROOT / ".env").exists(), str(ROOT / ".env"))

raise SystemExit(r.summary())

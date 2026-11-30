#!/usr/bin/env python3
"""Feature checks for this round of changes: .env quoting, downloads location,
storage stats, URL scrubbing, conversion rules, About/version identity.

Run:  python tests/test_features.py
"""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from _common import (
    FOREIGN_CWD,
    ROOT,
    Results,
    load_app,
    scratch_dir,
    seed_env,
    shipped_env,
    unlink_retry,
)

os.chdir(FOREIGN_CWD)
app = load_app()
r = Results()

# Byte-snapshot of the real .env; compared again at the end so a stray write to
# the project's own config fails the suite loudly.
_real_env_snapshot = Path(app.ENV_PATH).read_bytes() if Path(app.ENV_PATH).exists() else None
real_config = shipped_env()  # .env, or .env.example in a fresh extract

# Work against a scratch .env so the project's own file is never touched.
scratch_env = scratch_dir() / ".env"
seed_env(scratch_env)
real_env = app.ENV_PATH
app.ENV_PATH = scratch_env
app.app.config["TESTING"] = True
c = app.app.test_client()


def env_lines():
    return scratch_env.read_text(encoding="utf-8").splitlines()


# ══════════════════════════ .env double quoting ═══════════════════════════
# Assert against whatever config this checkout ships: the live .env when there is
# one, otherwise the shipped .env.example (which is what a fresh extract has).
_config_text = (
    real_config.read_text(encoding="utf-8")
    if real_config
    else scratch_env.read_text(encoding="utf-8")
)
r.check(
    "shipped config has every value double-quoted",
    all(
        line.split("=", 1)[1].startswith('"') and line.split("=", 1)[1].endswith('"')
        for line in _config_text.splitlines()
        if "=" in line and not line.strip().startswith("#")
    ),
    str([ln for ln in _config_text.splitlines() if "=" in ln][:4]),
)

app.set_env_value(scratch_env, "HOST", "127.0.0.1")
app.set_env_value(scratch_env, "PORT", 5000)  # int, not str
app.set_env_value(scratch_env, "NODE_PATH", r"C:\Program Files\nodejs\node.exe")
app.set_env_value(scratch_env, "SUBTITLES", False)  # bool -> "false"

host_line = next(ln for ln in env_lines() if ln.startswith("HOST="))
port_line = next(ln for ln in env_lines() if ln.startswith("PORT="))
r.check("set_env_value quotes bare IPs", host_line == 'HOST="127.0.0.1"', host_line)
r.check("set_env_value quotes numbers", port_line == 'PORT="5000"', port_line)
r.check(
    "booleans stored quoted lowercase",
    next(ln for ln in env_lines() if ln.startswith("SUBTITLES=")) == 'SUBTITLES="false"',
)

back = app.dotenv_values(scratch_env)
r.check(
    "windows path with spaces round-trips through .env",
    back["NODE_PATH"] == r"C:\Program Files\nodejs\node.exe",
    repr(back["NODE_PATH"]),
)
r.check(
    "comments preserved by the writer",
    any(ln.startswith("#") for ln in env_lines()),
    str(env_lines()[:2]),
)
r.check("no temp file left behind", not list(scratch_env.parent.glob(".env.tmp")))

before_keys = list(app.dotenv_values(scratch_env).keys())
app.set_env_value(scratch_env, "BRAND_NEW_KEY", "x")
after_keys = list(app.dotenv_values(scratch_env).keys())
r.check(
    "new keys append without reordering existing ones",
    after_keys[: len(before_keys)] == before_keys and "BRAND_NEW_KEY" in after_keys,
)

# --- Windows paths containing spaces, quoted exactly as a user would type them ---
BS = "\\"
natural_win = f"D:{BS}Media bin{BS}ffmpeg.exe"  # D:\Media bin\ffmpeg.exe

app.set_env_value(scratch_env, "FFMPEG_PATH", natural_win)
written = next(ln for ln in env_lines() if ln.startswith("FFMPEG_PATH="))
# On disk the backslashes appear doubled; that is what makes dotenv hand the value
# back untouched instead of eating "\f" as a form feed.
r.check(
    "backslashes stored doubled, space kept verbatim",
    written == f'FFMPEG_PATH="D:{BS * 2}Media bin{BS * 2}ffmpeg.exe"',
    written,
)
r.check(
    "and read back exactly as typed",
    app.dotenv_values(scratch_env)["FFMPEG_PATH"] == natural_win,
    repr(app.dotenv_values(scratch_env).get("FFMPEG_PATH")),
)

# A hand-edited .env using the same doubled form must parse identically.
handwritten = scratch_dir() / ".env"
handwritten.write_text(f'FFMPEG_PATH="D:{BS * 2}Media bin{BS * 2}ffmpeg.exe"\n', encoding="utf-8")
r.check(
    "hand-written doubled form parses the same",
    app.dotenv_values(handwritten)["FFMPEG_PATH"] == natural_win,
    repr(app.dotenv_values(handwritten).get("FFMPEG_PATH")),
)

# The quotes preserve the space: the value still splits into drive / dir / file.
from pathlib import PureWindowsPath

parts = PureWindowsPath(natural_win)
r.check(
    "space survives inside the directory name",
    parts.drive == "D:" and parts.parent.name == "Media bin" and parts.name == "ffmpeg.exe",
    f"{parts.drive} | {parts.parent} | {parts.name}",
)

# With SINGLE backslashes the same path is silently corrupted (\f -> form feed),
# which is the whole reason the writer doubles them.
trap = scratch_dir() / ".env"
trap.write_text(f'FFMPEG_PATH="D:{BS}Media bin{BS}ffmpeg.exe"\n', encoding="utf-8")
mangled = app.dotenv_values(trap)["FFMPEG_PATH"]
r.check(
    "single-backslash form is why we double them",
    mangled != natural_win and "\x0c" in mangled,
    repr(mangled),
)

# ══════════════════════════ downloads location ════════════════════════════
default_dl = app.get_downloads_dir({"download_location": ""})
r.check(
    "empty location still falls back to <root>/downloads",
    default_dl == app._project_root / "downloads",
    str(default_dl),
)
named = app.get_downloads_dir({"download_location": "downloads"})
r.check(
    'shipped default DOWNLOAD_LOCATION is "downloads"',
    named == app._project_root / "downloads",
    str(named),
)
r.check(
    'shipped config sets DOWNLOAD_LOCATION="downloads"',
    'DOWNLOAD_LOCATION="downloads"' in _config_text,
    str(real_config),
)

# get_downloads_dir() creates the folder, so remember what already existed and
# remove anything this check introduces - tests must not leave artefacts behind.
_preexisted = (app._project_root / "media").is_dir()
relative = app.get_downloads_dir({"download_location": "media"})
r.check(
    "relative location resolves against the project root",
    relative == app._project_root / "media",
    str(relative),
)
if not _preexisted and relative.is_dir() and not any(relative.iterdir()):
    relative.rmdir()

absolute = scratch_dir() / "abs-downloads"
resolved = app.get_downloads_dir({"download_location": str(absolute)})
r.check(
    "absolute location is honoured and created",
    resolved == absolute and absolute.is_dir(),
    str(resolved),
)

tilde = app.get_downloads_dir({"download_location": "~/yt-dlp-portal-test-downloads"})
r.check(
    "~ expands to home",
    str(tilde).startswith(str(Path("~").expanduser())) and "~" not in str(tilde),
    str(tilde),
)
if tilde.is_dir() and str(tilde).endswith("yt-dlp-portal-test-downloads"):
    tilde.rmdir()

app.set_env_value(scratch_env, "DOWNLOAD_LOCATION", "")
resp = c.post("/api/settings", json={"download_location": str(absolute)})
r.check(
    "settings endpoint stores DOWNLOAD_LOCATION",
    resp.status_code == 200
    and app.dotenv_values(scratch_env)["DOWNLOAD_LOCATION"] == str(absolute),
    repr(app.dotenv_values(scratch_env).get("DOWNLOAD_LOCATION")),
)
r.check(
    "live route uses the new location",
    app.get_downloads_dir() == absolute,
    str(app.get_downloads_dir()),
)

listing = c.get("/api/downloads").get_json()
r.check("listing reads from the configured folder", isinstance(listing, list))
(absolute / "sample.mp3").write_text("x")
r.check(
    "new file appears in listing",
    any(f["name"] == "sample.mp3" for f in c.get("/api/downloads").get_json()),
)

# ══════════════════════════ storage endpoint ══════════════════════════════
storage = c.get("/api/storage").get_json()
for key in ("path", "total_gb", "free_gb", "used_gb", "percent_used", "exists", "writable"):
    r.check(f"storage provides {key}", key in storage, str(storage.get(key))[:60])
r.check(
    "free/total are GB-sized numbers",
    isinstance(storage["total_gb"], (int, float))
    and storage["total_gb"] > 0
    and isinstance(storage["free_gb"], (int, float))
    and storage["free_gb"] >= 0,
    f"{storage['free_gb']} free of {storage['total_gb']} GB",
)
# used+free may fall short of total: filesystems reserve blocks for root.
r.check(
    "used + free never exceeds total",
    storage["used_gb"] + storage["free_gb"] <= storage["total_gb"] + 0.05,
    f"{storage['used_gb']}+{storage['free_gb']} vs {storage['total_gb']}",
)
r.check(
    "percent_used within range", 0 <= storage["percent_used"] <= 100, str(storage["percent_used"])
)
r.check(
    "storage path is the configured downloads folder",
    storage["path"] == str(absolute),
    storage["path"],
)

# ══════════════════════════ URL scrubbing ═════════════════════════════════
cases = [
    (
        "https://www.youtube.com/watch?v=abc123&t=30s&si=xyz",
        "https://www.youtube.com/watch?v=abc123",
    ),
    (
        "https://youtu.be/abc123?si=deadbeef&t=1",
        "https://youtu.be/abc123?si=deadbeef",
    ),  # no & => untouched
    ("https://example.com/watch?v=abc123&", "https://example.com/watch?v=abc123"),
    ("  https://example.com/a?b=1&c=2  ", "https://example.com/a?b=1"),
    ("https://example.com/x", "https://example.com/x"),
    ("", ""),
]
for raw, expected in cases:
    got = app.scrub_url(raw, True)
    r.check(f"scrubs {raw[:38]!r}", got == expected, f"{got!r} != {expected!r}")

kept = app.scrub_url("https://example.com/watch?v=a&keep=me", False)
r.check("disabled keeps the full URL", kept == "https://example.com/watch?v=a&keep=me", kept)

app.set_env_value(scratch_env, "IGNORE_URL_PARAMETERS", "true")
r.check("setting defaults to true when absent", app.get_settings()["ignore_url_parameters"] is True)
app.set_env_value(scratch_env, "IGNORE_URL_PARAMETERS", "false")
r.check("setting can be turned off", app.get_settings()["ignore_url_parameters"] is False)
app.set_env_value(scratch_env, "IGNORE_URL_PARAMETERS", "true")

# /api/download refuses with a 400 when the configured yt-dlp cannot be found,
# which is the case in a release extract (bin/ ships empty). Point the scratch
# settings at a runnable binary if one exists anywhere, otherwise skip rather
# than dereferencing a job_id that was never issued.
candidate_bin = None
for name in ("yt-dlp", "yt-dlp.exe"):
    found_bin = ROOT / "bin" / name
    if found_bin.is_file():
        candidate_bin = str(found_bin)
        break
if candidate_bin is None:
    candidate_bin = shutil.which("yt-dlp") or shutil.which("yt-dlp.exe")
if candidate_bin:
    app.set_env_value(scratch_env, "YT_DLP_PATH", candidate_bin)
    job = c.post(
        "/api/download", json={"url": "https://example.invalid/watch?v=ID&junk=1"}
    ).get_json()
    status = c.get(f"/api/job/{job['job_id']}").get_json()
    r.check(
        "download job records the scrubbed URL",
        status["url"] == "https://example.invalid/watch?v=ID",
        status["url"],
    )
    r.check(
        "original URL retained for display",
        "junk=1" in status.get("original_url", ""),
        status.get("original_url"),
    )
    r.check("response reports that scrubbing happened", job.get("scrubbed") is True, str(job))
else:
    print("SKIP  no yt-dlp binary available - download scrubbing checks skipped")
    # The refusal itself is the correct behaviour and worth asserting anyway.
    refused = c.post("/api/download", json={"url": "https://example.invalid/watch?v=ID"})
    r.check(
        "missing yt-dlp produces an actionable 400 rather than a job",
        refused.status_code == 400 and "Binary Paths" in refused.get_json().get("error", ""),
        str(refused.get_json())[:120],
    )

# ══════════════════════════ conversion rules ══════════════════════════════
ffmpeg = shutil.which("ffmpeg")
ffprobe = shutil.which("ffprobe")
if not ffmpeg or not ffprobe:
    print("SKIP  ffmpeg/ffprobe not on PATH — conversion checks skipped")
else:
    dl = app.get_downloads_dir()
    # bin/ffmpeg is not shipped in the repo, so aim the scratch settings at the
    # system build for these checks.
    app.set_env_value(scratch_env, "FFMPEG_PATH", str(ffmpeg))
    src_mp3 = dl / "SoundTest.mp3"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-b:a",
            "128k",
            str(src_mp3),
        ],
        capture_output=True,
        timeout=120,
    )
    r.check("test fixture created", src_mp3.is_file())

    source_kbps = app._file_audio_bitrate(src_mp3, ffprobe)
    r.check(
        "source bitrate detected (~128k)",
        source_kbps and 110_000 <= source_kbps <= 140_000,
        str(source_kbps),
    )

    # Ask for 320k from a 128k source: must be capped at the source rate.
    resp = c.post(
        "/api/convert", json={"filename": "SoundTest.mp3", "format": "mp3", "bitrate": 320}
    ).get_json()
    r.check(
        "target bitrate capped at source",
        resp.get("target_bitrate_kbps") == round(source_kbps / 1000),
        f"{resp.get('target_bitrate_kbps')} kbps (source {round(source_kbps / 1000)})",
    )
    r.check("capping reported to the caller", resp.get("capped") is True, str(resp.get("capped")))
    r.check(
        "same-format output named with bitrate, not '_converted'",
        resp.get("output_file") == "SoundTest_128kbps.mp3",
        str(resp.get("output_file")),
    )
    job = c.get(f"/api/job/{resp['job_id']}").get_json()
    deadline = __import__("time").time() + 90
    while job["status"] not in ("completed", "failed") and __import__("time").time() < deadline:
        __import__("time").sleep(1)
        job = c.get(f"/api/job/{resp['job_id']}").get_json()
    r.check(
        "capped mp3 conversion completed", job["status"] == "completed", job.get("message", "")[:80]
    )

    out = dl / "SoundTest_128kbps.mp3"
    if out.is_file():
        out_kbps = app._file_audio_bitrate(out, ffprobe)
        r.check(
            "output really is ~128k, not inflated to 320k",
            out_kbps and 110_000 <= out_kbps <= 140_000,
            str(out_kbps),
        )

    # Different container: clean name, no suffix at all.
    resp2 = c.post("/api/convert", json={"filename": "SoundTest.mp3", "format": "flac"}).get_json()
    r.check("FLAC target supported", resp2.get("output_file") == "SoundTest.flac", str(resp2))
    r.check(
        "lossless target gets no bitrate",
        resp2.get("target_bitrate_kbps") is None,
        str(resp2.get("target_bitrate_kbps")),
    )
    job2 = c.get(f"/api/job/{resp2['job_id']}").get_json()
    deadline = __import__("time").time() + 90
    while job2["status"] not in ("completed", "failed") and __import__("time").time() < deadline:
        __import__("time").sleep(1)
        job2 = c.get(f"/api/job/{resp2['job_id']}").get_json()
    r.check(
        "FLAC conversion completed", job2["status"] == "completed", job2.get("message", "")[:80]
    )
    r.check("FLAC output written with clean name", (dl / "SoundTest.flac").is_file())

    # Collision handling: second mp3 export must not overwrite the first.
    resp3 = c.post("/api/convert", json={"filename": "SoundTest.mp3", "format": "flac"}).get_json()
    r.check(
        "existing target avoided, not overwritten",
        resp3.get("output_file") != "SoundTest.flac",
        str(resp3.get("output_file")),
    )

    # WAV extraction likewise lossless.
    resp4 = c.post("/api/convert", json={"filename": "SoundTest.mp3", "format": "wav"}).get_json()
    r.check(
        "WAV target supported and lossless",
        resp4.get("output_file") == "SoundTest.wav" and resp4.get("target_bitrate_kbps") is None,
        str(resp4),
    )

    # The last two conversions are still reading SoundTest.mp3 at this point. Windows will
    # not delete a file another process has open, so let them finish before cleaning up.
    deadline = time.time() + 90
    for pending in (resp3, resp4):
        while pending.get("job_id") and time.time() < deadline:
            state = c.get(f"/api/job/{pending['job_id']}").get_json() or {}
            if state.get("status") in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.5)

    for name in ("SoundTest.mp3", "SoundTest_128kbps.mp3", "SoundTest.flac", "SoundTest.wav"):
        unlink_retry(dl / name)
    leftovers = [p for p in dl.iterdir() if p.name.startswith("SoundTest")]
    for p in leftovers:
        unlink_retry(p)

# ═══════════════════ stopping a conversion (Stop button) ═══════════════
# The reported bug: the conversion card's × removed the UI while ffmpeg kept encoding,
# leaving the user with no control and an unfinished file in downloads/. Cancellation is
# therefore asserted end to end against a stub ffmpeg that writes a partial output and then
# sleeps - host-independent, so it behaves identically on Windows and Linux.
_stub_dir = scratch_dir()
_stub_script = _stub_dir / "slow-ffmpeg.py"
_stub_script.write_text(
    "import os, sys, time\n"
    "out = sys.argv[-1]\n"
    "print('frame=  120 fps=30 q=28.0 size=     512KiB time=00:00:04.00 bitrate=1048.5kbits/s speed=0.4x')\n"
    "print('frame=  240 fps=30 q=28.0 size=    1024KiB time=00:00:08.00 bitrate=1048.5kbits/s speed=0.4x')\n"
    "sys.stdout.flush()\n"
    "open(out, 'wb').write(b'PARTIAL-ENCODE' * 64)\n"
    "time.sleep(float(os.environ.get('STUB_SLEEP', '30')))\n",
    encoding="utf-8",
)
if os.name == "nt":
    _stub_bin = _stub_dir / "slow-ffmpeg.cmd"
    _stub_bin.write_text(
        f'@echo off\r\n"{sys.executable}" "{_stub_script}" %*\r\n', encoding="utf-8"
    )
else:
    _stub_bin = _stub_dir / "slow-ffmpeg"
    _stub_bin.write_text(
        f'#!/bin/sh\nexec {json.dumps(sys.executable)} {json.dumps(str(_stub_script))} "$@"\n',
        encoding="utf-8",
    )
    app._chmod_exec(_stub_bin)
r.check("stub ffmpeg is runnable", _stub_bin.is_file() and os.access(_stub_bin, os.X_OK))

_stop_dl = app.get_downloads_dir()
_stop_src = _stop_dl / "StopMe.mp4"
_stop_src.write_bytes(b"real source file, never touched by a stop")
_good_ffmpeg2 = app.dotenv_values(scratch_env).get("FFMPEG_PATH")
app.set_env_value(scratch_env, "FFMPEG_PATH", str(_stub_bin))
try:
    started = c.post("/api/convert", json={"filename": "StopMe.mp4", "format": "mp4"}).get_json()
    stop_job = started.get("job_id")
    stop_out = _stop_dl / started.get("output_file", "")

    _deadline = time.time() + 25
    job_now = c.get(f"/api/job/{stop_job}").get_json()
    while job_now.get("status") != "running" and time.time() < _deadline:
        time.sleep(0.2)
        job_now = c.get(f"/api/job/{stop_job}").get_json()
    r.check(
        "conversion job is running",
        job_now.get("status") == "running",
        f"{str(started)[:120]} -> {str(job_now)[:80]}",
    )

    # The partial output has to be there before Stop means anything.
    _deadline = time.time() + 25
    while not stop_out.is_file() and time.time() < _deadline:
        time.sleep(0.2)
    r.check("unfinished output exists before Stop", stop_out.is_file(), str(stop_out.name))

    stopped = c.post(f"/api/cancel/{stop_job}")
    body = stopped.get_json()
    r.check(
        "Stop answers 200 with a cancelled outcome",
        stopped.status_code == 200 and body.get("outcome") == "cancelled",
        str(body)[:140],
    )
    r.check(
        "Stop names the file it deleted",
        body.get("removed_files") == [stop_out.name],
        str(body.get("removed_files")),
    )
    r.check("unfinished output is gone after Stop", not stop_out.exists())
    r.check("the converted-from file survives Stop", _stop_src.is_file())

    job_after = c.get(f"/api/job/{stop_job}").get_json()
    r.check(
        "job reports cancelled",
        job_after.get("status") == "cancelled",
        str(job_after.get("status")),
    )
    r.check(
        "cancel message explains the cleanup",
        "deleted" in (job_after.get("message") or ""),
        str(job_after.get("message"))[:90],
    )
    # The worker thread drops its handle just after the process dies, which can land a moment
    # after Stop has already answered; poll briefly instead of racing it.
    for _ in range(100):
        if stop_job not in app.app.job_processes:
            break
        time.sleep(0.05)
    r.check(
        "no live process handle left behind",
        stop_job not in app.app.job_processes,
        str(list(app.app.job_processes)),
    )

    # The worker thread must not resurrect the job it was told to abandon.
    time.sleep(2)
    job_later = c.get(f"/api/job/{stop_job}").get_json()
    r.check(
        "cancelled job does not flip back to completed",
        job_later.get("status") == "cancelled",
        str(job_later.get("status")),
    )

    # Idempotent: a second Stop reports the same verdict and deletes nothing further.
    again = c.post(f"/api/cancel/{stop_job}")
    r.check("second Stop is not an error", again.status_code == 200, str(again.status_code))
    r.check(
        "second Stop reports it already ended",
        again.get_json().get("outcome") == "finished",
        str(again.get_json())[:100],
    )

    missing = c.post("/api/cancel/zznotajob")
    r.check(
        "unknown job gives 404 rather than pretending to stop",
        missing.status_code == 404,
        str(missing.status_code),
    )

    # A finished conversion keeps its file - Stop is for interrupted work only.
    kept = _stop_dl / "AlreadyDone.mp4"
    kept.write_bytes(b"complete file")
    app.app.job_tracker["keepme1"] = {
        "job_id": "keepme1",
        "status": "completed",
        "is_convert": True,
        "output_file": "AlreadyDone.mp4",
    }
    kept_resp = c.post("/api/cancel/keepme1")
    r.check(
        "a completed job's output is left alone",
        kept_resp.status_code == 200
        and kept.is_file()
        and kept_resp.get_json().get("removed_files") == [],
        str(kept_resp.get_json())[:120],
    )

    # Downloads have no Stop yet; saying so beats silently doing nothing.
    app.app.job_tracker["dljob9"] = {"job_id": "dljob9", "status": "running"}
    dl_stop = c.post("/api/cancel/dljob9")
    r.check(
        "a download job refuses Stop with 409 and an explanation",
        dl_stop.status_code == 409 and "conversions" in dl_stop.get_json().get("error", ""),
        str(dl_stop.get_json())[:120],
    )

    # The deleted name must stay inside downloads/: output_file is server-chosen, but a
    # traversal there would delete arbitrary files behind a Stop button. Use a sentinel so
    # the check does not depend on which documents a given archive ships.
    escape_target = app.get_downloads_dir().parent / "stop-escape-sentinel.txt"
    escape_target.write_text("must survive", encoding="utf-8")
    app.app.job_tracker["escjob"] = {
        "job_id": "escjob",
        "status": "running",
        "is_convert": True,
        "output_file": "../HANDOFF.md",
    }
    esc = c.post("/api/cancel/escjob")
    r.check(
        "Stop cannot delete outside downloads/",
        esc.status_code == 200
        and esc.get_json().get("removed_files") == []
        and escape_target.is_file(),
        str(esc.get_json())[:120],
    )
finally:
    app.set_env_value(scratch_env, "FFMPEG_PATH", _good_ffmpeg2)
    for leftover in list(_stop_dl.iterdir()):
        if leftover.name.startswith("StopMe") or leftover.name == "AlreadyDone.mp4":
            leftover.unlink(missing_ok=True)
    _stop_src.unlink(missing_ok=True)
    (app.get_downloads_dir().parent / "stop-escape-sentinel.txt").unlink(missing_ok=True)


# A bad FFmpeg path must produce an actionable message, not a bare errno string.
# The file has to exist first, otherwise the 404 for a missing input short-circuits.
good_ffmpeg = app.dotenv_values(scratch_env).get("FFMPEG_PATH")
preflight_file = app.get_downloads_dir() / "PreflightCheck.mp3"
preflight_file.write_text("x")
try:
    app.set_env_value(scratch_env, "FFMPEG_PATH", str(Path(good_ffmpeg).parent / "nope-not-here"))
    resp = c.post("/api/convert", json={"filename": "PreflightCheck.mp3", "format": "mp3"})
    body = resp.get_json()
    r.check(
        "missing ffmpeg gives an actionable 400",
        resp.status_code == 400 and "Binary Paths" in body.get("error", ""),
        str(body)[:140],
    )
finally:
    preflight_file.unlink(missing_ok=True)
    app.set_env_value(scratch_env, "FFMPEG_PATH", good_ffmpeg)

bad_ytdlp = app.dotenv_values(scratch_env).get("YT_DLP_PATH")
app.set_env_value(scratch_env, "YT_DLP_PATH", "bin/definitely-missing")
resp = c.post("/api/download", json={"url": "https://example.com/watch?v=x"})
r.check(
    "missing yt-dlp gives an actionable 400 on download",
    resp.status_code == 400 and "not found" in resp.get_json().get("error", ""),
    str(resp.get_json())[:120],
)
resp = c.post("/api/play", json={"url": "https://example.com/watch?v=x"})
r.check(
    "missing yt-dlp gives an actionable 400 on play", resp.status_code == 400, str(resp.status_code)
)
app.set_env_value(scratch_env, "YT_DLP_PATH", bad_ytdlp)

app.ENV_PATH = real_env

# ══════════════════════════ host / port / caching ════════════════════════
# This section WRITES settings, so it must run against the scratch .env. It was
# originally placed after ENV_PATH was restored, which meant it edited the
# project's real .env - hence the explicit swap plus the byte-comparison guard
# at the bottom of this file.
app.ENV_PATH = scratch_env
net = c.get("/api/network").get_json()
for key in (
    "configured_host",
    "configured_port",
    "bound_to_one_interface",
    "urls_to_try",
    "lan_addresses",
):
    r.check(f"network provides {key}", key in net, str(net.get(key))[:40])
r.check(
    "port comes back as an int",
    isinstance(net["configured_port"], int),
    str(net["configured_port"]),
)

# Restoring HOST/PORT below reads the project file, which does not exist in a
# fresh extract; guard it rather than assuming.
_real_for_restore = real_config if real_config is not None else scratch_env
original_host = app.dotenv_values(scratch_env).get("HOST")
c.post("/api/settings", json={"host": "0.0.0.0", "port": "5001"})
saved = app.dotenv_values(scratch_env)
r.check(
    "HOST saved from Settings, double-quoted",
    saved.get("HOST") == "0.0.0.0",
    repr(saved.get("HOST")),
)
r.check("PORT saved from Settings", saved.get("PORT") == "5001", repr(saved.get("PORT")))
r.check(
    "settings echo host/port",
    (lambda st: st["host"] == "0.0.0.0" and st["port"] == 5001)(app.get_settings()),
    str(app.get_settings().get("port")),
)
hp_host, hp_port = app._host_port({"HOST": "0.0.0.0", "PORT": "not-a-number"})
r.check(
    "junk PORT falls back to 5000 instead of crashing",
    hp_port == 5000 and hp_host == "0.0.0.0",
    f"{hp_host}:{hp_port}",
)
blank_host, _ = app._host_port({"HOST": '""'})
r.check("blank HOST keeps the localhost default", blank_host == "127.0.0.1", blank_host)
if original_host is not None:
    app.set_env_value(scratch_env, "HOST", original_host)
    app.set_env_value(scratch_env, "PORT", app.dotenv_values(_real_for_restore).get("PORT", "5000"))
app.ENV_PATH = real_env

# Stale cached assets made the About page render blank on Windows: the page and
# its assets must never be served from cache without revalidation.
page = c.get("/")
r.check(
    "HTML asks browsers to revalidate",
    "no-cache" in page.headers.get("Cache-Control", ""),
    page.headers.get("Cache-Control"),
)
asset = c.get("/static/js/app.js")
r.check(
    "static assets ask browsers to revalidate",
    "no-cache" in asset.headers.get("Cache-Control", ""),
    asset.headers.get("Cache-Control"),
)
api = c.get("/api/version")
r.check(
    "API responses are not cached",
    api.headers.get("Cache-Control") == "no-store",
    str(api.headers.get("Cache-Control")),
)
# The tab icon has to be servable, not just referenced: an <link> at a path Flask
# never serves is a 404 the browser swallows silently and the tab stays blank.
for icon in ("/static/img/favicon.svg", "/static/img/favicon.ico"):
    got = c.get(icon)
    r.check(
        f"favicon asset {icon} is served",
        got.status_code == 200 and len(got.get_data()) > 0,
        f"{got.status_code} {got.content_type}",
    )
    r.check(
        f"favicon asset {icon} revalidates like the rest of the UI",
        "no-cache" in got.headers.get("Cache-Control", ""),
        got.headers.get("Cache-Control"),
    )
body = page.get_data(as_text=True)
r.check(
    "assets are cache-busted with the version",
    f"style.css?v={app.yt_dlp_portal.__version__}" in body
    and f"app.js?v={app.yt_dlp_portal.__version__}" in body,
    "query strings present",
)
# An icon without a version query is the one asset an upgrade could leave stale on
# disk, which is exactly the failure mode that hid the About page last time.
r.check(
    "favicon links are cache-busted with the version too",
    body.count(f"favicon.svg?v={app.yt_dlp_portal.__version__}") == 1
    and f"favicon.ico?v={app.yt_dlp_portal.__version__}" in body,
    str([ln for ln in body.splitlines() if "icon" in ln][:3]),
)
r.check(
    "Settings page exposes HOST and PORT fields",
    'id="setting-host"' in body and 'id="setting-port"' in body and 'id="network-panel"' in body,
)

# ══════════════════════════ identity endpoints ════════════════════════════
version = c.get("/api/version").get_json()
r.check(
    "version endpoint renamed",
    version["name"] == "yt-dlp-portal" and version["title"] == "yt-dlp Portal",
    str(version),
)

about = c.get("/api/about").get_json()
r.check(
    "about: repo url",
    about["repo_url"] == "https://github.com/madmickstar/yt-dlp-portal",
    about["repo_url"],
)
r.check(
    "about: version matches package",
    about["version"] == app.yt_dlp_portal.__version__,
    str(about.get("version")),
)

# Release hygiene: single-source version must be valid semver and documented.
import re as _re

_ver = app.yt_dlp_portal.__version__
r.check("version is a valid semver string", bool(_re.fullmatch(r"\d+\.\d+\.\d+", _ver or "")), _ver)
r.check(
    "CHANGELOG documents this version",
    f"[{_ver}]" in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"),
    _ver,
)
# Repository references must all name the real repo. This release is where the last
# placeholders went: CHANGELOG's compare links read `github.com/<user>/...`, README's clone
# command said `<your-user>`, and pyproject.toml declared an author called "User". A shipped
# document pointing at a repository that does not exist is a broken install instruction.
_repo = "https://github.com/madmickstar/yt-dlp-portal"
_readme = (ROOT / "README.md").read_text(encoding="utf-8")
_changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
_install = (ROOT / "docs" / "install-linux.md").read_text(encoding="utf-8")
_pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
_unit = (ROOT / "systemd" / "yt-dlp-portal.service").read_text(encoding="utf-8")
r.check(
    "no shipped document carries a placeholder repository URL",
    not _re.search(r"github\.com/[^/\s)\]\"']*<", _readme + _changelog + _install),
    str(_re.findall(r"github\.com/[^/\s)\]\"']*<", _readme + _changelog + _install)),
)
r.check(
    "README, the install guide and the systemd unit all name the real repository",
    _repo in _readme and _repo in _install and _repo in _unit,
    str(
        [
            name
            for name, ok in (
                ("README", _repo in _readme),
                ("install-linux", _repo in _install),
                ("unit", _repo in _unit),
            )
            if not ok
        ]
    ),
)
r.check(
    "CHANGELOG's link block compares against the real repository",
    f"[0.6.1]: {_repo}/compare/" in _changelog and f"{_repo}/compare/v0.6.0...v0.6.1" in _changelog,
    [ln for ln in _changelog.splitlines() if ln.startswith("[0.6")][:2],
)
r.check(
    "pyproject declares a real author, not the word 'User'",
    '{name = "User"}' not in _pyproject and "madmickstar" in _pyproject,
)
# Item from the release brief: the README credited its styling to another project. That
# attribution is documentation only - no stylesheet depends on it - so guard the text.
r.check(
    "README does not credit its styling to another project",
    "Strata" not in _readme,
    [ln for ln in _readme.splitlines() if "Strata" in ln],
)

_portable = []
for rel in (
    "src/yt_dlp_portal/app.py",
    "src/yt_dlp_portal/static/js/app.js",
    "pyproject.toml",
    "systemd/yt-dlp-portal.service",
    "docs/install-linux.md",
):
    if "home/user/" in (ROOT / rel).read_text(encoding="utf-8", errors="ignore"):
        _portable.append(rel)
r.check("no shipped file hardcodes an absolute checkout path", not _portable, str(_portable))

# The systemd story is one fixed unit plus a howto - no installer script, no
# __PLACEHOLDER__ template. A placeholder left behind means the unit was never
# actually made copy-and-run.
service = (ROOT / "systemd" / "yt-dlp-portal.service").read_text(encoding="utf-8")
r.check("systemd unit ships", (ROOT / "systemd" / "yt-dlp-portal.service").is_file())
r.check(
    "systemd unit is fixed, not a template",
    "__PROJECT_DIR__" not in service
    and "__VENV_DIR__" not in service
    and "__USER_BLOCK__" not in service,
    str([w for w in ("__PROJECT_DIR__", "__VENV_DIR__", "__USER_BLOCK__") if w in service]),
)
r.check(
    "systemd unit installs the package, not an editable checkout",
    "/opt/yt-dlp-portal/.venv/bin/yt-dlp-portal" in service
    and "pip install -e" not in (ROOT / "docs" / "install-linux.md").read_text(encoding="utf-8"),
)
r.check(
    "systemd unit pins the project root it needs before .env can be found",
    "Environment=YT_DLP_PORTAL_ROOT=/opt/yt-dlp-portal" in service
    and "WorkingDirectory=/opt/yt-dlp-portal" in service,
)
# A comment may *mention* PrivateDevices to explain why it is absent, so check the
# directives themselves: no uncommented PrivateDevices= line may survive.
_active = [
    ln.strip() for ln in service.splitlines() if ln.strip() and not ln.lstrip().startswith("#")
]
r.check(
    "systemd unit keeps the GPU reachable for hardware encoding",
    not any(ln.startswith("PrivateDevices") for ln in _active)
    and "ReadWritePaths=/opt/yt-dlp-portal" in service,
    str([ln for ln in _active if ln.startswith("PrivateDevices")]),
)
r.check(
    "no installer script is shipped",
    not (ROOT / "scripts" / "install-service.sh").exists()
    and not (ROOT / "scripts" / "yt-dlp-portal.service.template").exists(),
)
r.check(
    "install howto covers the account, the unit copy and verification",
    all(
        s in (ROOT / "docs" / "install-linux.md").read_text(encoding="utf-8")
        for s in (
            "useradd --system --no-create-home",
            "chown yt-dlp-portal:yt-dlp-portal -R /opt/yt-dlp-portal",
            "cp /opt/yt-dlp-portal/systemd/yt-dlp-portal.service",
            "systemd-analyze verify",
        )
    ),
)

# Packaging must work for a NON-editable install, which is what the systemd unit does.
# `dynamic = ["version"]` has to sit inside [project]; a later [project.*] table swallows
# it and setuptools then demands a literal version, so `pip install <dir>` dies while
# `pip install -e .` (what every dev here runs) never notices.
_pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
_project_table = _pyproject.split("[project.optional-dependencies]")[0]
r.check(
    "pyproject declares dynamic version inside [project]",
    'dynamic = ["version"]' in _project_table,
    "dynamic must precede every [project.*] table or non-editable installs fail",
)
r.check(
    "package data ships templates and static for a real install",
    "templates/**/*" in _pyproject and "static/**/*" in _pyproject,
)
r.check("about: licence present", about["license"] == "MIT", str(about.get("license")))
r.check(
    "about: module versions listed",
    all(k in about["modules"] for k in ("flask", "python-dotenv", "werkzeug")),
    str(about["modules"]),
)
r.check(
    "about: python + platform listed",
    bool(about["python"]) and bool(about["system"]["os"]),
    str(about["system"]),
)
r.check(
    "about: paths listed",
    all(k in about["paths"] for k in ("project_root", "downloads", "env_file")),
    str(about["paths"]),
)
r.check(
    "about: storage included",
    about["storage"]["total_gb"] is not None,
    str(about["storage"].get("total_gb")),
)
r.check(
    "about: node minimum surfaced",
    about["min_node_version"] == "22.0.0",
    str(about["min_node_version"]),
)

# --- About: binaries + hardware status blocks ---------------------------------
# The point of the remake is that these two questions are answerable on the page.
# Each row must carry a version and the path it tried, because "missing" alone sends
# the user hunting when naming the path answers the question where they stand.
binaries = about["binaries"]
r.check(
    "about: binaries listed for yt-dlp, FFmpeg and Node.js",
    all(k in binaries for k in ("yt_dlp", "ffmpeg", "nodejs")),
    str(sorted(binaries)),
)
r.check(
    "about: every binary row has label/configured/resolved/found/note keys",
    all(
        {"label", "configured", "resolved", "found", "note", "version"} <= set(row)
        for row in binaries.values()
    ),
    str({k: sorted(v) for k, v in binaries.items()}),
)
_unnamed = {
    key: row["note"]
    for key, row in binaries.items()
    # A missing tool must name the location that was tried; a bare "missing" is what
    # made people rebuild the app instead of fixing the path.
    if not row["found"] and row["resolved"] and row["resolved"] not in row["note"]
}
r.check(
    "about: a binary that was not found names the path it tried",
    not _unnamed,
    str(_unnamed) or str({k: v["note"] for k, v in binaries.items() if not v["found"]}),
)
r.check(
    "about: node row reports whether it meets the minimum",
    "meets_minimum" in binaries["nodejs"] and binaries["nodejs"]["min_version"] == "22.0.0",
    str(binaries["nodejs"]),
)
r.check(
    "about: hardware status included without probing",
    about["hardware"]["status"] in ("idle", "ready", "probing", "failed"),
    str(about["hardware"].get("status")),
)
# Diagnostics endpoints must exist and answer, or a remote blank page stays a mystery.
diag = c.get("/api/diag")
r.check("/api/diag responds", diag.status_code == 200, str(diag.status_code))
dj = diag.get_json()
for key in (
    "version",
    "python",
    "os",
    "project_root",
    "env_file",
    "env_found",
    "stray_env_txt",
    "downloads",
    "storage",
    "network",
    "assets",
    "started_at",
    "pid",
):
    r.check(f"diag provides {key}", key in dj, str(dj.get(key))[:44])
r.check(
    "diag asset stamps are populated",
    all(
        (dj.get("assets") or {}).get(k)
        for k in ("index_html", "app_js", "style_css", "favicon_svg")
    ),
    str(dj.get("assets")),
)
# /api/diag carries the same tool facts, so a pasted diagnostic and the About page
# cannot disagree about whether a binary is there.
r.check(
    "diag provides the same binaries block as about",
    "binaries" in dj and set(dj["binaries"]) == set(about["binaries"]),
    str(sorted((dj.get("binaries") or {}).keys())),
)
r.check(
    "diag version matches package",
    dj.get("version") == _ver if (_ver := app.yt_dlp_portal.__version__) else False,
    str(dj.get("version")),
)
# No standalone diagnostic script ships: /api/diag above is the diagnostic, and it
# is what the About page's own failure path calls. Guard that nothing reintroduces a
# scripts/ directory.
r.check(
    "no scripts/ directory ships",
    not (ROOT / "scripts").exists(),
    str(
        sorted(p.name for p in (ROOT / "scripts").iterdir()) if (ROOT / "scripts").exists() else []
    ),
)

updates = c.get("/api/updates").get_json()
r.check(
    "binaries payload still exposes resolved paths",
    "resolved" in updates["yt_dlp"] and "resolved" in updates["nodejs"],
    str(updates["yt_dlp"].get("resolved")),
)

# Frontend wiring (static assertions so a missing element fails loudly)
tpl = (ROOT / "src" / "yt_dlp_portal" / "templates" / "index.html").read_text(encoding="utf-8")
js = (ROOT / "src" / "yt_dlp_portal" / "static" / "js" / "app.js").read_text(encoding="utf-8")
css = (ROOT / "src" / "yt_dlp_portal" / "static" / "css" / "style.css").read_text(encoding="utf-8")

r.check("template: header version badge removed", "header-version" not in tpl)
r.check("template: footer version kept", 'id="app-version"' in tpl)
r.check("template: About nav + page", 'data-page="about"' in tpl and 'id="page-about"' in tpl)
r.check(
    "template: audio bulk bar exists",
    'id="audio-bulk-actions"' in tpl and 'id="audio-bulk-delete-btn"' in tpl,
)
r.check("template: download location field", 'id="setting-download-location"' in tpl)
r.check("template: scrub toggle", 'id="setting-scrub-url"' in tpl)
# The favicon is the sidebar triangle, so the two must stay the same shape - a
# different "5 3 19 12 5 21" on one side means someone renamed the brand on one.
_TRIANGLE = 'points="5 3 19 12 5 21 5 3"'
_ICON_FILE = ROOT / "src" / "yt_dlp_portal" / "static" / "img" / "favicon.svg"
r.check(
    "template: favicon declared as SVG with an ICO fallback",
    'rel="icon" type="image/svg+xml"' in tpl and 'rel="alternate icon"' in tpl,
    str([ln.strip() for ln in tpl.splitlines() if "favicon" in ln][:1]),
)
r.check(
    "the favicon is the sidebar triangle, not a new shape",
    tpl.count(_TRIANGLE) == 1 and _TRIANGLE in _ICON_FILE.read_text(encoding="utf-8"),
    "same polygon in the sidebar logo and the icon file",
)
# Order on the Download page: URL, then the options, then the button that acts on
# them. Position checks read the template as the browser reads it - top to bottom.
_url_at = tpl.index('id="url-input"')
_post_at = tpl.index('id="postprocessor-select"')
_btn_at = tpl.index('id="start-btn"')
r.check(
    "download page: Start Download sits after the options, not under the URL",
    _url_at < _post_at < _btn_at,
    f"url@{_url_at} postproc@{_post_at} btn@{_btn_at}",
)
r.check(
    "download page: the button is still inside the same card as the URL",
    _btn_at < tpl.index('<div id="progress-area"'),
    "no second card split between the settings and the button",
)
r.check("template: confirm modal", 'id="confirm-modal"' in tpl and 'id="confirm-file-list"' in tpl)

# Structural integrity of the template. An unclosed </section> once nested the About
# page INSIDE Settings, so activating About hid its own ancestor and the page rendered
# blank on every machine - invisible to a class-based check, obvious to a parser.
from html.parser import HTMLParser

_VOID = {
    "meta",
    "link",
    "br",
    "hr",
    "img",
    "input",
    "source",
    "area",
    "base",
    "col",
    "embed",
    "param",
    "track",
    "wbr",
}


class _Ancestry(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = []
        self.pages = {}
        self.problems = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag not in _VOID:
            self.stack.append((tag, d.get("id")))
        if tag == "section" and str(d.get("id", "")).startswith("page-"):
            self.pages[d["id"]] = [t for t, _ in self.stack[:-1]]

    def handle_endtag(self, tag):
        if tag in _VOID:
            return
        if not self.stack:
            self.problems.append(f"stray </{tag}>")
            return
        top = self.stack[-1][0]
        if top != tag:
            self.problems.append(f"</{tag}> closes over unclosed <{top}>")
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i]
                break


_a = _Ancestry()
_a.feed(tpl)
_expected_pages = {
    "page-download",
    "page-videos",
    "page-audio",
    "page-settings",
    "page-about",
    "page-logs",
}
r.check(
    "every page section is a direct child of <main>",
    set(_a.pages) == _expected_pages
    and all(par == ["html", "body", "main"] for par in _a.pages.values()),
    str({k: "/".join(v) for k, v in _a.pages.items() if v != ["html", "body", "main"]}),
)
r.check(
    "template has no unclosed or mismatched tags",
    not _a.problems and not _a.stack,
    f"{_a.problems[:2]} open={_a.stack[:3]}",
)
r.check(
    "nav items and page sections match one-to-one",
    {m.group(1) for m in _re.finditer(r'data-page="([a-z]+)"', tpl)}
    == {p[5:] for p in _expected_pages},
    "nav targets resolve",
)
# The Binaries menu was removed (0.6.4): About's Binaries card is the only place these
# verdicts are shown, so the updating guidance moved into that card rather than dying with
# the page. Guard both halves - gone here, present there.
r.check(
    "template: the Binaries menu and its page are gone",
    'data-page="updates"' not in tpl
    and 'id="page-updates"' not in tpl
    and 'id="updates-status"' not in tpl
    and 'id="refresh-updates-btn"' not in tpl,
    [ln.strip() for ln in tpl.splitlines() if "updates" in ln][:2],
)
r.check(
    "js: nothing survives of the Binaries page renderer",
    "loadUpdates" not in js and "updates-status" not in js and "refresh-updates-btn" not in js,
    [ln.strip() for ln in js.splitlines() if "pdate" in ln][:2],
)
r.check(
    "css: no styling left behind for the removed Binaries grid",
    ".updates-grid" not in css
    and ".update-item" not in css
    and ".status-dot" not in css
    and ".binaries-note" not in css,
    [ln.strip() for ln in css.splitlines() if ".update" in ln or ".status-" in ln][:2],
)
r.check(
    "template: About's Binaries card carries the updating guidance",
    "Updating a tool" in tpl or "To update a" in tpl,
    [ln.strip() for ln in tpl.splitlines() if "winget" in ln][:1],
)
r.check("js: no native confirm() left", "if (!confirm(" not in js)
r.check(
    "js: single delete handler per button",
    js.count("addEventListener('click', () => {\n  deleteWithConfirmation") == 2,
)
r.check("js: update-binary UI gone", "btn-update" not in js and "/api/update-binary" not in js)
r.check("js: FLAC offered on Videos menu", 'data-format="flac"' in js)
r.check(
    "js: bitrate column helper wired",
    "fetchBitrates" in js and 'audio-bitrate">${formatBitrate(bitrate)}' in js,
)
# Since the queue (0.6.5) the log is only ever written from the server's snapshot of the
# current job, so a click or a page switch cannot blank it; 'Starting…' is just the
# placeholder for a job that has produced no output yet.
r.check(
    "js: log written only from the queue snapshot",
    js.count("|| 'Starting…'") == 1 and js.count("textContent = 'Starting…'") == 0,
)
r.check("css: log area preserves newlines", "white-space: pre-wrap" in css)
r.check("js: About page renders binding rows", "Serving now" in js and "Configured bind" in js)
r.check(
    "js: Settings reads and writes HOST/PORT",
    "$('#setting-host')" in js and "$('#setting-port')" in js and "host:" in js,
)
# One message covers both startup-only groups, naming whichever changed.
r.check(
    "js: restart is flagged when HOST/PORT or logging change",
    "restart the app to apply" in js
    and "'HOST/PORT'" in js
    and "logging" in js
    and "loggingChanged" in js,
)
r.check("js: firewall hint offered for 0.0.0.0", "Windows Defender Firewall" in js)
r.check(
    "js: About reports its own failure instead of rendering blank",
    "About could not load" in js and "/api/diag" in js,
)
r.check("js: About rejects non-JSON responses explicitly", "unexpected response type" in js)
r.check("css: error panel styled", ".about-error" in css)

# The remade About page: identity at the top, then binaries status, then hardware
# encoding. A row is only green when the thing ran and answered, so the pill classes
# have to exist and the renderer has to use all three states.
r.check(
    "template: About hero carries name, version and licence",
    'id="about-name"' in tpl and 'id="about-version"' in tpl and 'id="about-license"' in tpl,
)
r.check(
    "template: About has separate binaries and hardware status blocks",
    'id="about-binaries"' in tpl and 'id="about-hardware"' in tpl,
)
# About is a status page, not a control panel (0.6.4): its hardware card shows what is
# already known and nothing on it may start test encodes. Detection belongs to Settings.
r.check(
    "template: About carries no Test-encoders button",
    'id="about-hw-test"' not in tpl and "Test encoders" not in tpl,
    [ln.strip() for ln in tpl.splitlines() if "encoder" in ln.lower()][:2],
)
# The pointer sits in the card's own note, which precedes the status list.
_hw_card = _re.search(r'<h2 class="about-section-title">Hardware encoding</h2>[\s\S]{0,700}', tpl)
r.check(
    "template: About names where detection is actually started",
    _hw_card is not None and "Re-detect" in _hw_card.group(0),
    (_hw_card.group(0)[:180] if _hw_card else "no Hardware encoding card found"),
)
r.check(
    "js: About renders detected / not detected / not-usable states",
    "status-ok" in js
    and "status-bad" in js
    and "status-warn" in js
    and "detected" in js
    and "not detected" in js,
)
r.check(
    "css: status pills styled green, red and amber",
    ".status-ok" in css and ".status-bad" in css and ".status-warn" in css,
)
r.check(
    "js: About renders the binaries block from /api/about",
    "renderAboutBinaries" in js and "a.binaries" in js,
)
# The only hardware request About makes is a read. `?refresh=1` survives in app.js solely
# for Settings' Re-detect, so the guard is that no About code path asks for one.
r.check(
    "js: About renders hardware status read-only (probe=0) and never asks for a probe",
    "renderAboutHardware" in js
    and "/api/hardware?probe=0" in js
    and "about-hw-test" not in js
    and "pollAboutHardware" in js,
    [ln.strip() for ln in js.splitlines() if "refresh=1" in ln][:2],
)
# Slice the function itself rather than a fixed window, so the guard reads exactly the
# renderer and not the polling helper that follows it.
_fn_at = js.find("function renderAboutHardware")
_next_at = js.find("async function pollAboutHardware", _fn_at)
_about_block = js[_fn_at:_next_at] if _fn_at != -1 and _next_at != -1 else ""
r.check(
    "js: renderAboutHardware holds no button handling and sends no request",
    _about_block
    and "getElementById('about-hw-test')" not in _about_block
    and "addEventListener" not in _about_block
    and "fetch(" not in _about_block
    and "safeJson" not in _about_block
    and "refresh" not in _about_block,
    f"{len(_about_block)} chars, refresh={_about_block.count('refresh')}",
)
# The untested case must be amber, not green and not red: nothing has been measured,
# so the page is not entitled to a verdict. Extract that branch and check its state.
_idle_branch = _re.search(r"data\.status === 'idle'[\s\S]{0,320}", js)
r.check(
    "js: About says 'not tested yet' instead of inventing a verdict",
    _idle_branch is not None
    and "Not tested on this machine yet" in _idle_branch.group(0)
    and "state: 'warn'" in _idle_branch.group(0),
    (_idle_branch.group(0)[:120] if _idle_branch else "no idle branch found"),
)
# Node present but too old is the other middle case - a green 'detected' there would
# be a lie about YouTube extraction.
r.check(
    "js: a Node that is present but too old renders as not usable",
    "meets_minimum === false ? 'warn'" in js,
)

# Frontend wiring: the tray is the only conversion window, it lives on Videos, and Stop exists.
r.check(
    "template: Videos page carries a conversion tray",
    'id="conversion-tray"' in tpl and 'id="conversion-tray-rows"' in tpl,
)
_tpl_vid = _re.search(r'id="page-videos"[\s\S]{0,1200}', tpl)
r.check(
    "template: the tray sits on the Videos page (the screen conversions are started from)",
    _tpl_vid is not None and 'id="conversion-tray"' in _tpl_vid.group(0),
)
_tpl_dl = _re.search(r'id="page-download"[\s\S]{0,900}', tpl)
r.check(
    "template: the tray is not duplicated on the Download page",
    _tpl_dl is not None and 'id="conversion-tray"' not in _tpl_dl.group(0),
)
r.check("js: Stop posts to /api/cancel", "/api/cancel/" in js and "stopConversion" in js)
r.check(
    "js: the tray row is created when the job starts, not after a popup is closed",
    _re.search(r"function showConversionProgress[\s\S]{0,900}?addTrayRow\(job\)", js) is not None,
)
r.check(
    "js: there is no second conversion window - the floating card is gone",
    "openConversionCard" not in js
    and "collapseConversionCard" not in js
    and "conversion-card" not in js
    and "job.card" not in js,
)
r.check(
    "js: jobs live in a registry, not in a DOM node an × can orphan",
    "conversionJobs" in js and ".delete(job.id)" in js,
)
# The control on a row is one button, not two: Stop while the encode runs, Close when it
# does not. A red "Stop" beside a finished job offers something that cannot happen.
r.check(
    "js: a row has one control rendered as Stop, built in addTrayRow",
    _re.search(r"function addTrayRow\([\s\S]{0,900}?conversion-action[^<]*>Stop<", js) is not None,
    "no single Stop control in addTrayRow",
)
r.check(
    "js: updateTrayRow relabels that same control Close once the job is finished",
    _re.search(r"function updateTrayRow\([\s\S]{0,1400}?active \? 'Stop' : 'Close'", js)
    is not None,
    "updateTrayRow does not switch Stop/Close",
)
r.check(
    "js: the control's handler routes on job state, so a finished row cannot be 'stopped'",
    _re.search(
        r"addEventListener\('click', \(\) => \{\s*if \(conversionJobActive\(job\)\) "
        r"stopConversion\(job\); else dismissConversion\(job\);",
        js,
    )
    is not None,
    "handler does not route Stop/Close on job state",
)
r.check("js: no second dismiss button survives beside it", "conversion-dismiss" not in js)
_dismiss = _re.search(r"function dismissConversion\([\s\S]{0,320}", js)
r.check(
    "js: Close retires a finished row without orphaning the registry entry",
    _dismiss is not None
    and "job.row.remove()" in _dismiss.group(0)
    and "conversionJobs.delete(job.id)" in _dismiss.group(0),
    (_dismiss.group(0)[:120] if _dismiss else "no dismissConversion found"),
)
r.check(
    "js: Close refuses a job that is still running, so a live encode keeps its control",
    _dismiss is not None and "if (conversionJobActive(job)) return;" in _dismiss.group(0),
    (_dismiss.group(0)[:120] if _dismiss else "no dismissConversion found"),
)
r.check(
    "js: a finished row waits for its Close instead of self-retiring",
    "setTimeout(() => dismissConversion(job)" not in js,
)
r.check("js: cancelled is a recognised job state", "'cancelled'" in js and "pending" in js)
r.check(
    "css: tray, Stop button and scrollable log are all styled",
    ".conversion-tray" in css
    and ".conversion-stop" in css
    and ".conversion-row" in css
    and _re.search(r"\.conversion-log\s*\{[\s\S]{0,400}?overflow-y:\s*auto", css) is not None,
)
r.check(
    "css: no styling left behind for the removed floating card",
    ".conversion-card" not in css and ".conversion-header" not in css,
)
r.check(
    "css: the finished row's Close is its own neutral control, not a red Stop",
    ".conversion-close" in css
    and _re.search(r"\.conversion-close \{[^}]*background: transparent", css) is not None
    and ".conversion-action:disabled" in css,
)
# Detection must run once per action. loadHardware(true) used to re-send ?refresh=1 on every
# tick of its own wait loop, so one Re-detect press restarted the test encodes over and over
# until the Settings page was left (measured on this box: 7 detection runs from one button press).
_hw_load = _re.search(r"async function loadHardware\([\s\S]{0,1500}", js)
r.check(
    "js: loadHardware asks for a refresh once, on its first request only",
    _hw_load is not None
    and _hw_load.group(0).count("?refresh=1") == 1
    and "/api/hardware' + (refresh ? '?refresh=1' : '')" in _hw_load.group(0),
    (_hw_load.group(0)[:140] if _hw_load else "no loadHardware found"),
)
_follow = _re.search(r"async function hwFollowProbe\([\s\S]{0,900}", js)
r.check(
    "js: watching a running probe reads only (?probe=0), so following cannot restart it",
    _follow is not None
    and "/api/hardware?probe=0" in _follow.group(0)
    and "refresh" not in _follow.group(0),
    (_follow.group(0)[:140] if _follow else "no hwFollowProbe found"),
)
r.check(
    "js: the watcher ends by itself (finished, page hidden, or watch limit) rather than looping",
    _follow is not None
    and "_hwWatchLimit" in _follow.group(0)
    and "if (!hwPageVisible()) return" in _follow.group(0),
)
r.check(
    "js: Re-detect is disabled while a run is watched, so presses cannot stack detection runs",
    "function hwSetRedetectBusy" in js
    and "btn.disabled = busy" in js
    and _re.search(r"finally \{[\s\S]{0,140}hwSetRedetectBusy\(false\)", js) is not None,
)
r.check(
    "js: one render path takes whatever state the watcher ended on",
    "function renderHardwareState" in js
    and "renderHardwareState(data)" in (_hw_load.group(0) if _hw_load else ""),
)
_log_block = _re.search(r"\.conversion-log \{[^}]*\}", css)
r.check(
    "css: the log box shows about four lines then scrolls, and keeps ffmpeg's line breaks",
    _log_block is not None
    and "max-height" in _log_block.group(0)
    and "pre-wrap" in _log_block.group(0),
    (_log_block.group(0)[:120] if _log_block else "no .conversion-log block"),
)

# Self-policing: nothing above may have modified the project's real .env.
_now = Path(app.ENV_PATH).read_bytes() if Path(app.ENV_PATH).exists() else None
r.check(
    "project .env left byte-identical by this suite",
    _real_env_snapshot == _now,
    "snapshot matches" if _real_env_snapshot == _now else "REAL .ENV WAS MODIFIED",
)

raise SystemExit(r.summary())

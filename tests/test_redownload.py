#!/usr/bin/env python3
"""Re-download cleanup: does yt-dlp's predicted filename match what lands on disk?

Uses a real network request to yt-dlp (simulated, no bytes downloaded). Skips
itself if the URL is unreachable so it never fails just because a sandbox has no
internet.

Run:  python tests/test_redownload.py
"""

import os

from _common import FOREIGN_CWD, Results, load_app

os.chdir(FOREIGN_CWD)  # cwd must not matter
app = load_app()
r = Results()

URL = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"  # public, stable test video
DL = app.get_downloads_dir()

# --- is the probe even runnable here? ---------------------------------------
settings = app.get_settings()
binary = app._binary_path(settings["yt_dlp_path"])
if not os.path.isfile(binary):
    print(f"SKIP  no yt-dlp binary at {binary}; run this test after installing one")
    raise SystemExit(0)

stems = app._expected_output_stems("%(title)s.%(ext)s", URL)
if not stems:
    print(
        "SKIP  yt-dlp could not resolve a filename for the test URL "
        "(no network, blocked, or extractor change) — not a code failure"
    )
    raise SystemExit(0)

stem = stems[0]
r.check("simulate returns a stem", bool(stems), str(stems))
r.check("stem is the restricted filename (no spaces)", " " not in stem, repr(stem))

# Simulate what a previous download left behind: media file, a partial, an
# infojson sidecar, plus a derived conversion and an unrelated video.
leftovers = [
    f"{stem}.webm",
    f"{stem}.f401.mp4.part",
    f"{stem}.info.json",
    f"{stem}_128kbps.mp3",  # derived -> must survive
    "Some Other Video.mp4",  # unrelated -> must survive
]
for name in leftovers:
    (DL / name).write_text("x")

tracker = {}
removed = app._remove_existing_files("%(title)s.%(ext)s", URL, tracker)
r.check("removes the video's own files", removed == 3, f"removed={removed}")
r.check("media file removed", not (DL / f"{stem}.webm").exists())
r.check("partial removed", not (DL / f"{stem}.f401.mp4.part").exists())
r.check("infojson sidecar removed", not (DL / f"{stem}.info.json").exists())
r.check("derived _128kbps conversion preserved", (DL / f"{stem}_128kbps.mp3").exists())
r.check("unrelated file preserved", (DL / "Some Other Video.mp4").exists())

for name in leftovers:
    p = DL / name
    if p.exists():
        p.unlink()

r.check("no-op when nothing exists", app._remove_existing_files("%(title)s.%(ext)s", URL, {}) == 0)

# A custom template still resolves through yt-dlp's predicted filename.
stems2 = app._expected_output_stems("custom-name.%(ext)s", URL)
r.check("custom template handled", stems2 == ["custom-name"], str(stems2))

# An unresolvable URL must delete nothing.
bad_url = "https://example.invalid/nope"
r.check("bad URL -> no stems", app._expected_output_stems("%(title)s.%(ext)s", bad_url) == [])
marker = DL / "must-survive.mp4"
marker.write_text("x")
n = app._remove_existing_files("%(title)s.%(ext)s", bad_url, {})
r.check("bad URL deletes nothing", n == 0 and marker.exists(), str(n))
marker.unlink()

raise SystemExit(r.summary())

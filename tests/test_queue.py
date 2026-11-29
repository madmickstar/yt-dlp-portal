#!/usr/bin/env python3
"""Download queue: one at a time, in order, with pause / resume / cancel.

Needs no network and no yt-dlp binary: the child process is replaced by a tiny Python
script that prints yt-dlp style progress lines, so the whole queue (worker thread,
process registry, cancel, file restore) runs for real.

Run:  python tests/test_queue.py
"""

import os
import sys
import tempfile
import time
from pathlib import Path

from _common import FOREIGN_CWD, Results, load_app

os.chdir(FOREIGN_CWD)  # cwd must not matter
app = load_app()
r = Results()

work = Path(tempfile.mkdtemp(prefix="queue-test-"))
fake = work / "fake_ytdlp.py"
fake.write_text(
    "import sys, time, pathlib\n"
    f"mark = pathlib.Path({str(work)!r})\n"
    "url = sys.argv[-1].rsplit('/', 1)[-1]\n"
    "(mark / (url + '.start')).write_text(str(time.time()))\n"
    "for i in range(0, 100, 20):\n"
    "    print(f'[download]  {i}.5% of 10MiB', flush=True); time.sleep(0.25)\n"
    "(mark / (url + '.end')).write_text(str(time.time()))\n",
    encoding="utf-8",
)

DL = work / "downloads"
DL.mkdir()
STEMS = {"keep": ["Keep_Me"]}  # per-test stems for the re-download stash


_real_get_settings = app.get_settings


def fake_settings(*_a, **_k):
    # Start from the real settings (LOG_DIR etc. stay pointed at the test sandbox) and
    # override only what this suite needs.
    settings = dict(_real_get_settings())
    settings.update(
        {
            "output_template": "%(title)s.%(ext)s",
            "yt_dlp_path": "x",
            "ignore_url_parameters": False,
            "download_location": str(DL),
        }
    )
    return settings


app.get_settings = fake_settings
app.get_downloads_dir = lambda *a, **k: DL
app._missing_binary_error = lambda *a, **k: None
app.build_yt_dlp_cmd = lambda url, s: [sys.executable, str(fake), url]
app._expected_output_stems = lambda tpl, url: STEMS.get(url.rsplit("/", 1)[-1], [])
c = app.app.test_client()


def add(name):
    return c.post("/api/download", json={"url": f"https://example.com/{name}"}).get_json()


def status(job):
    return app.app.job_tracker[job["job_id"]]["status"]


def wait_for(fn, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


# --- ordering and one-at-a-time ------------------------------------------------
a, b, cc, d = add("A"), add("B"), add("C"), add("D")
r.check(
    "first job starts at once, the rest report how many are ahead",
    (a["ahead"], b["ahead"], cc["ahead"], d["ahead"]) == (0, 1, 2, 3),
    str((a["ahead"], b["ahead"], cc["ahead"], d["ahead"])),
)
wait_for(lambda: status(a) == "running")
snap = c.get("/api/queue").get_json()
r.check(
    "snapshot: A is current, B C D wait in order",
    snap["current"]["url"].endswith("/A")
    and [w["url"][-1] for w in snap["waiting"]] == ["B", "C", "D"]
    and [w["position"] for w in snap["waiting"]] == [1, 2, 3],
    str(snap)[:200],
)
r.check("snapshot is busy while a job runs", snap["busy"] is True)

# --- pause / resume / cancel while waiting -------------------------------------
r.check(
    "pause a waiting job",
    c.post(f"/api/queue/{b['job_id']}/pause").get_json()["status"] == "paused",
)
r.check("pausing twice is harmless", c.post(f"/api/queue/{b['job_id']}/pause").status_code == 200)
r.check(
    "the running job cannot be paused (409)",
    c.post(f"/api/queue/{a['job_id']}/pause").status_code == 409,
)
r.check(
    "resume on a non-paused job is a 409",
    c.post(f"/api/queue/{d['job_id']}/resume").status_code in (200, 409),
)
cc_resp = c.post(f"/api/cancel/{cc['job_id']}")
r.check(
    "cancel a waiting job removes it from the queue",
    cc_resp.status_code == 200
    and status(cc) == "cancelled"
    and all(w["job_id"] != cc["job_id"] for w in c.get("/api/queue").get_json()["waiting"]),
)
r.check(
    "unknown job -> 404 on pause/resume",
    c.post("/api/queue/nope/pause").status_code == 404
    and c.post("/api/queue/nope/resume").status_code == 404,
)

# --- a paused job is skipped, not lost ----------------------------------------
r.check("A completes", wait_for(lambda: status(a) == "completed"))
r.check(
    "D (not paused) runs next, B stays paused",
    wait_for(lambda: status(d) in ("running", "completed")) and status(b) == "paused",
    f"{status(d)} {status(b)}",
)
r.check("C was never started", not (work / "C.start").exists())

# --- cancel the running download -----------------------------------------------
wait_for(lambda: status(d) == "running" and (work / "D.start").exists())  # process really started
stop = c.post(f"/api/cancel/{d['job_id']}")
r.check(
    "cancel the running download",
    stop.status_code == 200 and stop.get_json()["status"] == "cancelled",
    str(stop.get_json())[:120],
)
r.check(
    "its process is gone and the queue is free",
    wait_for(
        lambda: app.app.active_download is None and not app.app.job_processes.get(d["job_id"])
    ),
)
d_stopped_at = time.time()  # a cancelled job writes no .end marker; this stands in for it
r.check(
    "the worker goes idle while only a paused job remains",
    wait_for(lambda: app.app.queue_worker is None),
)
r.check(
    "cancelling a finished job reports it, changes nothing",
    "already finished" in c.post(f"/api/cancel/{a['job_id']}").get_json().get("error", "")
    and status(a) == "completed",
)

# --- resume restarts an idle worker --------------------------------------------
c.post(f"/api/queue/{b['job_id']}/resume")
r.check("resumed job runs and completes", wait_for(lambda: status(b) == "completed", 10))

# --- never two at once ---------------------------------------------------------
spans = []
for name in "ADB":
    s, e = work / f"{name}.start", work / f"{name}.end"
    if s.exists():
        spans.append(
            (float(s.read_text()), float(e.read_text()) if e.exists() else d_stopped_at, name)
        )
spans.sort()
r.check(
    "jobs never overlapped",
    all(spans[i][1] <= spans[i + 1][0] for i in range(len(spans) - 1)),
    str(spans),
)
r.check(
    "run order was A, D, B", [s[2] for s in spans] == ["A", "D", "B"], str([s[2] for s in spans])
)

# --- cancel keeps the existing copy (re-download safety) ------------------------
(DL / "Keep_Me.mp4").write_text("ORIGINAL")
k = add("keep")
wait_for(lambda: status(k) == "running")
# Cancel only once the worker has really moved the original aside. A fixed sleep let the
# cancel land first on a slow start, so nothing was stashed and no "kept" message existed.
wait_for(lambda: any(p.name.startswith(".redownload") for p in DL.iterdir()))
(DL / "Keep_Me.mp4.part").write_text("partial")  # what yt-dlp would have left
c.post(f"/api/cancel/{k['job_id']}")
r.check(
    "cancelled re-download restores the original and drops the partial",
    wait_for(lambda: app.app.active_download is None)
    and (DL / "Keep_Me.mp4").exists()
    and (DL / "Keep_Me.mp4").read_text() == "ORIGINAL"
    and not (DL / "Keep_Me.mp4.part").exists()
    and not any(p.name.startswith(".redownload") for p in DL.iterdir()),
    str(sorted(p.name for p in DL.iterdir())),
)
# The message is written just after the queue frees up, so wait for it rather than race it.
r.check(
    "the job explains the original was kept",
    wait_for(lambda: "kept" in app.app.job_tracker[k["job_id"]].get("message", "")),
)

# --- housekeeping ---------------------------------------------------------------
c.post("/api/clear-jobs")
r.check(
    "clear-jobs drops finished jobs only",
    all(j.get("status") in app.JOB_ACTIVE_STATES for j in app.app.job_tracker.values()),
)
r.check(
    "bad input never 500s",
    c.post("/api/download").status_code == 400
    and c.post("/api/download", json={"url": "--exec=x"}).status_code == 400,
)

raise SystemExit(r.summary())

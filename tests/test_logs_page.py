#!/usr/bin/env python3
"""Logs page: GET /api/logs (memory + file sources, filters, input checks) and the UI wiring.

Needs no network and no binaries.   Run:  python tests/test_logs_page.py
"""

import os
import re
import uuid

from _common import FOREIGN_CWD, ROOT, Results, load_app

os.chdir(FOREIGN_CWD)
app = load_app()
r = Results()
c = app.app.test_client()
log = app.log

app.ensure_logging()  # logging is set up lazily, on first use
tag = uuid.uuid4().hex[:8]
log.info("logs-test %s info line", tag)
log.warning("logs-test %s warning line", tag)
try:
    raise RuntimeError("logs-test boom " + tag)
except RuntimeError:
    log.exception("logs-test %s error line", tag)
for h in log.handlers:
    h.flush()


def get(**params):
    resp = c.get("/api/logs", query_string=params)
    return resp, (resp.get_json() if resp.is_json else None)


# ── memory source ────────────────────────────────────────────────────────────
resp, d = get(q=tag)
r.check("memory source answers 200 JSON", resp.status_code == 200 and d is not None)
r.check("default source is memory", d["source"] == "memory")
msgs = [e["message"] for e in d["entries"]]
r.check("all three test lines are present", len(d["entries"]) == 3, str(len(d["entries"])))
r.check(
    "entries are oldest-first", [e["level"] for e in d["entries"]] == ["info", "warning", "error"]
)
r.check(
    "an exception's traceback travels with its entry", "RuntimeError: logs-test boom" in msgs[2]
)
r.check(
    "entry carries time/level/logger/seq",
    all(k in d["entries"][0] for k in ("time", "level", "logger", "seq"))
    and re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$", d["entries"][0]["time"]) is not None,
)

_, d = get(q=tag, level="warning")
r.check(
    "level=warning hides info lines", [e["level"] for e in d["entries"]] == ["warning", "error"]
)
_, d = get(q=tag, level="error")
r.check(
    "level=error shows only the error",
    len(d["entries"]) == 1 and d["entries"][0]["level"] == "error",
)
_, d = get(q=tag.upper())
r.check("search is case-insensitive", d["matched"] == 3)
_, d = get(q="no-such-text-" + tag)
r.check("a search with no hits returns an empty list", d["entries"] == [] and d["matched"] == 0)
_, d = get(q=tag, limit=2)
r.check(
    "limit keeps the newest lines",
    [e["level"] for e in d["entries"]] == ["warning", "error"]
    and d["matched"] == 3
    and d["returned"] == 2,
)

# viewing the log must not write to it, or the page would fill the thing it shows
before = get(q="/api/logs")[1]["matched"]
for _ in range(3):
    c.get("/api/logs")
after = get(q="/api/logs")[1]["matched"]
r.check("polling /api/logs does not log itself", before == after, f"{before} -> {after}")

# ── web requests stay out of the page ─────────────────────────────────────────
c.get("/api/version")
http_marker = "GET /api/version"
for h in log.handlers:
    h.flush()
_, d = get(q=http_marker)
r.check(
    "memory view never shows HTTP request lines", d["entries"] == [] and d["requests_hidden"] == 0
)
_, d = get(source="file", q=http_marker)
r.check(
    "file view hides request lines by default",
    d["entries"] == [] and d["requests_hidden"] >= 1,
    str(d["requests_hidden"]),
)
_, d = get(source="file", q=http_marker, requests="1")
r.check(
    "...and shows them with requests=1",
    len(d["entries"]) >= 1 and all(e["logger"] == app.HTTP_LOGGER_NAME for e in d["entries"]),
)
r.check(
    "request lines come from the dedicated http logger", app.http_log.name == "yt_dlp_portal.http"
)

# ── descriptive event lines ─────────────────────────────────────────────────────
r.check(
    "transcript: plain download",
    app._downloaded_name("[download] Destination: Clip_One.webm\n") == "Clip_One.webm",
)
r.check(
    "transcript: the merged file wins over the raw parts",
    app._downloaded_name(
        "[download] Destination: a.f137.mp4\n[download] Destination: a.f140.m4a\n"
        '[Merger] Merging formats into "a.mkv"\n'
    )
    == "a.mkv",
)
r.check(
    "transcript: audio extraction wins",
    app._downloaded_name("[download] Destination: s.webm\n[ExtractAudio] Destination: s.mp3\n")
    == "s.mp3",
)
r.check(
    "transcript: already downloaded",
    app._downloaded_name("[download] Old_Clip.mp4 has already been downloaded\n") == "Old_Clip.mp4",
)
r.check(
    "transcript: Windows path is reduced to the file name",
    app._downloaded_name("[download] Destination: C:\\Users\\me\\downloads\\Clip.mp4\n")
    == "Clip.mp4",
)
r.check("transcript: nothing recognisable -> empty", app._downloaded_name("[info] nothing\n") == "")
r.check(
    "conversion label",
    app._convert_label({"source_file": "V.mp4", "output_file": "V.mp3"}) == "V.mp4 -> V.mp3",
)

# ── bad input ────────────────────────────────────────────────────────────────
r.check("unknown source -> 400", get(source="disk")[0].status_code == 400)
r.check("unknown level -> 400", get(level="loud")[0].status_code == 400)
r.check("non-numeric limit -> 400", get(limit="many")[0].status_code == 400)
r.check("huge limit is clamped, not rejected", get(limit=10**9)[0].status_code == 200)
for evil in (
    "../../etc/passwd",
    "..\\..\\secret",
    "/etc/passwd",
    "portal.log/../../x",
    "other.txt",
):
    r.check(f"file={evil!r} is refused", get(source="file", file=evil)[0].status_code == 400)

# ── file source ──────────────────────────────────────────────────────────────
resp, d = get(source="file", q=tag)
r.check("file source answers 200", resp.status_code == 200, str(resp.status_code))
r.check("file source sees the same lines", d["matched"] >= 3, str(d["matched"]))
err = [e for e in d["entries"] if e["level"] == "error"]
r.check(
    "file traceback lines are folded into their entry, not separate entries",
    len(err) == 1 and "Traceback" in err[0]["message"] and "boom " + tag in err[0]["message"],
)
r.check(
    "file entries have a parsed logger name",
    all(e["logger"].startswith("yt_dlp_portal") for e in d["entries"]),
)
r.check("file list is reported", "portal.log" in d["files"], str(d["files"]))

# ── UI wiring ────────────────────────────────────────────────────────────────
src = ROOT / "src" / "yt_dlp_portal"
tpl = (src / "templates" / "index.html").read_text(encoding="utf-8")
js = (src / "static" / "js" / "app.js").read_text(encoding="utf-8")
css = (src / "static" / "css" / "style.css").read_text(encoding="utf-8")
r.check("template: Logs nav item and page", 'data-page="logs"' in tpl and 'id="page-logs"' in tpl)
for ident in (
    "logs-source",
    "logs-file",
    "logs-level",
    "logs-search",
    "logs-auto",
    "logs-wrap",
    "logs-refresh",
    "logs-copy",
    "logs-status",
    "logs-view",
):
    r.check(f"template: #{ident}", f'id="{ident}"' in tpl)
r.check(
    "template: Logs sits before About in the menu",
    tpl.index('data-page="logs"') < tpl.index('data-page="about"'),
)
r.check(
    "js: navigating away stops the log polling",
    "if (page !== 'logs') stopLogsTimer();" in js and "openLogsPage()" in js,
)
r.check(
    "js: log text is escaped before it reaches innerHTML",
    "escapeHtml(e.message)" in js and "escapeHtml(e.time)" in js and "escapeHtml(e.logger" in js,
)
r.check("js: polling pauses in a background tab", "document.hidden" in js)
r.check("js: copy has a non-secure-context fallback", "execCommand('copy')" in js)
r.check(
    "css: log viewer and level colours styled",
    all(s in css for s in (".logs-view", ".log-warning", ".log-error", ".log-debug")),
)

r.summary()

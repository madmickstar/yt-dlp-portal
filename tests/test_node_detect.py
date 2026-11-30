#!/usr/bin/env python3
"""Node.js detection and fallback behaviour (runs on Linux and Windows)."""

import os
import shutil
from pathlib import Path

from _common import Results, load_app, posix_only, scratch_dir, seed_env, shipped_env

app = load_app()
r = Results()

base = app.get_settings()

# --- configured path is bogus -> fall back to a real node -------------------
bad = dict(base, node_path="nodejs-does-not-exist")
info = app.detect_node_runtime(bad)
r.check("bogus NODE_PATH still finds a runtime", info["found"] is True, str(info.get("version")))
r.check("fallback flagged", info["fallback_used"] is True, str(info.get("path")))
if info.get("resolved"):
    r.check("resolved path is runnable", os.access(info["resolved"], os.X_OK), info["resolved"])

args = app.js_runtime_args(bad)
r.check(
    "--js-runtimes still emitted despite a bad setting",
    bool(args) and args[1].startswith("node:"),
    str(args),
)
if args:
    r.check("flag points at the resolved binary", args[1] == f"node:{info['resolved']}", str(args))

# --- configured path is good -> no fallback ---------------------------------
which_node = shutil.which("node")
if which_node:
    info2 = app.detect_node_runtime(dict(base, node_path="node"))
    r.check(
        "good setting used as-is",
        info2["found"] and info2["fallback_used"] is False,
        str(info2.get("resolved")),
    )

# --- empty setting -> discover a name ---------------------------------------
info3 = app.detect_node_runtime(dict(base, node_path=""))
r.check(
    "empty setting still finds node when one exists",
    (info3["found"] is True) == bool(which_node),
    str(info3.get("resolved")),
)
r.check("empty setting is not treated as a fallback", info3["fallback_used"] is False, "")

# --- nothing available -> no flag emitted -----------------------------------
nowhere = dict(base, node_path="definitely-not-a-command")
saved_path = os.environ.get("PATH")
os.environ["PATH"] = str(scratch_dir())  # an empty directory on PATH
try:
    info4 = app.detect_node_runtime(nowhere)
    r.check("no runtime available -> not found", info4["found"] is False, str(info4))
    r.check(
        "no --js-runtimes flag when nothing works",
        app.js_runtime_args(nowhere) == [],
        str(app.js_runtime_args(nowhere)),
    )
finally:
    os.environ["PATH"] = saved_path

# --- a too-old node must be detected as such --------------------------------
if posix_only(r, "old-node detection (POSIX stub script)"):
    tmpbin = scratch_dir()
    old = tmpbin / "node"
    old.write_text("#!/bin/sh\necho v18.20.1\n")
    os.chmod(old, 0o755)

    info5 = app.detect_node(str(old))
    r.check(
        "old node detected",
        info5["found"] and info5["version"] == "18.20.1",
        str(info5.get("version")),
    )
    r.check("old node fails the minimum", info5["meets_minimum"] is False, "")

    # A newer discoverable runtime is preferred over an old configured one.
    info6 = app.detect_node_runtime(dict(base, node_path=str(old)))
    r.check(
        "newer runtime preferred over an old configured one",
        info6["found"] and info6["meets_minimum"] and info6["version"] != "18.20.1",
        str(info6.get("version")),
    )

    # With nothing newer available, the old runtime is still passed through so
    # yt-dlp can use it while /api/updates warns about the version.
    os.environ["PATH"] = str(tmpbin)
    try:
        info7 = app.detect_node_runtime(dict(base, node_path=str(old)))
        r.check(
            "old runtime used when it is all that exists",
            info7["found"] and info7["version"] == "18.20.1" and not info7["meets_minimum"],
            str(info7.get("version")),
        )
        r.check(
            "old runtime still gets --js-runtimes",
            bool(app.js_runtime_args(dict(base, node_path=str(old)))),
            "",
        )
    finally:
        os.environ["PATH"] = saved_path

# --- /api/updates surfaces the fallback (against a scratch .env) -----------
scratch_env = scratch_dir() / ".env"
seed_env(scratch_env)  # a fresh extract has no .env, only .env.example
real_env_path = app.ENV_PATH
shipped_before = shipped_env()
shipped_bytes = shipped_before.read_bytes() if shipped_before else None
app.ENV_PATH = scratch_env
app.app.config["TESTING"] = True
c = app.app.test_client()
try:
    orig = app.dotenv_values(scratch_env)
    c.post("/api/settings", json={"node_path": "nodejs-totally-missing"})
    node = c.get("/api/updates").get_json()["nodejs"]
    r.check(
        "updates endpoint still reports a runtime when one exists",
        node["found"] is True,
        str(node.get("local")),
    )
    r.check(
        "fallback warning surfaced to the UI",
        bool(node.get("warning")) and "not found" in node["warning"],
        str(node.get("warning")),
    )
    r.check(
        "configured path preserved for display",
        node["path"] == "nodejs-totally-missing",
        str(node["path"]),
    )
finally:
    app.ENV_PATH = real_env_path
    if shipped_bytes is not None:
        after = shipped_before.read_bytes() if shipped_before.exists() else None
        r.check(
            "project config left byte-identical by this suite",
            after == shipped_bytes,
            "REAL CONFIG WAS MODIFIED" if after != shipped_bytes else str(shipped_before),
        )
    else:
        r.check(
            "no project config existed to modify", not real_env_path.is_file(), str(real_env_path)
        )

# ══════════════════════════════════════════════════════════════════════════
# Explicit scenarios requested for this round.
# ══════════════════════════════════════════════════════════════════════════

# --- 1. Node genuinely cannot be found anywhere ------------------------------
saved_path = os.environ.get("PATH")
empty_dir = scratch_dir()
os.environ["PATH"] = str(empty_dir)
try:
    info = app.detect_node_runtime(dict(base, node_path="nodejs"))
    r.check(
        "scenario: nodejs absent -> not found",
        info["found"] is False,
        str({k: info[k] for k in ("found", "version", "meets_minimum")}),
    )
    r.check(
        "scenario: no --js-runtimes flag emitted",
        app.js_runtime_args(dict(base, node_path="nodejs")) == [],
        str(app.js_runtime_args(dict(base, node_path="nodejs"))),
    )

    # The download command must still build cleanly (minus the JS flag) rather
    # than passing a broken path through to yt-dlp.
    cmd = app.build_yt_dlp_cmd("https://example.com/watch?v=x", dict(base, node_path="nodejs"))
    r.check(
        "scenario: download cmd builds without a JS runtime",
        "--js-runtimes" not in cmd and cmd[0].endswith("yt-dlp") or "yt-dlp" in cmd[0],
        str(cmd[:3]),
    )

    # And the Binaries page must say "not found" instead of guessing.
    api = app._missing_binary_error("Node.js", "nodejs", app._binary_path("nodejs"))
    r.check(
        "scenario: missing node reported, not swallowed",
        api is not None and "not found" in api["error"],
        str(api)[:100],
    )
finally:
    os.environ["PATH"] = saved_path

# --- 2. Node found through PATH with no directory configured -----------------
node_on_path = shutil.which("node")
if node_on_path:
    for label, configured in (("bare 'node'", "node"), ("empty setting", "")):
        settings = dict(base, node_path=configured)
        info = app.detect_node_runtime(settings)
        r.check(
            f"scenario: {label} resolves via PATH", info["found"] is True, str(info.get("resolved"))
        )
        r.check(
            f"scenario: {label} executed without a directory component",
            os.path.isabs(info["resolved"])
            and Path(info["resolved"]).stem.lower() in ("node", "nodejs"),
            info["resolved"],
        )
        args = app.js_runtime_args(settings)
        r.check(
            f"scenario: {label} yields a usable --js-runtimes value",
            bool(args) and Path(args[1].split(":", 1)[1]).is_file(),
            str(args),
        )

    # The version probe itself runs the bare command, exactly as a shell would.
    raw = app.detect_node("node")
    r.check(
        "scenario: bare command version readable",
        raw["found"] and raw["meets_minimum"],
        str(raw.get("version")),
    )
else:
    r.skip("scenario: PATH discovery", "no node on PATH on this host")

raise SystemExit(r.summary())

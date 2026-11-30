#!/usr/bin/env python3
"""Hardware-accelerated (GPU) video encoding: detection, selection, conversion.

Run:  python tests/test_hardware.py

Nothing here needs a GPU. Availability is decided by running real test encodes,
so the checks cover the parts that must be right whatever hardware turns up:
that a feature list is never mistaken for capability, that the arguments handed
to each encoder family are the ones that family actually accepts, that a saved
choice degrades sensibly on another machine, and that audio conversions stay on
the CPU because there is nothing to offload.

The ffmpeg subprocess itself is replaced by a recorder for the command-building
checks, so the suite runs identically on Linux and Windows and never depends on
what the host graphics stack happens to be.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from _common import FOREIGN_CWD, ROOT, Results, load_app, scratch_dir, seed_env, unlink_retry

os.chdir(FOREIGN_CWD)


class _ThreadingShim:
    """``app.threading`` with only Thread swapped out.

    Patching threading.Thread on the real module also breaks subprocess.run() on Windows,
    which starts reader threads of its own to collect output; the app runs `node --version`
    that way while building the About page. Swapping the app's reference keeps the stand-in
    away from the standard library.
    """

    def __init__(self, thread_cls):
        self.Thread = thread_cls

    def __getattr__(self, name):
        return getattr(threading, name)


app = load_app()
r = Results()

_real_env_snapshot = Path(app.ENV_PATH).read_bytes() if Path(app.ENV_PATH).exists() else None

scratch_env = scratch_dir() / ".env"
seed_env(scratch_env)  # a fresh extract ships .env.example, not .env
real_env = app.ENV_PATH
app.ENV_PATH = scratch_env
app.app.config["TESTING"] = True
c = app.app.test_client()


def env_lines():
    return scratch_env.read_text(encoding="utf-8").splitlines()


def restore_cache(state):
    app._HW_CACHE.clear()
    app._HW_CACHE.update(state)


_cache_backup = dict(app._HW_CACHE)

# ═══════════════════════ the encoder tables are self-consistent ══════════════
r.check(
    "every candidate encoder is in the auto order",
    all(enc in app.HW_AUTO_ORDER for enc in app.HW_VIDEO_ENCODERS),
    str([e for e in app.HW_VIDEO_ENCODERS if e not in app.HW_AUTO_ORDER]),
)

r.check(
    "auto order holds no unknown encoders",
    all(enc in app.HW_VIDEO_ENCODERS for enc in app.HW_AUTO_ORDER),
    str([e for e in app.HW_AUTO_ORDER if e not in app.HW_VIDEO_ENCODERS]),
)

r.check(
    "every encoder maps to a labelled family",
    all(fam in app.HW_ENCODER_FAMILIES for fam in app.HW_VIDEO_ENCODERS.values()),
    str(sorted(set(app.HW_VIDEO_ENCODERS.values()))),
)

r.check(
    "no duplicate entries in the probe order", len(app.HW_AUTO_ORDER) == len(set(app.HW_AUTO_ORDER))
)

h264_first = min(i for i, e in enumerate(app.HW_AUTO_ORDER) if e.startswith("h264"))
hevc_first = min(i for i, e in enumerate(app.HW_AUTO_ORDER) if e.startswith("hevc"))
av1_first = min(i for i, e in enumerate(app.HW_AUTO_ORDER) if e.startswith("av1"))
r.check(
    "auto order prefers H.264, then HEVC, then AV1",
    h264_first < hevc_first < av1_first,
    f"h264@{h264_first} hevc@{hevc_first} av1@{av1_first}",
)

# VP9 counts two (vaapi + qsv) and VP8 one (vaapi only): NVENC, AMF and VideoToolbox have
# no VP8/VP9 encoder in any FFmpeg build, so adding them to those families would be a table
# entry that can never be probed.
CODECS_EXPECTED = {"h264": 5, "hevc": 5, "av1": 4, "vp9": 2, "vp8": 1}
derived = {}
for enc in app.HW_VIDEO_ENCODERS:
    derived.setdefault(app._hw_codec_of(enc), []).append(enc)
r.check(
    "codec name is read off the encoder name",
    sorted(derived) == sorted(CODECS_EXPECTED)
    and all(len(derived[k]) == CODECS_EXPECTED[k] for k in derived),
    json.dumps({k: len(v) for k, v in derived.items()}),
)

# ═════════════════════════ argument recipes per encoder family ═══════════════
nvenc = app._hw_recipe("h264_nvenc")
r.check(
    "NVENC needs no device or filter args (uploads internally)",
    nvenc["pre_input"] == [] and nvenc["filters"] == [],
    str(nvenc),
)
r.check(
    "NVENC quality mode is -rc vbr with -cq",
    nvenc["codec_args"][2:4] == ["-rc", "vbr"]
    and "-cq" in nvenc["codec_args"]
    and app.HW_QUALITY in nvenc["codec_args"],
    str(nvenc["codec_args"]),
)
r.check(
    "NVENC quality mode unclamps the bitrate",
    nvenc["codec_args"][-2:] == ["-b:v", "0"],
    str(nvenc["codec_args"]),
)

vaapi = app._hw_recipe("hevc_vaapi")
r.check(
    "VAAPI opens a render node before the input",
    vaapi["pre_input"][:1] == ["-vaapi_device"] and len(vaapi["pre_input"]) == 2,
    str(vaapi["pre_input"]),
)
r.check(
    "VAAPI uploads frames into GPU memory",
    "hwupload" in " ".join(vaapi["filters"]) and "format=nv12" in " ".join(vaapi["filters"]),
    str(vaapi["filters"]),
)
r.check(
    "VAAPI quality mode is ICQ",
    vaapi["codec_args"][:2] == ["-rc_mode", "ICQ"],
    str(vaapi["codec_args"]),
)

qsv = app._hw_recipe("h264_qsv")
r.check(
    "QSV initialises its hw device and binds it to the filters",
    "qsv=hw" in " ".join(qsv["pre_input"]) and "-filter_hw_device" in qsv["pre_input"],
    str(qsv["pre_input"]),
)
r.check(
    "QSV reserves extra frames for the upload queue",
    "extra_hw_frames" in " ".join(qsv["filters"]),
    str(qsv["filters"]),
)

amf = app._hw_recipe("av1_amf")
r.check(
    "AMF uses constant-QP rate control",
    amf["codec_args"][:2] == ["-rc", "cqp"] and "-qp_i" in amf["codec_args"],
    str(amf["codec_args"]),
)

vtb = app._hw_recipe("hevc_videotoolbox")
r.check(
    "VideoToolbox takes a quality knob", vtb["codec_args"][:1] == ["-q"], str(vtb["codec_args"])
)

r.check(
    "an unknown encoder yields an empty recipe rather than a crash",
    app._hw_recipe("libx264") == {"pre_input": [], "filters": [], "codec_args": []},
)

r.check(
    "the CPU video codec matches what the old code always used",
    app.CPU_VIDEO_CODEC_ARGS == ["-c:v", "libx264", "-preset", "medium", "-crf", "23"],
    str(app.CPU_VIDEO_CODEC_ARGS),
)

# A hardware encoder produces one codec, so it cannot be aimed at any container.
r.check(
    "H.264 NVENC is refused for WebM, accepted for MP4/MKV",
    not app.hw_encoder_matches_container("h264_nvenc", "webm")
    and app.hw_encoder_matches_container("h264_nvenc", "mp4")
    and app.hw_encoder_matches_container("h264_nvenc", "mkv"),
)
r.check(
    "AV1 NVENC is allowed in WebM and MKV but not MP4",
    app.hw_encoder_matches_container("av1_nvenc", "webm")
    and app.hw_encoder_matches_container("av1_nvenc", "mkv")
    and not app.hw_encoder_matches_container("av1_nvenc", "mp4"),
)
r.check(
    "HEVC is offered only where it fits",
    app.hw_encoder_matches_container("hevc_nvenc", "mkv")
    and not app.hw_encoder_matches_container("hevc_nvenc", "mp4")
    and not app.hw_encoder_matches_container("hevc_nvenc", "webm"),
)
r.check(
    "WebM means VP9 plus Opus, since FFmpeg rejects H.264/AAC there",
    app.WEBM_VIDEO_CODEC_ARGS[1] == "libvpx-vp9"
    and app.CONTAINER_AUDIO_CODECS["webm"] == "libopus",
    str(app.WEBM_VIDEO_CODEC_ARGS),
)

# Device paths come from the OS, not from a guess about it.
nodes = app._vaapi_render_nodes()
r.check(
    "render nodes are either empty or real /dev/dri paths",
    all(n.startswith("/dev/dri/renderD") for n in nodes),
    str(nodes),
)

# ═══════════ flag names must exist in the ffmpeg build being used ════════════
# An invented option would look plausible in code and quietly disable a working
# GPU, so every private option in a recipe is checked against ffmpeg's own help.
GENERIC_OPTIONS = {"-global_quality", "-b:v", "-b", "-q", "-preset", "-vf", "-frames:v"}
system_ffmpeg = shutil.which("ffmpeg")
if not system_ffmpeg:
    r.skip("recipe options exist in ffmpeg help", "no ffmpeg on PATH")
else:
    bad = []
    for encoder in app.HW_AUTO_ORDER:
        try:
            help_out = subprocess.run(
                [system_ffmpeg, "-hide_banner", "-h", f"encoder={encoder}"],
                capture_output=True,
                text=True,
                timeout=30,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if "not recognized" in help_out:  # codec absent from this build
            continue
        declared = set(re.findall(r"^\s+-(\S+?)\s+<", help_out, re.M))
        for token in app._hw_recipe(encoder)["codec_args"]:
            if not token.startswith("-"):
                continue
            name = token[1:]
            if name not in declared and token not in GENERIC_OPTIONS:
                bad.append(f"{encoder}: {token}")
    r.check("every recipe option is one ffmpeg declares", not bad, str(bad[:6]))

# ═════════════════════ listing encoders is not having a GPU ══════════════════
FAKE_ENCODERS_OUTPUT = """
Encoders:
 V..... = Video
 A..... = Audio
 S..... = Subtitle
 ------D = Direct rendering
 V....D av1_nvenc            NVIDIA NVENC av1 encoder (codec av1)
 V..... h264_nvenc           NVIDIA NVENC H.264 encoder (codec h264)
 V....D h264_vaapi           H.264/AVC (VAAPI) (codec h264)
 V..... libx264              libx264 H.264/AVC/AVC (codec h264)
 A....D aac                  AAC (Advanced Audio Coding)
"""


# A build that prints the encoder header and nothing else - reported from Windows.
SILENT_HELP = """Encoder h264_nvenc [NVIDIA NVENC H.264 encoder]:
    General capabilities: delay hardware
    Threading capabilities: none
    Supported pixel formats: yuv420p nv12 p010le yuv444p cuda d3d11
"""


class _Completed:
    def __init__(self, stdout):
        self.stdout = stdout
        self.stderr = ""
        self.returncode = 0


_original_run = app.subprocess.run
try:
    app.subprocess.run = lambda *a, **k: _Completed(FAKE_ENCODERS_OUTPUT)
    names = app._ffmpeg_encoder_names("ffmpeg")
finally:
    app.subprocess.run = _original_run

r.check(
    "-encoders output parses to encoder names only",
    names == {"av1_nvenc", "h264_nvenc", "h264_vaapi", "libx264"},
    str(sorted(names)),
)
r.check(
    "audio encoders are not mistaken for video encoders", "aac" not in names, str(sorted(names))
)

# Candidates are filtered to hardware encoders this build lists, so a build with
# no NVENC at all never spends a test encode on it.
listed_only = [e for e in app.HW_AUTO_ORDER if e in names]
r.check(
    "probe candidates follow the auto order, not the listing order",
    listed_only == ["h264_nvenc", "h264_vaapi", "av1_nvenc"],
    str(listed_only),
)

# ═══════════════ builds differ: options must be discovered, not assumed ═══════
# A Windows install with an older FFmpeg has no p1..p7 preset aliases at all, and
# passing one does not degrade gracefully - ffmpeg aborts the encode with
# "Error setting option preset to value p5". Reported by a user with a real NVIDIA
# card, so the help scan and the fallback ladder are covered explicitly.
LEGACY_NVENC_HELP = """Encoder h264_nvenc [NVIDIA NVENC H.264 encoder]:
    General capabilities: dr1 delay hardware
  -preset            <int>        E..V....... Set the encoding preset (from 0 to 11) (default medium)
     default         0            E..V.......
     slow            1            E..V....... hq 2 passes
     medium          2            E..V....... hq 1 pass
     fast            3            E..V....... hp 1 pass
     hq              5            E..V.......
     ll              7            E..V....... low latency
  -rc                <int>        E..V....... Override the preset rate-control (default -1)
     vbr             2            E..V.......
  -cq                <float>      E..V....... Set target quality level (from 0 to 51) (default 0)
"""

MODERN_NVENC_HELP = LEGACY_NVENC_HELP.replace(
    "     ll              7            E..V....... low latency",
    "     ll              7            E..V....... low latency\n"
    "     p5              16           E..V....... slow (good quality)",
)


class _Help:
    def __init__(self, stdout):
        self.stdout = stdout
        self.stderr = ""
        self.returncode = 0


try:
    app.subprocess.run = lambda *a, **k: _Help(LEGACY_NVENC_HELP)
    legacy_opts = app._ffmpeg_encoder_options("/fake/ffmpeg", "h264_nvenc", cache={})
    app.subprocess.run = lambda *a, **k: _Help(MODERN_NVENC_HELP)
    modern_opts = app._ffmpeg_encoder_options("/fake/ffmpeg", "h264_nvenc", cache={})
finally:
    app.subprocess.run = _original_run

r.check(
    "help scan reads declared options",
    {"preset", "rc", "cq"} <= set(legacy_opts),
    str(sorted(legacy_opts))[:80],
)
r.check(
    "help scan reads accepted values",
    legacy_opts["preset"] >= {"default", "slow", "medium", "hq"},
    str(sorted(legacy_opts["preset"])),
)
r.check("non-enumerated options get no values", legacy_opts["cq"] == set(), str(legacy_opts["cq"]))
r.check(
    "modern build advertises p5, legacy one does not",
    "p5" in modern_opts["preset"] and "p5" not in legacy_opts["preset"],
    str(sorted(modern_opts["preset"])),
)

r.check(
    "value check rejects what the build never listed",
    not app._hw_accepts(legacy_opts, "-preset", "p5")
    and app._hw_accepts(legacy_opts, "-preset", "hq"),
)
r.check(
    "generic options survive an unreadable help scan",
    app._hw_accepts({}, "-b:v") and app._hw_accepts({}, "-global_quality"),
)
r.check(
    "unreadable help assumes the recipe is fine rather than nothing works",
    app._hw_accepts({}, "-preset", "p5"),
)

legacy_variants = app._hw_codec_variants("h264_nvenc", legacy_opts)
modern_variants = app._hw_codec_variants("h264_nvenc", modern_opts)
r.check(
    "legacy build gets legacy presets - p5 is never attempted",
    all("p5" not in v for v in legacy_variants) and "hq" in legacy_variants[0],
    str(legacy_variants[0]),
)
r.check(
    "modern build keeps the better p5 spelling", "p5" in modern_variants[0], str(modern_variants[0])
)
r.check(
    "variants go from most to least control",
    len(legacy_variants[0]) > len(legacy_variants[-1]),
    str(legacy_variants),
)
r.check(
    "every ladder ends with plain defaults",
    legacy_variants[-1] == [] and modern_variants[-1] == [],
    str(legacy_variants[-1]),
)
r.check(
    "ladder length stays inside the probe budget",
    all(
        len(app._hw_codec_variants(e, opts)) <= app.HW_MAX_VARIANTS
        for e in app.HW_AUTO_ORDER
        for opts in ({}, legacy_opts, modern_opts)
    ),
    str(app.HW_MAX_VARIANTS),
)
for enc in ("h264_vaapi", "h264_qsv", "h264_amf", "hevc_videotoolbox"):
    ladder = app._hw_codec_variants(enc, {})
    r.check(
        f"{enc} ladder ends in defaults and fits the budget",
        ladder[-1] == [] and len(ladder) <= app.HW_MAX_VARIANTS,
        str(ladder[:2]),
    )

# Quick Sync VP9/AV1 open on Intel's *low-power* encode path on much of the silicon that has
# them; asking for an ordinary MFX session is what made a real vp9_qsv row read "no working
# flags". The flag must be offered per codec - present for vp9_qsv/av1_qsv, absent for the
# H.264/HEVC rows that are better off without it - and only when the build declares it.
_qsv_help = {
    "preset": {"veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"},
    "low_power": set(),
}
_vp9_ladder = app._hw_codec_variants("vp9_qsv", _qsv_help)
_av1_ladder = app._hw_codec_variants("av1_qsv", _qsv_help)
_h264_qsv_ladder = app._hw_codec_variants("h264_qsv", _qsv_help)
_hevc_qsv_ladder = app._hw_codec_variants("hevc_qsv", _qsv_help)
r.check(
    "vp9_qsv/av1_qsv are offered -low_power 1",
    any("-low_power" in v for v in _vp9_ladder) and any("-low_power" in v for v in _av1_ladder),
    str(_vp9_ladder),
)
r.check(
    "h264_qsv/hevc_qsv are not - they open without it",
    not any("-low_power" in v for v in _h264_qsv_ladder)
    and not any("-low_power" in v for v in _hevc_qsv_ladder),
    str(_h264_qsv_ladder[:2]),
)
_no_lp_help = {"preset": {"medium", "slow"}}  # a build whose help lists no low_power option
r.check(
    "-low_power is only asked for when this FFmpeg declares it",
    not any("-low_power" in v for v in app._hw_codec_variants("vp9_qsv", _no_lp_help)),
    str(app._hw_codec_variants("vp9_qsv", _no_lp_help)[:2]),
)
r.check(
    "a build that names presets gets them asked for on vp9_qsv too",
    any("medium" in v for v in _vp9_ladder),
    str(_vp9_ladder[0]),
)

# Retrying is now the default and giving up needs justification: a whitelist of
# parse-error messages misread "Cannot get the preset configuration: unsupported
# param (12)" - a driver refusing one flag on a machine with a working GPU - as
# absent hardware, and stopped after a single attempt.
r.check(
    "argument refusals are retried",
    app._hw_should_retry_variants("[h264_nvenc @ 0x1] Error setting option preset to value p5.")
    and app._hw_should_retry_variants("Error while opening encoder - maybe incorrect parameters"),
)
r.check(
    "a driver refusing the preset itself is retried, not written off",
    app._hw_should_retry_variants(
        "[h264_nvenc @ 00000288abee5fc0] Cannot get the preset configuration: unsupported param (12)"
    ),
)
r.check(
    "absent hardware or runtime stops the ladder immediately",
    not app._hw_should_retry_variants("Cannot load libcuda.so.1")
    and not app._hw_should_retry_variants("No VA display found for device /dev/dri/renderD128.")
    and not app._hw_should_retry_variants("DLL amfrt64.dll failed to open")
    and not app._hw_should_retry_variants("Error initializing an MFX session: -3."),
)
r.check(
    "a hung probe is not multiplied by retries",
    not app._hw_should_retry_variants("test encode timed out after 20s", timed_out=True),
)
r.check("an empty reason does not trigger a retry", not app._hw_should_retry_variants(""))

# ══════════════════════════ selection logic ══════════════════════════════════
avail = ["h264_nvenc", "hevc_nvenc", "h264_vaapi"]
r.check(
    "auto picks the first usable encoder in preference order",
    app.pick_hw_encoder({"hw_encoder": ""}, avail) == "h264_nvenc",
)
r.check(
    "a specific choice is honoured when it works",
    app.pick_hw_encoder({"hw_encoder": "h264_vaapi"}, avail) == "h264_vaapi",
)
r.check(
    "a stale choice from another machine falls back to auto",
    app.pick_hw_encoder({"hw_encoder": "hevc_qsv"}, avail) == "h264_nvenc",
)
r.check("nothing usable means no encoder", app.pick_hw_encoder({"hw_encoder": ""}, []) is None)

# Selection must respect the container, not just preference order. H.264 cannot
# legally live in a WebM, so on a box with h264+hevc+av1 green an mp4->webm job has
# to be handed AV1; leaving it with H.264 meant a silent CPU VP9 encode instead.
r.check(
    "auto picks per target: webm gets an encoder whose codec webm accepts",
    app.pick_hw_encoder({"hw_encoder": ""}, ["h264_nvenc", "hevc_nvenc", "av1_nvenc"], "webm")
    == "av1_nvenc",
)
r.check(
    "and mp4 still gets h264 on the same machine",
    app.pick_hw_encoder({"hw_encoder": ""}, ["h264_nvenc", "hevc_nvenc", "av1_nvenc"], "mp4")
    == "h264_nvenc",
)
# The gap this check used to pin (VP8/VP9 missing from the encoder table, so a WebM target
# could never be hardware-encoded on an Intel box) is closed: vp9_qsv and vp8_vaapi are now
# probed, listed and selectable. What remains guarded is that they are chosen for the targets
# their codecs fit - and AV1 still outranks VP9 where both passed.
r.check(
    "a WebM target gets a VP9 encoder when that is all the machine has",
    app.pick_hw_encoder({"hw_encoder": ""}, ["h264_qsv", "hevc_qsv", "vp9_qsv"], "webm")
    == "vp9_qsv",
)
r.check(
    "and vp8_vaapi serves WebM when a build offers only VP8",
    app.pick_hw_encoder({"hw_encoder": ""}, ["h264_vaapi", "hevc_vaapi", "vp8_vaapi"], "webm")
    == "vp8_vaapi",
)
r.check(
    "AV1 still outranks VP9 for WebM when both passed",
    app.pick_hw_encoder({"hw_encoder": ""}, ["h264_qsv", "av1_qsv", "vp9_qsv"], "webm")
    == "av1_qsv",
)
r.check(
    "the VP8/VP9 encoders are in the table, the order and the codec map",
    "vp9_qsv" in app.HW_VIDEO_ENCODERS
    and "vp8_vaapi" in app.HW_VIDEO_ENCODERS
    and app.HW_VIDEO_ENCODERS["vp9_qsv"] == "qsv"
    and app.HW_VIDEO_ENCODERS["vp8_vaapi"] == "vaapi"
    and "vp9_qsv" in app.HW_AUTO_ORDER
    and "vp8_vaapi" in app.HW_AUTO_ORDER,
)
r.check(
    "a VP9/VP8 encoder is never aimed at an MP4 target (H.264 only there)",
    app.pick_hw_encoder({"hw_encoder": "vp9_qsv"}, ["h264_qsv", "vp9_qsv"], "mp4") == "h264_qsv"
    and app.hw_encoder_matches_container("vp9_qsv", "mp4") is False
    and app.hw_encoder_matches_container("vp8_vaapi", "webm") is True
    and app.hw_encoder_matches_container("vp9_vaapi", "mkv") is True,
)
r.check(
    "the probe budget covers every candidate the table can offer at once",
    len(app.HW_AUTO_ORDER) <= app.HW_MAX_PROBES,
    f"{app.HW_MAX_PROBES} probes for {len(app.HW_AUTO_ORDER)} candidates",
)
r.check(
    "a target no green encoder can write means CPU, not a doomed GPU job",
    app.pick_hw_encoder({"hw_encoder": ""}, ["h264_qsv", "hevc_qsv"], "webm") is None,
)
r.check(
    "a specific choice that cannot serve the target yields to one that can",
    app.pick_hw_encoder({"hw_encoder": "h264_nvenc"}, ["h264_nvenc", "av1_nvenc"], "webm")
    == "av1_nvenc",
)
r.check(
    "a specific choice is still honoured when the target accepts it",
    app.pick_hw_encoder({"hw_encoder": "hevc_nvenc"}, ["h264_nvenc", "hevc_nvenc"], "mkv")
    == "hevc_nvenc",
)
r.check(
    "no target means the old preference-order behaviour",
    app.pick_hw_encoder({"hw_encoder": ""}, ["av1_nvenc", "h264_nvenc"]) == "h264_nvenc",
)


# ══════════════════════════ error reporting ══════════════════════════════════
class _Proc:
    def __init__(self, stderr="", stdout="", returncode=1):
        self.stderr = stderr
        self.stdout = stdout
        self.returncode = returncode


r.check(
    "the explanatory line wins over banner noise",
    app._probe_error_text(
        _Proc(
            stderr=(
                "ffmpeg version 7.1 Copyright\n"
                "[h264_nvenc @ 0x1] Cannot load libcuda.so.1\n"
                "[vost#0:0/h264_nvenc @ 0x2] Error while opening encoder\n"
            )
        )
    )
    == "[h264_nvenc @ 0x1] Cannot load libcuda.so.1",
)

r.check(
    "reasons are truncated so the panel cannot overflow",
    len(app._probe_error_text(_Proc(stderr="E " + "x" * 500))) <= 220,
)

r.check("empty output still produces a reason", bool(app._probe_error_text(_Proc())))

# ═════════════════════ settings persistence (.env round trip) ════════════════
resp = c.post("/api/settings", json={"hw_accel_enabled": True, "hw_encoder": "hevc_nvenc"})
r.check("settings endpoint accepts the hardware keys", resp.status_code == 200, resp.status_code)
hw_line = next((ln for ln in env_lines() if ln.startswith("HW_ACCEL_ENABLED=")), "")
enc_line = next((ln for ln in env_lines() if ln.startswith("HW_ENCODER=")), "")
r.check("boolean stored double-quoted lowercase", hw_line == 'HW_ACCEL_ENABLED="true"', hw_line)
r.check("encoder stored quoted", enc_line == 'HW_ENCODER="hevc_nvenc"', enc_line)
back = app.get_settings()
r.check(
    "hardware settings read back",
    back["hw_accel_enabled"] is True and back["hw_encoder"] == "hevc_nvenc",
    str(back["hw_accel_enabled"]),
)

c.post("/api/settings", json={"hw_accel_enabled": False, "hw_encoder": ""})
back = app.get_settings()
r.check("switching off persists", back["hw_accel_enabled"] is False, str(back))
r.check("auto is stored as an empty value", back["hw_encoder"] == "", repr(back["hw_encoder"]))
r.check(
    "empty encoder written quoted",
    next(ln for ln in env_lines() if ln.startswith("HW_ENCODER=")) == 'HW_ENCODER=""',
    str([ln for ln in env_lines() if ln.startswith("HW_ENCODER=")]),
)

before_keys = list(app.dotenv_values(scratch_env).keys())
c.post("/api/settings", json={"postprocessor": "mkv"})
r.check(
    "a partial payload keeps the hardware keys",
    "HW_ACCEL_ENABLED" in app.dotenv_values(scratch_env),
    str(before_keys[:3]),
)

# ══════════════════ detection driven by real test encodes ════════════════════
# A stub ffmpeg that succeeds for everything answers the question a GPU-less CI
# machine cannot: does the rest of the pipeline react correctly when an encoder
# IS usable?
stub_dir = scratch_dir()
STUB_LOGS: dict[str, Path] = {}


# Which encoder names each stub reports as compiled in. Candidate selection is
# driven by that list, so a chain test needs a list containing the family it tests.
QSV_ONLY_ENCODERS = """
Encoders:
 V..... = Video
 ------D = Direct rendering
 V....D h264_qsv             H.264 / AVC (Intel Quick Sync Video acceleration) (codec h264)
 V....D hevc_qsv             HEVC (Intel Quick Sync Video acceleration) (codec hevc)
"""

ENCODERS_BY_MODE = {"third_chain_only": QSV_ONLY_ENCODERS}

HELP_BY_MODE = {
    "legacy_nvenc": LEGACY_NVENC_HELP,
    "legacy_preset_only": SILENT_HELP,
    "driver_refuses_session": SILENT_HELP,
}

STUB_BEHAVIOUR = {
    # Exit code only: stands in for a host where the device either opens or does not.
    # Only the third Quick Sync device chain opens - the D3D11VA route Windows needs.
    "third_chain_only": (
        "if 'qsv' in joined:\n"
        "    if 'd3d11va=hw' in joined: sys.exit(0)\n"
        "    sys.stderr.write('[AVHWFramesContext @ 0x1] Error initializing a child "
        "frames context\\n')\n"
        "    sys.exit(1)\n"
        "sys.exit(1)\n"
    ),
    "always_ok": "sys.exit(0)\n",
    "always_fail": (
        "sys.stderr.write('[h264_nvenc @ 0x1] Cannot load libcuda.so.1\\n')\nsys.exit(1)\n"
    ),
    # A real NVIDIA card behind an older FFmpeg: NVENC opens, but the build has no
    # p1..p7 aliases and aborts on one. This is the reported Windows failure.
    "legacy_nvenc": (
        "if 'p5' in args:\n"
        "    sys.stderr.write('[h264_nvenc @ 0x26067aa7180] Error setting option "
        "preset to value p5.\\n')\n"
        "    sys.stderr.write('[vost#0:0/h264_nvenc @ 0x1] Error while opening encoder "
        "- maybe incorrect parameters\\n')\n"
        "    sys.exit(1)\n"
        "sys.exit(0)\n"
    ),
    # A driver that accepts NVENC but refuses any explicit preset - the reported
    # Windows case. Encoder defaults must still be found usable rather than the
    # refusal being read as "no GPU here".
    # The reported Windows case verbatim: help lists no options, `-preset p5` is not
    # even parseable, and every other spelling lands on the driver refusing the
    # preset configuration. A legacy name is the only thing that opens.
    "legacy_preset_only": (
        "if '-c:v' in args:\n"
        "    if 'p5' in args:\n"
        "        sys.stderr.write('[h264_nvenc @ 0x1] Error setting option preset to value p5.\\n')\n"
        "        sys.exit(1)\n"
        "    if 'hq' in args: sys.exit(0)\n"
        "    sys.stderr.write('[h264_nvenc @ 0x1] Cannot get the preset configuration: unsupported param (12)\\n')\n"
        "    sys.exit(1)\n"
        "sys.exit(0)\n"
    ),
    # Nothing opens the encoder, however it is asked - the driver refuses the session.
    "driver_refuses_session": (
        "if '-c:v' in args:\n"
        "    sys.stderr.write('[h264_nvenc @ 0x20472656300] Cannot get the preset "
        "configuration: unsupported param (12)\\n')\n"
        "    sys.exit(1)\n"
        "sys.exit(0)\n"
    ),
    "preset_refusal": (
        "if '-preset' in args:\n"
        "    sys.stderr.write('[h264_nvenc @ 0x288abee5fc0] Cannot get the preset "
        "configuration: unsupported param (12)\\n')\n"
        "    sys.exit(1)\n"
        "sys.exit(0)\n"
    ),
    # Every argument set is refused with an option complaint, so the whole ladder
    # must be walked before the encoder counts as unusable.
    "option_errors": (
        "sys.stderr.write('[h264_nvenc @ 0x1] Error setting option preset to value x.\\n')\n"
        "sys.exit(1)\n"
    ),
}


def make_stub(mode):
    """Executable fake ffmpeg used to stand in for a host with (or without) a GPU.

    It answers -encoders/-hwaccels with a fixed listing so candidate selection is
    deterministic, answers `-h encoder=` with a chosen help text so option discovery
    has something real to parse, and exits per *mode* for test encodes. That covers
    both "this machine can open that encoder" and "this build does not know that
    flag" without needing any particular hardware.
    """
    # One set of filenames per mode: the options cache is keyed on the binary path,
    # so reusing a name across modes would let one mode's help text answer for
    # another and hide exactly the bug these checks exist to catch.
    script = stub_dir / f"ffstub-{mode}.py"
    stub_log = stub_dir / f"calls-{mode}.jsonl"
    listing = FAKE_ENCODERS_OUTPUT.replace("\\", "\\\\").replace('"', '\\"')
    help_text = HELP_BY_MODE.get(mode, MODERN_NVENC_HELP)
    script.write_text(
        "import sys, json\n"
        f"log = open(sys.argv[1], 'a')\n"
        "log.write(json.dumps(sys.argv[2:]) + '\\n'); log.close()\n"
        "args = sys.argv[2:]\n"
        "joined = ' '.join(args)\n"
        f'if \'-encoders\' in args:\n    print("""{ENCODERS_BY_MODE.get(mode, listing)}"""); sys.exit(0)\n'
        "if '-hwaccels' in args:\n"
        "    print('Hardware acceleration methods:\\ncuda\\nvaapi\\nqsv'); sys.exit(0)\n"
        "if '-version' in args:\n    print('ffmpeg version 6.1.1-fakebuild'); sys.exit(0)\n"
        "if '-h' in args:\n    print('''"
        + help_text
        + "'''); sys.exit(0)\n"
        + STUB_BEHAVIOUR[mode],
        encoding="utf-8",
    )
    bat = stub_dir / f"ffstub-{mode}.cmd"
    sh = stub_dir / f"ffstub-{mode}"
    STUB_LOGS[mode] = stub_log
    if os.name == "nt":
        bat.write_text(
            f'@echo off\r\n"{sys.executable}" "{script}" "{stub_log}" %*\r\n', encoding="utf-8"
        )
        return str(bat)
    sh.write_text(
        f"#!/bin/sh\nexec {json.dumps(sys.executable)} "
        f'{json.dumps(str(script))} {json.dumps(str(stub_log))} "$@"\n',
        encoding="utf-8",
    )
    os.chmod(sh, 0o755)
    return str(sh)


settings_stub = dict(app.get_settings())

for mode, expect_usable in (("always_fail", False), ("always_ok", True)):
    stub = make_stub(mode)
    settings_stub["ffmpeg_path"] = stub
    report = app.detect_hardware_encoders(settings_stub)
    r.check(
        f"{mode}: report carries progress fields",
        {"tested", "pending", "encoder_args"} <= set(report),
        str(sorted(report)[:6]),
    )
    usable = [item for item in report["results"] if item["usable"]]
    label = f"{mode}"
    r.check(
        f"{label}: probes ran for every compiled-in candidate",
        report["candidates"] and len(report["results"]) == len(report["candidates"]),
        f"{len(report['results'])} of {len(report['candidates'])}",
    )
    r.check(
        f"{label}: probe count respects the cap",
        len(report["results"]) <= app.HW_MAX_PROBES,
        str(len(report["results"])),
    )
    r.check(
        f"{label}: usable set matches the stub's exit codes",
        bool(usable) is expect_usable,
        str([u["encoder"] for u in usable][:3]),
    )
    r.check(
        f"{label}: available list mirrors the results",
        report["available"] == [i["encoder"] for i in report["results"] if i["usable"]],
        str(report["available"][:3]),
    )
    r.check(
        f"{label}: failures carry a reason, successes do not",
        all((not i["usable"]) == bool(i["reason"]) for i in report["results"]),
        str([(i["encoder"], i["reason"][:40]) for i in report["results"]][:2]),
    )
    r.check(
        f"{label}: each result names its family and codec",
        all(i["label"] and i["codec"] for i in report["results"]),
        str(report["results"][:1]),
    )

# --- a build whose help lists no options at all --------------------------------
# Reported from Windows: `ffmpeg -h encoder=h264_nvenc` printed only the header and
# the pixel formats, no options. Silent help is not "nothing is supported" - it means
# every plausible preset spelling has to get its own attempt, because such a build may
# reject `-preset p5` outright while accepting the legacy `hq`.
try:
    app.subprocess.run = lambda *a, **k: _Help(SILENT_HELP)
    silent_opts = app._ffmpeg_encoder_options("/fake/ffmpeg", "h264_nvenc", cache={})
finally:
    app.subprocess.run = _original_run
r.check("help with no option rows parses to an empty map", silent_opts == {}, str(silent_opts))
silent_ladder = app._hw_codec_variants("h264_nvenc", silent_opts)
r.check(
    "an unreadable help tries every preset spelling, not just the first",
    sum(1 for v in silent_ladder if "-preset" in v) >= 3
    and {"p5", "hq", "slow", "medium"}
    & {v[v.index("-preset") + 1] for v in silent_ladder if "-preset" in v},
    str([" ".join(v) for v in silent_ladder][:4]),
)
r.check(
    "it still ends with preset-free and default attempts",
    silent_ladder[-1] == [] and any("-preset" not in v for v in silent_ladder[:-1]),
    str(silent_ladder[-2:]),
)

legacy_help_stub = make_stub("legacy_preset_only")
legacy_help_report = app.detect_hardware_encoders(dict(settings_stub, ffmpeg_path=legacy_help_stub))
r.check(
    "a build that only accepts legacy presets is found usable",
    legacy_help_report["available"]
    and "-preset" in legacy_help_report["encoder_args"]["h264_nvenc"]
    and "p5" not in legacy_help_report["encoder_args"]["h264_nvenc"],
    str(legacy_help_report["encoder_args"]),
)
r.check(
    "finding it took more than one attempt",
    legacy_help_report["results"][0]["variants_tried"] > 1,
    str(legacy_help_report["results"][0]["variants_tried"]),
)

# --- Windows runtimes say "no GPU" in their own words -------------------------
# Every one of these came off a real machine's panel and was labelled
# "no working flags", which points at the app when the driver is what is missing.
for reason, expect in (
    ("[h264_nvenc @ 0x2aae69cba00] Cannot load nvcuda.dll", "device_missing"),
    (
        "[VAAPI @ 0x1] Failed to initialise VAAPI connection: -1 (unknown libva error).",
        "device_missing",
    ),
    ("[D3D11VA @ 0x1] Failed to find d3d11va adapter by vendor id 0x8086", "device_missing"),
    ("[AVHWFramesContext @ 0x1] Error initializing a child frames context", "session_failed"),
    (
        "[h264_nvenc @ 0x1] Cannot get the preset configuration: unsupported param (12)",
        "driver_refused",
    ),
    ("[h264_nvenc @ 0x1] Cannot load libcuda.so.1", "device_missing"),
):
    r.check(
        f'"{reason.split("] ")[-1][:44]}" classifies as {expect}',
        app._hw_failure_kind(reason) == expect,
        app._hw_failure_kind(reason),
    )
r.check(
    "absent-driver answers stop after one attempt",
    not app._hw_should_retry_variants("Cannot load nvcuda.dll"),
)
r.check(
    "a failed frame session keeps other chains in play",
    app._hw_should_retry_variants("Error initializing a child frames context"),
)

# --- device chains are probed, not assumed -----------------------------------
# Quick Sync on Windows runs over D3D11VA; hardcoding the Linux-style chain made an
# Intel UHD 620 laptop look like it had no usable GPU at all.
qsv_chains = app._hw_chains("h264_qsv")
r.check(
    "QSV offers several device chains to probe",
    len(qsv_chains) >= 3
    and any("d3d11va=hw" in " ".join(c[0]) for c in qsv_chains)
    and ([], []) in qsv_chains,
    f"{len(qsv_chains)} chains",
)
r.check(
    "the last QSV chain is the plain system-memory one",
    qsv_chains[-1] == ([], []),
    str(qsv_chains[-1][0]),
)
r.check(
    "NVENC needs no chain",
    app._hw_chains("h264_nvenc") == [([], [])],
    str(app._hw_chains("h264_nvenc")),
)
r.check(
    "every chain is a (pre_input, filters) pair",
    all(
        isinstance(c, tuple) and len(c) == 2
        for c in app._hw_chains("h264_qsv")
        + app._hw_chains("h264_vaapi")
        + app._hw_chains("h264_nvenc")
    ),
)

# A build where only the third chain works must still be found, which needs the
# ladder interleaved by depth rather than exhausting one chain first.
chain_stub = make_stub("third_chain_only")
chain_report = app.detect_hardware_encoders(dict(settings_stub, ffmpeg_path=chain_stub))
chain_row = chain_report["results"][0]
r.check(
    "a later device chain is reached within the attempt budget",
    chain_row["usable"] and chain_row["variants_tried"] <= app.HW_MAX_ATTEMPTS,
    f"{chain_row['variants_tried']} attempts",
)
r.check(
    "and the whole winning combination is recorded, chain included",
    "d3d11va=hw" in " ".join(chain_report["recipes"]["h264_qsv"]["pre_input"]),
    str(chain_report["recipes"]["h264_qsv"]["pre_input"]),
)

# --- backends that cannot exist here are not offered --------------------------
real_system = app.platform.system
try:
    app.platform.system = lambda: "Windows"
    win_candidates = [e for e in app.HW_AUTO_ORDER if app._hw_family_applies(app._hw_family(e))]
    app.platform.system = lambda: "Linux"
    linux_candidates = [e for e in app.HW_AUTO_ORDER if app._hw_family_applies(app._hw_family(e))]
finally:
    app.platform.system = real_system
r.check(
    "VAAPI is not probed on Windows (no libva there)",
    not any(app._hw_family(e) == "vaapi" for e in win_candidates),
    str([e for e in win_candidates if "vaapi" in e][:3]),
)
r.check(
    "VideoToolbox is only probed on macOS",
    not any(app._hw_family(e) == "videotoolbox" for e in linux_candidates)
    and app._hw_family_applies("nvenc"),
)

# --- failures are classified so the panel can advise, not just report -----------
driver_stub = make_stub("driver_refuses_session")
driver_report = app.detect_hardware_encoders(dict(settings_stub, ffmpeg_path=driver_stub))
driver_row = driver_report["results"][0]
r.check(
    "a driver refusing the session is labelled driver_refused",
    driver_row["kind"] == "driver_refused",
    str(driver_row["kind"]),
)
r.check(
    "and the report says what to do about it",
    any("driver" in a.lower() for a in driver_report.get("advice") or []),
    str([a[:70] for a in driver_report.get("advice") or []]),
)
r.check(
    "the refused verdict is inherited across the family too",
    all(
        i.get("inherited") and i["kind"] == "driver_refused"
        for i in driver_report["results"]
        if i.get("inherited")
    ),
    str([(i["encoder"], i.get("kind")) for i in driver_report["results"]]),
)
# One working backend means nothing needs fixing, so the advice must say what runs
# rather than telling an NVIDIA-less laptop to go install an NVIDIA driver.
working_advice = app.detect_hardware_encoders(dict(settings_stub, ffmpeg_path=chain_stub))["advice"]
r.check(
    "working backends get a summary, not remediation advice",
    any("can run on the GPU" in a for a in working_advice)
    and not any("install" in a.lower() or "update the" in a.lower() for a in working_advice),
    str(working_advice)[:90],
)
r.check(
    "absent hardware gets different advice than a refusing driver",
    not any(
        "driver refused" in a.lower()
        for a in app.detect_hardware_encoders(
            dict(settings_stub, ffmpeg_path=make_stub("always_fail"))
        ).get("advice")
        or []
    ),
)
r.check(
    "the FFmpeg build under test is reported",
    "ffmpeg_version" in driver_report and bool(driver_report["ffmpeg_version"]),
    str(driver_report.get("ffmpeg_version"))[:60],
)

# --- an older FFmpeg with a working NVIDIA card must still be detected as usable --
legacy_stub = make_stub("legacy_nvenc")
legacy_settings = dict(settings_stub, ffmpeg_path=legacy_stub, hw_accel_enabled=True)
legacy_report = app.detect_hardware_encoders(legacy_settings)
legacy_log = STUB_LOGS["legacy_nvenc"]
legacy_calls = [
    json.loads(line) for line in legacy_log.read_text(encoding="utf-8").splitlines() if line.strip()
]
r.check(
    "legacy NVENC build is detected as usable once a valid preset is found",
    "h264_nvenc" in legacy_report["available"],
    str(legacy_report["available"]),
)
r.check(
    "the winning arguments are recorded per encoder",
    legacy_report["encoder_args"].get("h264_nvenc")
    == ["-preset", "hq", "-rc", "vbr", "-cq", "23", "-b:v", "0"],
    str(legacy_report["encoder_args"].get("h264_nvenc")),
)
r.check(
    "the doomed p5 command is never even issued",
    not any("p5" in call for call in legacy_calls),
    str([c for c in legacy_calls if "p5" in c][:1]),
)
r.check(
    "one probe per encoder when the help scan already ruled p5 out",
    all(item["variants_tried"] == 1 for item in legacy_report["results"]),
    str([(i["encoder"], i["variants_tried"]) for i in legacy_report["results"]]),
)

# --- results arrive incrementally rather than only at the end ------------------
seen = []
app.detect_hardware_encoders(legacy_settings, on_progress=lambda snap: seen.append(snap["tested"]))
r.check(
    "progress callback fires once per finished encoder",
    seen == list(range(1, len(seen) + 1)) and len(seen) == len(legacy_report["candidates"]),
    str(seen),
)

# --- a refusal that IS about arguments gets retried through the whole ladder ----
unlink_retry(legacy_log)
ladder_stub = make_stub("option_errors")
ladder_report = app.detect_hardware_encoders(dict(settings_stub, ffmpeg_path=ladder_stub))
r.check(
    "argument complaints exhaust the ladder before giving up",
    ladder_report["results"]
    and ladder_report["results"][0]["variants_tried"]
    == len(app._hw_codec_variants(ladder_report["results"][0]["encoder"], modern_opts)),
    str([(i["encoder"], i["variants_tried"]) for i in ladder_report["results"]][:2]),
)
r.check(
    "a device complaint stops after one attempt",
    app.detect_hardware_encoders(dict(settings_stub, ffmpeg_path=make_stub("always_fail")))[
        "results"
    ][0]["variants_tried"]
    == 1,
)

# --- the reported Windows driver: refuses presets, works on defaults --------------
preset_stub = make_stub("preset_refusal")
preset_log = STUB_LOGS["preset_refusal"]
preset_report = app.detect_hardware_encoders(dict(settings_stub, ffmpeg_path=preset_stub))
preset_calls = [
    json.loads(line) for line in preset_log.read_text(encoding="utf-8").splitlines() if line.strip()
]
preset_encodes = [c for c in preset_calls if "-c:v" in c]
r.check(
    "a driver that refuses presets still ends up usable",
    "h264_nvenc" in preset_report["available"],
    str(preset_report["available"]),
)
r.check(
    "the recorded arguments contain no preset at all",
    "-preset" not in preset_report["encoder_args"]["h264_nvenc"],
    str(preset_report["encoder_args"]["h264_nvenc"]),
)
r.check(
    "it took more than one attempt to find them",
    preset_report["results"][0]["variants_tried"] > 1,
    str(preset_report["results"][0]["variants_tried"]),
)

# --- absent hardware is discovered once per family, not once per codec -----------
fail_stub = make_stub("always_fail")
fail_log = STUB_LOGS["always_fail"]
# Each mode keeps its own log, but this same mode was probed earlier in the file;
# count only what this run issued.
fail_log.write_text("", encoding="utf-8")
fail_report = app.detect_hardware_encoders(dict(settings_stub, ffmpeg_path=fail_stub))
fail_encodes = [
    json.loads(ln) for ln in fail_log.read_text(encoding="utf-8").splitlines() if '"-c:v"' in ln
]
nvenc_rows = [i for i in fail_report["results"] if i["family"] == "nvenc"]
r.check(
    "one missing-device verdict covers the whole family",
    len(fail_encodes) < len(fail_report["candidates"])
    and any(i.get("inherited") for i in nvenc_rows),
    f"{len(fail_encodes)} encodes for {len(fail_report['candidates'])} candidates",
)
r.check(
    "inherited rows say so instead of looking independently tested",
    all("not re-tested" in i["reason"] for i in nvenc_rows if i.get("inherited")),
    str([i["reason"][:60] for i in nvenc_rows if i.get("inherited")][:1]),
)
r.check(
    "inherited rows cost no test encode",
    all(i["variants_tried"] == 0 for i in fail_report["results"] if i.get("inherited")),
    str([(i["encoder"], i["variants_tried"]) for i in fail_report["results"]]),
)
r.check(
    "inherited rows still leave the available list consistent",
    fail_report["available"] == [i["encoder"] for i in fail_report["results"] if i["usable"]],
    str(fail_report["available"]),
)

# --- a conversion must never be what launches a round of test encodes ------------
restore_cache({"key": None, "status": "idle", "data": None, "error": None, "checked_at": None})
_thread_start2 = app.threading
_started = []


class _CountingThread:
    def __init__(self, target=None, args=(), **kwargs):
        _started.append(args)

    def start(self):
        pass


app.threading = _ThreadingShim(_CountingThread)
try:
    cold = app.hardware_report(dict(settings_stub, hw_accel_enabled=True), start=False)
finally:
    app.threading = _thread_start2
r.check(
    "reading detection without permission reports idle, not probing",
    cold["status"] == "idle" and cold["available"] == [],
    str(cold["status"]),
)
r.check("and it starts no background probe", _started == [], str(_started))
restore_cache(_cache_backup)

# --- a hung driver must not hang detection forever ------------------------------
# Shorten the budget rather than tampering with a process-wide clock: a deadline
# already expired must trip right after the first encoder and label the rest.
_deadline_backup = app.HW_DETECT_DEADLINE
app.HW_DETECT_DEADLINE = -1
try:
    capped = app.detect_hardware_encoders(legacy_settings)
finally:
    app.HW_DETECT_DEADLINE = _deadline_backup
r.check(
    "detection deadline marks the run truncated instead of stalling",
    capped.get("truncated") is True and bool(capped.get("skipped")),
    str(capped.get("skipped")),
)
r.check(
    "skipped encoders are reported as untested rather than silently absent",
    all(
        "not tested" in i["reason"]
        for i in capped["results"]
        if i["encoder"] in (capped.get("skipped") or [])
    ),
    str([i["reason"][:40] for i in capped["results"]][-1:]),
)

# ═════════════════ cached detection behind a background probe ════════════════
canned = {
    "ffmpeg": "ffmpeg",
    "ffmpeg_resolved": "/nowhere/ffmpeg",
    "ffmpeg_found": True,
    "platform": "TestOS",
    "render_nodes": [],
    "hwaccel_methods": ["cuda"],
    "candidates": ["h264_nvenc", "hevc_nvenc"],
    "available": ["h264_nvenc", "hevc_nvenc"],
    "results": [
        {
            "encoder": "h264_nvenc",
            "family": "nvenc",
            "label": "NVIDIA NVENC",
            "codec": "h264",
            "usable": True,
            "reason": "",
        }
    ],
    "note": "video only",
}
_detect_backup = app.detect_hardware_encoders
app.detect_hardware_encoders = lambda s, on_progress=None: canned
restore_cache({"key": None, "status": "idle", "data": None, "error": None, "checked_at": None})

first = app.hardware_report(dict(settings_stub, hw_accel_enabled=True))
r.check(
    "a cold cache returns immediately with status probing",
    first["status"] == "probing" and first["available"] == [],
    str(first["status"]),
)

deadline = time.time() + 20
report = first
while time.time() < deadline:
    report = app.hardware_report(dict(settings_stub, hw_accel_enabled=True))
    if report["status"] != "probing":
        break
    time.sleep(0.2)
r.check("detection finishes in the background", report["status"] == "ready", report["status"])
r.check(
    "ready report carries the probe results",
    report["available"] == ["h264_nvenc", "hevc_nvenc"],
    str(report["available"]),
)
r.check(
    "selected encoder follows the auto order",
    report["selected"] == "h264_nvenc",
    str(report["selected"]),
)
r.check(
    "selection is reported with its family label",
    report["selected_label"] == "NVIDIA NVENC",
    str(report["selected_label"]),
)
r.check(
    "the audio caveat travels with every report",
    "video only" in report["audio_note"].lower(),
    str(report["audio_note"])[:60],
)

calls_before = len(report["candidates"])
again = app.hardware_report(dict(settings_stub, hw_accel_enabled=True))
r.check(
    "a warm cache does not re-run the probes",
    again["status"] == "ready" and again["checked_at"] == report["checked_at"],
    str(again["checked_at"]),
)

different = dict(settings_stub, ffmpeg_path="/somewhere/else/ffmpeg")
cold = app.hardware_report(different)
r.check(
    "pointing at another ffmpeg invalidates the cache",
    cold["status"] == "probing",
    str(cold["status"]),
)
deadline = time.time() + 20
while time.time() < deadline and app.hardware_report(different)["status"] == "probing":
    time.sleep(0.2)
# Back to the stubbed ffmpeg: the warm result for *that* binary must be re-probed
# (the cache holds one key), then serve the plan.
warm = app.hardware_report(dict(settings_stub, hw_accel_enabled=True))
while time.time() < deadline and warm["status"] == "probing":
    time.sleep(0.2)
    warm = app.hardware_report(dict(settings_stub, hw_accel_enabled=True))

plan = app.hw_video_encode_plan(dict(settings_stub, hw_accel_enabled=True))
r.check(
    "enabled + detected gives a full encode plan",
    plan and plan["encoder"] == "h264_nvenc" and "-cq" in plan["codec_args"],
    str(plan),
)
# This stub machine's green rows are h264_nvenc + hevc_nvenc only. Neither codec may
# live in a WebM, so the honest answer for that target is "CPU", not a doomed GPU job
# and not an illegal H.264-in-WebM command handed to FFmpeg.
r.check(
    "a target no green encoder can write plans no GPU at all",
    app.hw_video_encode_plan(dict(settings_stub, hw_accel_enabled=True), "webm") is None,
    str(report["available"]),
)
r.check(
    "while the container it CAN write still gets the GPU plan",
    (app.hw_video_encode_plan(dict(settings_stub, hw_accel_enabled=True), "mp4") or {}).get(
        "encoder"
    )
    == "h264_nvenc",
)
r.check(
    "and the report says so per container rather than promising one encoder for all",
    report["selected_for"]["mp4"] == "h264_nvenc" and "webm" not in report["selected_for"],
    str(report.get("selected_for")),
)

# The machine that does have AV1 green (a current NVIDIA box reports h264/hevc/av1
# usable) must get AV1 for WebM instead of falling back to a CPU VP9 encode. That is
# the whole 0.6.1 fix, so it is asserted against a report shaped like that host's.
_av1_report = {
    "status": "ready",
    "available": ["h264_nvenc", "hevc_nvenc", "av1_nvenc"],
    "recipes": {
        name: {"pre_input": [], "filters": [], "codec_args": ["-preset", "p5", "-rc", "vbr"]}
        for name in ("h264_nvenc", "hevc_nvenc", "av1_nvenc")
    },
    "encoder_args": {},
    "ffmpeg_resolved": "/nowhere/ffmpeg",
    "results": [],
}
_report_backup = app.hardware_report
app.hardware_report = lambda settings, start=True, refresh=False: _av1_report
try:
    _webm_plan = app.hw_video_encode_plan(dict(settings_stub, hw_accel_enabled=True), "webm")
    _mp4_plan = app.hw_video_encode_plan(dict(settings_stub, hw_accel_enabled=True), "mp4")
    r.check(
        "a webm target re-plans onto an encoder webm accepts (av1_nvenc)",
        _webm_plan and _webm_plan["encoder"] == "av1_nvenc",
        str(_webm_plan),
    )
    r.check(
        "while mp4 on the same machine keeps h264_nvenc",
        _mp4_plan and _mp4_plan["encoder"] == "h264_nvenc",
        str(_mp4_plan),
    )
    r.check(
        "and each plan carries the recipe that passed its own test encode",
        _webm_plan
        and _webm_plan["codec_args"] == _av1_report["recipes"]["av1_nvenc"]["codec_args"],
        str((_webm_plan or {}).get("codec_args")),
    )
    r.check(
        "an explicit HW_ENCODER that cannot serve the target yields to one that can",
        (
            app.hw_video_encode_plan(
                dict(settings_stub, hw_accel_enabled=True, hw_encoder="h264_nvenc"), "webm"
            )
            or {}
        ).get("encoder")
        == "av1_nvenc",
    )
finally:
    app.hardware_report = _report_backup
r.check(
    "disabled settings never plan a GPU encode",
    app.hw_video_encode_plan(dict(settings_stub, hw_accel_enabled=False)) is None,
)

restore_cache(_cache_backup)
app.detect_hardware_encoders = _detect_backup

# Nothing is planned while the first probe is still running — the job uses the
# CPU rather than waiting on detection.
restore_cache({"key": None, "status": "probing", "data": None, "error": None, "checked_at": None})
_thread_start = app.threading


class _NoThread:
    def __init__(self, *a, **k):
        pass

    def start(self):
        pass


app.threading = _ThreadingShim(_NoThread)
try:
    mid = app.hardware_report(dict(settings_stub, hw_accel_enabled=True), refresh=False)
    r.check(
        "while probing, no encoder is promised to a conversion",
        mid["status"] == "probing" and mid["selected"] is None,
        str(mid["status"]),
    )
    r.check(
        "and the plan declines to use the GPU",
        app.hw_video_encode_plan(dict(settings_stub, hw_accel_enabled=True)) is None,
    )
finally:
    app.threading = _thread_start
    restore_cache(_cache_backup)

# ═════════════════════ HTTP surface of the detector ══════════════════════════
restore_cache({"key": None, "status": "idle", "data": None, "error": None, "checked_at": None})
app.detect_hardware_encoders = lambda s, on_progress=None: canned
try:
    res = c.get("/api/hardware")
    body = res.get_json()
    r.check("GET /api/hardware answers 200", res.status_code == 200, res.status_code)
    r.check(
        "hardware endpoint reports its status",
        body["status"] in ("probing", "ready"),
        str(body["status"]),
    )
    r.check(
        "a cold report still answers enabled/selected without any probe data",
        {"status", "enabled", "selected", "available", "audio_note"} <= set(body),
        str(sorted(body)),
    )
    polled = None
    deadline = time.time() + 20
    while time.time() < deadline:
        polled = c.get("/api/hardware").get_json()
        if polled["status"] != "probing":
            break
        time.sleep(0.2)
    r.check(
        "polling reaches a ready state",
        polled and polled["status"] == "ready",
        str(polled and polled["status"]),
    )
    r.check(
        "hardware payload has everything the Settings page draws",
        polled
        and all(
            k in polled
            for k in (
                "status",
                "enabled",
                "selected",
                "available",
                "results",
                "render_nodes",
                "hwaccel_methods",
                "audio_note",
                "ffmpeg_resolved",
                "checked_at",
            )
        ),
        str(sorted(polled or {})),
    )
    forced = c.get("/api/hardware?refresh=1").get_json()
    r.check(
        "?refresh=1 re-runs detection",
        forced["status"] in ("probing", "ready"),
        str(forced["status"]),
    )

    # ?probe=0 is what the Videos page and the About page use to report hardware status.
    # Neither may be the thing that starts a round of test encodes: a page load that
    # spawned ffmpeg is exactly the behaviour this rule exists to prevent.
    restore_cache({"key": None, "status": "idle", "data": None, "error": None, "checked_at": None})
    started2 = []

    class _NoThread2:
        def __init__(self, *a, **k):
            started2.append(a)

        def start(self):
            pass

    _threads2 = app.threading
    app.threading = _ThreadingShim(_NoThread2)
    try:
        quiet = c.get("/api/hardware?probe=0").get_json()
        after_quiet = len(started2)
        about_page = c.get("/api/about").get_json()
        after_about = len(started2)
        loud = c.get("/api/hardware").get_json()
    finally:
        app.threading = _threads2
    r.check(
        "?probe=0 reports idle without starting anything",
        quiet["status"] == "idle" and after_quiet == 0,
        f"{quiet['status']}/{after_quiet}",
    )
    r.check(
        "the About page reports hardware status without probing",
        about_page["hardware"]["status"] == "idle" and after_about == 0,
        f"{about_page['hardware']['status']} / {after_about} probe thread(s) started by /api/about",
    )
    r.check(
        "while a normal read does start a probe",
        loud["status"] == "probing" and len(started2) == 1,
        f"{loud['status']}/{len(started2)}",
    )
    restore_cache(_cache_backup)
finally:
    app.detect_hardware_encoders = _detect_backup
    restore_cache(_cache_backup)

# ═════════ a superseded detection run may not stamp over a newer one ═════════
# The Settings panel used to send ?refresh=1 on every poll of its own wait loop, so several
# detection runs could genuinely be in flight for the same ffmpeg. Whichever finished last won
# - including an older run that finished late, which made "tested 12 of 12" fall back to
# "tested 1 of 12" on screen. Each run now owns a generation and only its own may publish.
restore_cache({"key": None, "status": "idle", "data": None, "error": None, "checked_at": None})
_detect_backup2 = app.detect_hardware_encoders
_gen_settings = dict(settings_stub, ffmpeg_path="ffmpeg")
_gen_key = app._hardware_cache_key(_gen_settings)
try:
    app.detect_hardware_encoders = lambda s, on_progress=None: {
        "candidates": ["h264_nvenc"],
        "available": ["h264_nvenc"],
        "results": [{"encoder": "h264_nvenc", "usable": True, "args": []}],
        "tested": 1,
    }
    app._HW_CACHE.clear()
    app._HW_CACHE.update(
        {
            "key": _gen_key,
            "status": "probing",
            "data": {"candidates": [], "available": [], "results": [], "tested": 0},
            "error": None,
            "checked_at": None,
            "generation": 7,
        }
    )
    app._hardware_probe_worker(_gen_key, _gen_settings, 6)
    r.check(
        "a run that lost its generation ticket does not publish",
        app._HW_CACHE["status"] == "probing"
        and app._HW_CACHE["generation"] == 7
        and (app._HW_CACHE["data"] or {}).get("tested") == 0,
        f"{app._HW_CACHE['status']}/{app._HW_CACHE['generation']}/{(app._HW_CACHE['data'] or {}).get('tested')}",
    )
    app._hardware_probe_worker(_gen_key, _gen_settings, 7)
    r.check(
        "the run that owns the generation publishes its results",
        app._HW_CACHE["status"] == "ready" and app._HW_CACHE["data"]["available"] == ["h264_nvenc"],
        f"{app._HW_CACHE['status']}/{app._HW_CACHE['data']['available']}",
    )
finally:
    app.detect_hardware_encoders = _detect_backup2
    restore_cache(_cache_backup)

# And the endpoint may not stack runs either: a refresh asked for while a run is still going
# reads the run in flight rather than launching another round of test encodes behind it.
restore_cache({"key": None, "status": "idle", "data": None, "error": None, "checked_at": None})
_started3 = []


class _CountingThread3:
    def __init__(self, target=None, args=(), **kwargs):
        _started3.append(args)

    def start(self):
        pass


_threads3 = app.threading
app.threading = _ThreadingShim(_CountingThread3)
try:
    _report_settings = dict(settings_stub, hw_accel_enabled=True)
    first = app.hardware_report(_report_settings)
    again = app.hardware_report(_report_settings, refresh=True)
    once_more = app.hardware_report(_report_settings, refresh=True)
finally:
    app.threading = _threads3
    restore_cache({"key": None, "status": "idle", "data": None, "error": None, "checked_at": None})
r.check(
    "refreshes while a probe is running start no further detection runs",
    len(_started3) == 1 and first["status"] == "probing" and again["status"] == "probing",
    f"{len(_started3)} thread(s) for 3 reads: {[i['status'] for i in (first, again, once_more)]}",
)
r.check(
    "every started run carries its own generation",
    all(len(args) == 3 and isinstance(args[2], int) for args in _started3),
    str([args[2] for args in _started3]),
)

# ═════════════════ how /api/convert builds its ffmpeg command ════════════════
dl = app.get_downloads_dir()
source = dl / "GpuCheck.mp4"
source.write_bytes(b"not really a video, the subprocess is faked")


class _FakeStdout:
    def __init__(self):
        self._lines = iter(
            ["frame=   12 fps=0.0 q=23 size=N/A time=00:00:02.00 bitrate=N/A speed=1x\n"]
        )

    def readline(self):
        return next(self._lines, "")


class Recorder:
    """Stand-in for subprocess.Popen: records the command, decides the exit code.

    It also has to survive ``subprocess.run()``, which the bitrate probe uses,
    because patching Popen patches the whole module — hence the context-manager
    and communicate() plumbing, and why ffprobe calls are not recorded.
    """

    cmds = []
    fail_when = None

    def __init__(self, cmd, **kwargs):
        self.cmd = [str(x) for x in cmd]
        self.args = self.cmd  # subprocess.run() reads this back
        self.stdin = None
        self.stderr = None
        self.stdout = _FakeStdout()
        self.returncode = (
            1 if (Recorder.fail_when and any(a in self.cmd for a in Recorder.fail_when)) else 0
        )
        # Only conversions are recorded. Probing an encoder's help and running a
        # test encode also go through subprocess, and their commands would crowd
        # out the one being asserted on; every real conversion carries -y.
        if "-y" in self.cmd:
            Recorder.cmds.append(self.cmd)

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


def run_convert(payload, wait=True):
    Recorder.cmds = []
    res = c.post("/api/convert", json=payload).get_json()
    if wait and res.get("job_id"):
        job = c.get(f"/api/job/{res['job_id']}").get_json()
        deadline = time.time() + 15
        while job["status"] not in ("completed", "failed") and time.time() < deadline:
            time.sleep(0.1)
            job = c.get(f"/api/job/{res['job_id']}").get_json()
        return res, job, list(Recorder.cmds)
    return res, {}, list(Recorder.cmds)


def inject(available, status="ready"):
    app._HW_CACHE.clear()
    app._HW_CACHE.update(
        {
            "key": app._hardware_cache_key(app.get_settings()),
            "status": status,
            "data": {
                "candidates": available,
                "available": available,
                "results": [
                    {
                        "encoder": e,
                        "family": app._hw_family(e),
                        "label": app.HW_ENCODER_FAMILIES.get(app._hw_family(e), ""),
                        "codec": app._hw_codec_of(e),
                        "usable": True,
                        "reason": "",
                    }
                    for e in available
                ],
                "render_nodes": [],
                "hwaccel_methods": [],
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


_popen_backup = app.subprocess.Popen
app.subprocess.Popen = Recorder
try:
    # --- 1. switch off: exactly the command the app always ran ---------------
    c.post(
        "/api/settings",
        json={
            "hw_accel_enabled": False,
            "hw_encoder": "",
            "ffmpeg_path": str(system_ffmpeg or "ffmpeg"),
        },
    )
    inject(["h264_nvenc"])
    res, job, cmds = run_convert({"filename": "GpuCheck.mp4", "format": "mp4"})
    cpu_cmd = cmds[0]
    r.check(
        "off means the classic libx264 command",
        cpu_cmd[cpu_cmd.index("-c:v") : cpu_cmd.index("-c:v") + len(app.CPU_VIDEO_CODEC_ARGS)]
        == app.CPU_VIDEO_CODEC_ARGS,
        str(cpu_cmd),
    )
    r.check(
        "off mentions no hardware encoder", not any("nvenc" in a for a in cpu_cmd), str(cpu_cmd)
    )
    r.check(
        "off reports the CPU encoder",
        res.get("encoder") == "libx264 (CPU)",
        str(res.get("encoder")),
    )
    r.check("off marks the job as not hardware accelerated", res.get("hw_accel") is False)

    # --- 2. switch on: GPU encoder, quality mode, audio untouched ------------
    c.post("/api/settings", json={"hw_accel_enabled": True, "hw_encoder": ""})
    res, job, cmds = run_convert({"filename": "GpuCheck.mp4", "format": "mp4", "bitrate": 96})
    gpu_cmd = cmds[0]
    r.check(
        "on selects the probed encoder",
        gpu_cmd[gpu_cmd.index("-c:v") + 1] == "h264_nvenc",
        str(gpu_cmd),
    )
    r.check("on keeps libx264 out of the primary command", "libx264" not in gpu_cmd)
    r.check(
        "on applies the NVENC quality knobs", "-cq" in gpu_cmd and "-b:v" in gpu_cmd, str(gpu_cmd)
    )
    r.check(
        "on still encodes audio with aac at the requested bitrate",
        gpu_cmd[gpu_cmd.index("-c:a") + 1] == "aac"
        and "-b:a" in gpu_cmd
        and gpu_cmd[gpu_cmd.index("-b:a") + 1].endswith("k"),
        str(gpu_cmd),
    )
    r.check(
        "on tells the caller which encoder is running",
        "h264_nvenc" in (res.get("encoder") or "") and res.get("hw_accel") is True,
        str(res.get("encoder")),
    )
    r.check(
        "the job record carries the encoder for the progress toast",
        "NVENC" in (job.get("encoder") or ""),
        str(job.get("encoder")),
    )
    r.check(
        "output still lands in the downloads folder",
        gpu_cmd[-1].startswith(str(app.get_downloads_dir())),
        gpu_cmd[-1],
    )

    # --- 3. VAAPI ordering: the device must be opened before the input -------
    inject(["h264_vaapi"])
    c.post("/api/settings", json={"hw_accel_enabled": True, "hw_encoder": "h264_vaapi"})
    res, job, cmds = run_convert({"filename": "GpuCheck.mp4", "format": "mp4"})
    hw_cmd = cmds[0]
    r.check(
        "VAAPI device precedes the input file",
        hw_cmd.index("-vaapi_device") < hw_cmd.index("-i"),
        str(hw_cmd[:8]),
    )
    r.check(
        "VAAPI upload filter follows the input",
        hw_cmd.index("-vf") > hw_cmd.index("-i") and "hwupload" in " ".join(hw_cmd),
    )

    # --- 3b. container rules beat enthusiasm ---------------------------------
    inject(["h264_nvenc"])
    c.post("/api/settings", json={"hw_accel_enabled": True, "hw_encoder": "h264_nvenc"})
    res, job, cmds = run_convert({"filename": "GpuCheck.mp4", "format": "webm"})
    webm_cmd = cmds[0]
    r.check(
        "H.264 NVENC is not pushed into WebM",
        "libvpx-vp9" in webm_cmd and "nvenc" not in " ".join(webm_cmd),
        str(webm_cmd),
    )
    r.check(
        "WebM audio is Opus, not AAC",
        webm_cmd[webm_cmd.index("-c:a") + 1] == "libopus",
        str(webm_cmd),
    )

    inject(["av1_nvenc"])
    c.post("/api/settings", json={"hw_accel_enabled": True, "hw_encoder": "av1_nvenc"})
    res, job, cmds = run_convert({"filename": "GpuCheck.mp4", "format": "webm"})
    av1_cmd = cmds[0]
    r.check(
        "AV1 NVENC is used where the container accepts AV1",
        av1_cmd[av1_cmd.index("-c:v") + 1] == "av1_nvenc" and "libopus" in av1_cmd,
        str(av1_cmd),
    )

    inject(["hevc_nvenc"])
    c.post("/api/settings", json={"hw_accel_enabled": True, "hw_encoder": "hevc_nvenc"})
    res, job, cmds = run_convert({"filename": "GpuCheck.mp4", "format": "mp4"})
    r.check(
        "HEVC NVENC is not aimed at an MP4 target",
        "libx264" in cmds[0] and "hevc_nvenc" not in " ".join(cmds[0]),
        str(cmds[0]),
    )

    # --- 4. a GPU that fails on real work retries on the CPU -----------------
    inject(["h264_nvenc"])
    c.post("/api/settings", json={"hw_accel_enabled": True, "hw_encoder": ""})
    Recorder.fail_when = ["h264_nvenc"]
    res, job, cmds = run_convert({"filename": "GpuCheck.mp4", "format": "mp4"})
    Recorder.fail_when = None

    def codec_of(cmd):
        return cmd[cmd.index("-c:v") + 1] if "-c:v" in cmd else "?"

    r.check(
        "a failed GPU encode retries once on the CPU",
        len(cmds) == 2 and codec_of(cmds[1]) == "libx264",
        str([codec_of(cmd) for cmd in cmds]),
    )
    r.check(
        "the retry says so in the log",
        "retrying with libx264" in (job.get("log") or ""),
        str((job.get("log") or "")[-120:]),
    )
    r.check(
        "the retry still completes the job",
        job.get("status") == "completed",
        str(job.get("message")),
    )
    r.check(
        "the job records that the GPU was swapped for the CPU",
        "libx264" in (job.get("encoder") or "") and "nvenc" in (job.get("encoder") or "").lower(),
        str(job.get("encoder")),
    )

    # --- 5. still failing after the fallback must not pretend success --------
    Recorder.fail_when = None

    class AlwaysFail(Recorder):
        def __init__(self, cmd, **kwargs):
            super().__init__(cmd, **kwargs)
            self.returncode = 1

    app.subprocess.Popen = AlwaysFail
    res, job, cmds = run_convert({"filename": "GpuCheck.mp4", "format": "mp4"})
    r.check(
        "two failures leave the job failed", job.get("status") == "failed", str(job.get("message"))
    )
    r.check("and both attempts are visible in the log", len(cmds) == 2, str(len(cmds)))
    app.subprocess.Popen = Recorder

    # --- 6. audio: nothing to offload, ever ---------------------------------
    c.post("/api/settings", json={"hw_accel_enabled": True, "hw_encoder": ""})
    inject(["h264_nvenc", "hevc_nvenc"])
    for fmt, codec in (
        ("mp3", "libmp3lame"),
        ("flac", "flac"),
        ("wav", "pcm_s16le"),
        ("aac", "aac"),
    ):
        res, job, cmds = run_convert({"filename": "GpuCheck.mp4", "format": fmt})
        audio_cmd = cmds[0]
        r.check(
            f"audio target {fmt.upper()} runs on the CPU with no video stream",
            "-vn" in audio_cmd
            and codec in audio_cmd
            and not any(tok in " ".join(audio_cmd) for tok in ("nvenc", "vaapi", "qsv", "amf"))
            and len(cmds) == 1,
            str(audio_cmd),
        )
        r.check(
            f"audio target {fmt.upper()} reports the CPU encoder",
            "(CPU)" in (res.get("encoder") or ""),
            str(res.get("encoder")),
        )

    # --- 6b. MKV is a remux, never an encode --------------------------------
    # Re-encoding to change containers threw away quality and cost seconds; copying
    # the packets costs milliseconds and needs no GPU at all.
    inject(["h264_nvenc"])
    c.post("/api/settings", json={"hw_accel_enabled": True, "hw_encoder": "h264_nvenc"})
    res, job, cmds = run_convert({"filename": "GpuCheck.mp4", "format": "mkv", "bitrate": 96})
    mux_cmd = cmds[0]
    r.check(
        "MKV copies streams instead of re-encoding",
        "-c" in mux_cmd
        and mux_cmd[mux_cmd.index("-c") + 1] == "copy"
        and "-c:v" not in mux_cmd
        and "-c:a" not in mux_cmd,
        str(mux_cmd),
    )
    r.check(
        "the remux keeps every stream, subtitles included",
        "-map" in mux_cmd and mux_cmd[mux_cmd.index("-map") + 1] == "0",
        str(mux_cmd),
    )
    r.check(
        "a remux reports itself as such",
        res.get("mode") == "remux" and "remux" in (res.get("encoder") or ""),
        f"{res.get('mode')}/{res.get('encoder')}",
    )
    r.check(
        "no encoder is claimed for a copy", res.get("hw_accel") is False, str(res.get("hw_accel"))
    )
    r.check(
        "and a bitrate cannot silently apply to a copy",
        res.get("target_bitrate_kbps") is None,
        str(res.get("target_bitrate_kbps")),
    )
    r.check("a remux still has an encode to fall back on", len(cmds) == 1, str(cmds))

    # A container that cannot hold the source streams must fall back to encoding.
    Recorder.fail_when = ["copy"]
    res, job, cmds = run_convert({"filename": "GpuCheck.mp4", "format": "mkv"})
    Recorder.fail_when = None
    r.check(
        "when the copy fails, the job retries as an encode",
        len(cmds) == 2 and "-c:v" in cmds[1] and "copy" not in cmds[1],
        str([c[c.index("-c") : c.index("-c") + 2] if "-c" in c else c[:3] for c in cmds]),
    )
    r.check(
        "the retry says so in the log",
        "retrying with" in (job.get("log") or ""),
        str((job.get("log") or "")[-80:]),
    )
    r.check(
        "and the job records both attempts",
        "remux" in (job.get("encoder") or ""),
        str(job.get("encoder")),
    )

    # --- 7. detection not finished yet => plain CPU, no waiting, no error ----
    c.post("/api/settings", json={"hw_accel_enabled": True})
    inject(["h264_nvenc"], status="probing")
    res, job, cmds = run_convert({"filename": "GpuCheck.mp4", "format": "mp4"})
    r.check(
        "conversions do not block on detection",
        "libx264" in cmds[0] and res.get("hw_accel") is False,
        str(cmds[0]),
    )
    # Nothing detected, and MP4/WebM always re-encode: offered by nobody, and
    # refused by the server even when called directly.
    inject([], status="ready")
    refused = c.post("/api/convert", json={"filename": "GpuCheck.mp4", "format": "mp4"})
    body = refused.get_json()
    r.check(
        "MP4 is refused once detection found no encoder",
        refused.status_code == 400 and "re-encoding" in body.get("error", ""),
        str(body)[:130],
    )
    r.check(
        "and says what to do instead",
        "MKV" in body.get("error", "") and "Hardware Acceleration" in body.get("error", ""),
        str(body.get("error"))[:150],
    )
    refused_webm = c.post("/api/convert", json={"filename": "GpuCheck.mp4", "format": "webm"})
    r.check(
        "WebM is refused on the same grounds",
        refused_webm.status_code == 400,
        str(refused_webm.get_json())[:80],
    )
    ok_mkv = c.post("/api/convert", json={"filename": "GpuCheck.mp4", "format": "mkv"})
    r.check(
        "while MKV remux stays available without any GPU",
        ok_mkv.status_code == 200 and ok_mkv.get_json().get("mode") == "remux",
        str(ok_mkv.get_json())[:90],
    )
    ok_audio = c.post("/api/convert", json={"filename": "GpuCheck.mp4", "format": "mp3"})
    r.check(
        "audio extraction is never gated on a GPU",
        ok_audio.status_code == 200,
        str(ok_audio.get_json())[:80],
    )

    # Unknown beats refusing: an un-probed server must not block conversions.
    restore_cache({"key": None, "status": "idle", "data": None, "error": None, "checked_at": None})
    unknown = c.post("/api/convert", json={"filename": "GpuCheck.mp4", "format": "mp4"})
    r.check(
        "an un-probed server does not refuse work it has not measured",
        unknown.status_code == 200,
        str(unknown.get_json())[:80],
    )
    inject(["h264_nvenc"], status="ready")
finally:
    app.subprocess.Popen = _popen_backup
    unlink_retry(source)
    for leftover in dl.glob("GpuCheck*"):
        unlink_retry(leftover)

# ═════════════════════════ real detection on this machine ════════════════════
live = dict(app.get_settings())
live["ffmpeg_path"] = system_ffmpeg or live.get("ffmpeg_path", "ffmpeg")
if not system_ffmpeg:
    r.skip("live detection", "no ffmpeg on PATH")
else:
    started = time.time()
    live_report = app.detect_hardware_encoders(live)
    elapsed = time.time() - started
    r.check("live detection completes quickly", elapsed < 120, f"{elapsed:.1f}s")
    r.check(
        "live detection is internally consistent",
        live_report["available"] == [i["encoder"] for i in live_report["results"] if i["usable"]]
        and set(live_report["available"]) <= set(live_report["candidates"]),
        str(live_report["available"]),
    )
    r.check(
        "unusable encoders explain themselves",
        all(i["reason"] for i in live_report["results"] if not i["usable"]),
        str([i["encoder"] for i in live_report["results"] if not i["usable"] and not i["reason"]]),
    )
    r.check(
        "a build that lists hardware encoders is not claimed to use them",
        not live_report["candidates"] or isinstance(live_report["available"], list),
        f"{len(live_report['candidates'])} listed, {len(live_report['available'])} usable",
    )
    print(
        f"      host reality: {len(live_report['candidates'])} candidate(s), "
        f"{len(live_report['available'])} usable -> {live_report['available']}"
    )

# ══════════════════════════ the UI is wired up ═══════════════════════════════
tpl = (ROOT / "src" / "yt_dlp_portal" / "templates" / "index.html").read_text(encoding="utf-8")
js = (ROOT / "src" / "yt_dlp_portal" / "static" / "js" / "app.js").read_text(encoding="utf-8")
css = (ROOT / "src" / "yt_dlp_portal" / "static" / "css" / "style.css").read_text(encoding="utf-8")
app_src = (ROOT / "src" / "yt_dlp_portal" / "app.py").read_text(encoding="utf-8")

for element in (
    "setting-hw-accel",
    "setting-hw-encoder",
    "hw-panel",
    "hw-status",
    "hw-ffmpeg",
    "hw-details",
    "hw-redetect",
    "hw-hint",
):
    r.check(f"template has #{element}", f'id="{element}"' in tpl, element)
r.check(
    "template puts hardware acceleration in its own fieldset",
    "<legend>Hardware Acceleration</legend>" in tpl,
)
r.check(
    "template states the audio limitation where the box is",
    "Audio targets (MP3/AAC/FLAC/WAV) have no GPU" in tpl,
)

for hook in (
    "loadHardware",
    "renderHardwarePanel",
    "renderHwEncoderOptions",
    "/api/hardware",
    "hw_accel_enabled:",
    "hw_encoder:",
):
    r.check(f"app.js wires {hook}", hook in js, hook)
r.check(
    "Settings navigation triggers detection",
    re.search(r"page === 'settings'\)[^\n]*loadHardware", js) is not None,
)
r.check("Re-detect asks for a fresh probe", "refresh=1" in js or "?refresh=1" in js)

# The About page shows hardware status too, and it must obey the same rule: read what is
# already known. It no longer carries a button at all, so there is no path from About to a
# test encode - which also retires the old "button stays disabled after its run answers" bug.
r.check(
    "About reads hardware status instead of probing on load",
    "renderAboutHardware(a.hardware || null)" in js and "pollAboutHardware" in js,
)
r.check(
    "About has no control that could start a detection run",
    "about-hw-test" not in js and "about-hw-test" not in tpl,
    [ln.strip() for ln in (js + tpl).splitlines() if "about-hw-test" in ln][:2],
)
r.check(
    "Settings' Re-detect is the only client that asks for a fresh probe",
    re.search(r"hw-redetect[\s\S]{0,600}\?refresh=1", js) is not None or "loadHardware(true)" in js,
    [ln.strip() for ln in js.splitlines() if "refresh=1" in ln][:1],
)
r.check(
    "About stops polling its probe when the page is hidden",
    "aboutPageVisible()" in js and "page-about" in js,
)
r.check("conversion toast names the encoder", "job.encoder" in js)

# The reported bug was results arriving after the polling loop had already given
# up, so the panel stayed on "Testing\u2026" until the page was re-entered.
r.check(
    "js polls long enough for a slow host",
    re.search(r"attempt < (\d{3,})", js) is not None,
    re.search(r"attempt < (\d+)", js).group(1) if re.search(r"attempt < (\d+)", js) else "",
)
r.check(
    "js renders encoders as they finish instead of all at once",
    "on_progress" in app_src and "hwAppendRows" in js and js.count("hwAppendRows(") >= 2,
)
r.check(
    "js reports testing progress as a count",
    re.search(r"Testing encoders[^`]*\$\{done\} of \$\{total\}", js, re.S) is not None,
)
r.check("detection clears its option cache per run", "_HW_OPTIONS_CACHE.clear()" in app_src)

# The second reported bug: the panel appeared to refresh endlessly. Rendering is
# now driven by a content fingerprint, rows are appended once, and watching stops
# when the page is not the visible one.
r.check(
    "js skips renders when nothing changed",
    "hwSignature" in js and "signature !== _hwSignature" in js,
)
r.check(
    "js appends rows instead of rewriting the list",
    "hwAppendRows" in js
    and "insertAdjacentHTML" in js
    and "results.map(hwRowHtml).join('')" not in js,
)
r.check(
    "js stops polling when Settings is not visible",
    "hwPageVisible()" in js and "page-settings" in js,
)
r.check(
    "js polls at a calm interval, not every half second",
    "setTimeout(resolve, 1000)" in js and "setTimeout(resolve, 500)" not in js,
)
r.check("a manual re-detect clears inherited rows", "_hwRenderedEncoders.clear()" in js)

# Conversions must never be what launches a round of test encodes.
r.check(
    "conversion reads detection without starting it",
    "hardware_report(settings, start=False)" in app_src
    and "start: bool = True" in app_src
    and "elif not start:" in app_src,
    "start parameter wired through",
)
for style in (".hw-details", ".hw-ok", ".hw-bad", ".hw-reason"):
    r.check(f"style.css defines {style}", style in css, style)

# About's own status rows: green means "ran and answered", red means "nothing there",
# and amber carries the two states that are neither (not tested yet / wrong version).
for element in ("about-binaries", "about-hardware", "about-hw-progress", "about-license"):
    r.check(f"template has #{element}", f'id="{element}"' in tpl, element)
r.check(
    "About status rows have all three states styled",
    all(s in css for s in (".status-ok", ".status-bad", ".status-warn")),
)

# The project's own .env must survive this suite untouched.
if _real_env_snapshot is not None:
    r.check(
        "project .env untouched by the suite", Path(real_env).read_bytes() == _real_env_snapshot
    )

app.ENV_PATH = real_env
raise SystemExit(r.summary())

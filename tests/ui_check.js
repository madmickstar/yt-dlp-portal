#!/usr/bin/env node
/*
 * ui_check.js — drive the real page in a DOM and assert what is actually VISIBLE.
 *
 * Optional extra (needs Node + `npm install jsdom` inside tests/); not part of the
 * Python suites. Two lessons are baked into what it checks:
 *   1. "About page is blank" was first blamed on browser cache and was really an
 *      unclosed </section> nesting About INSIDE Settings. A class-based assertion
 *      passed while the page could never render, so every check below asserts
 *      computed visibility through the ancestor chain, with the real stylesheet
 *      inlined.
 *   2. It reads the template from disk but talks to a live server for /api/*, so it
 *      catches markup/logic drift without needing a build step.
 *
 *   python3 -m yt_dlp_portal.app &            # or any running instance
 *   node tests/ui_check.js http://127.0.0.1:5000
 */
const fs = require("fs");
const path = require("path");
const { JSDOM } = require("jsdom");

const BASE = process.argv[2] || "http://127.0.0.1:5000";
const PKG = path.join(__dirname, "..", "src", "yt_dlp_portal");

let html = fs.readFileSync(path.join(PKG, "templates", "index.html"), "utf8");
html = html.replace(/{{\s*app_version\s*}}/g, "test");
const css = fs.readFileSync(path.join(PKG, "static", "css", "style.css"), "utf8");
const js = fs.readFileSync(path.join(PKG, "static", "js", "app.js"), "utf8");

// Inline the stylesheet so getComputedStyle reflects the real .page / .active rules.
html = html.replace("</head>", `<style>${css}</style></head>`);

const errors = [];
const dom = new JSDOM(html, { runScripts: "outside-only", pretendToBeVisual: true, url: BASE + "/" });
const { window } = dom;
window.addEventListener("error", (e) => errors.push("window error: " + e.message));
window.console.error = (...a) => errors.push("console.error: " + a.join(" "));
window.fetch = (u, o) => fetch(new URL(u, BASE).href, o);

try {
  window.eval(js);
} catch (e) {
  errors.push("TOP-LEVEL THROW in app.js: " + e.message);
}

const results = [];
function check(name, ok, detail) {
  results.push(ok);
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? "  " + detail : ""}`);
}
const el = (id) => window.document.getElementById(id);

/* Visible means the element AND every ancestor render; display:none on any of them
   makes a page blank no matter which one carries .active. */
function visibleChain(node) {
  const hidden = [];
  for (let n = node; n && n.nodeType === 1; n = n.parentElement) {
    const cs = window.getComputedStyle(n);
    if (cs.display === "none" || cs.visibility === "hidden") {
      hidden.push(n.id || n.tagName.toLowerCase());
    }
  }
  return hidden;
}

async function click(page) {
  const item = window.document.querySelector(`.nav-item[data-page="${page}"]`);
  if (!item) return false;
  item.dispatchEvent(new window.MouseEvent("click", { bubbles: true, cancelable: true }));
  await new Promise((r) => setTimeout(r, 1400));
  return true;
}

(async () => {
  window.document.dispatchEvent(new window.Event("DOMContentLoaded", { bubbles: true }));
  await new Promise((r) => setTimeout(r, 900));

  try {
    const probe = await fetch(BASE + "/api/version");
    check("server reachable", probe.ok, String(probe.status));
  } catch (e) {
    console.log(`SKIP  start the app first (python3 -m yt_dlp_portal.app): ${e.message}`);
    process.exit(0);
  }

  // Six menus since 0.7.0 (Logs added); the Binaries menu is gone since 0.6.4 and its verdicts render on About.
  const pages = ["download", "videos", "audio", "settings", "about", "logs"];
  for (const page of pages) {
    check(`nav item "${page}" exists`, await click(page));
    const section = el(`page-${page}`);
    check(`page "${page}" is marked active`, !!section?.classList.contains("active"));
    const hidden = section ? visibleChain(section) : ["(missing section)"];
    // This is the assertion that would have caught the nested-section bug.
    check(`page "${page}" is actually rendered (no hidden ancestor)`,
      hidden.length === 0, hidden.length ? `hidden by: ${hidden.join(" > ")}` : "");
    // Geometry is not available: jsdom performs no layout, so every
    // getBoundingClientRect() reads 0x0 regardless of visibility. Computed style is
    // the reliable signal here, and the ancestor walk above is what catches nesting.
    const disp = section ? window.getComputedStyle(section).display : "none";
    check(`page "${page}" computes as visible`, disp !== "none", disp);
    check(`page "${page}" has rendered text`, (section?.textContent || "").trim().length > 20,
          `${(section?.textContent || "").trim().length} chars`);
  }

  // Only one page may be visible at a time.
  const visiblePages = pages.filter((p) => visibleChain(el(`page-${p}`)).length === 0);
  check("exactly one page visible after navigation", visiblePages.length === 1, visiblePages.join(","));

  // The tab icon: declared in the head AND fetchable from the server, because a
  // <link> at a path the app does not serve is a 404 the browser hides.
  const iconLinks = [...window.document.querySelectorAll("link[rel~='icon']")];
  check("page declares an SVG tab icon with an ICO fallback",
    iconLinks.some((l) => l.type === "image/svg+xml") && iconLinks.some((l) => /favicon\.ico/.test(l.getAttribute("href") || "")),
    iconLinks.map((l) => l.getAttribute("href")).join(", "));
  const svgHref = (iconLinks.find((l) => l.type === "image/svg+xml") || {}).getAttribute?.("href");
  let iconStatus = "(no svg link)";
  if (svgHref) {
    try {
      const iconResp = await fetch(new URL(svgHref, BASE).href);
      iconStatus = `${iconResp.status} ${(iconResp.headers.get("content-type") || "").split(";")[0]}`;
      check("the tab icon downloads as an image",
        iconResp.ok && /image/.test(iconResp.headers.get("content-type") || ""), iconStatus);
    } catch (e) {
      iconStatus = e.message;
    }
  }
  check("the tab icon is served by the app", /^200/.test(iconStatus), iconStatus);

  // Download page order is a layout decision, so assert it in document order:
  // URL, then the options, then the button that acts on them.
  await click("download");
  const dlCard = el("page-download")?.querySelector(".card");
  const order = [...(dlCard?.querySelectorAll("#url-input, #quality-select, #postprocessor-select, #start-btn") || [])].map((n) => n.id);
  check("Download page renders URL -> options -> Start Download",
    order.join(",") === "url-input,quality-select,postprocessor-select,start-btn", order.join(","));
  check("Start Download is visible (no hidden ancestor)",
    el("start-btn") ? visibleChain(el("start-btn")).length === 0 : false,
    el("start-btn") ? visibleChain(el("start-btn")).join(" > ") : "(missing button)");
  check("Start Download sits in the same card as the URL",
    !!dlCard && dlCard.contains(el("start-btn")) && dlCard.contains(el("url-input")),
    dlCard ? "one card holds both" : "no download card found");

  // Content assertions on the two pages that matter here.
  await click("settings");
  check("Settings HOST field populated", /^[\w.:-]+$/.test(el("setting-host")?.value || ""), el("setting-host")?.value);
  check("Settings PORT is numeric", /^\d+$/.test(el("setting-port")?.value || ""), el("setting-port")?.value);
  check("Settings download location shown", (el("setting-download-location")?.value || "").length > 0, el("setting-download-location")?.value);
  check("Network panel reports live origin", (el("network-current")?.textContent || "").startsWith("http"), el("network-current")?.textContent);
  check("Storage panel shows free space", /GB/.test(el("storage-free")?.textContent || ""), el("storage-free")?.textContent);

  /* Hardware acceleration. Detection runs real test encodes, so wait for the
     panel to settle rather than asserting on whatever it says half a second in. */
  const hwHidden = visibleChain(el("hw-panel"));
  check("Hardware panel renders on the Settings page", hwHidden.length === 0,
        hwHidden.join(" > "));
  check("GPU switch is a checkbox", el("setting-hw-accel")?.type === "checkbox",
        el("setting-hw-accel")?.type);
  for (let tries = 0; tries < 60; tries++) {
    const text = el("hw-status")?.textContent || "";
    if (!/Testing|\u2026|^$/.test(text.trim())) break;
    await new Promise((r) => setTimeout(r, 500));
  }
  const hwStatus = (el("hw-status")?.textContent || "").trim();
  check("Hardware status settles to an answer",
        hwStatus.length > 0 && !/Testing|\u2026/.test(hwStatus), hwStatus);
  // Either one honest "not detected" line or a named encoder - never a list of
  // every candidate that failed.
  check("Hardware status answers in one of the two directions",
        /GPU acceleration . not detected|^Available/i.test(hwStatus), hwStatus);
  check("Encoder select leads with Auto",
        el("setting-hw-encoder")?.querySelector("option")?.value === "",
        el("setting-hw-encoder")?.querySelector("option")?.textContent);
  // Version, not path: nobody acts on an absolute path, and a path assertion would
  // break on any renamed binary.
  const hwFfmpeg = (el("hw-ffmpeg")?.textContent || "").trim();
  check("FFmpeg is reported as detected or not detected",
        /^FFmpeg /.test(hwFfmpeg) && /detected$/.test(hwFfmpeg), hwFfmpeg);
  const hwItems = [...window.document.querySelectorAll("#hw-details .hw-item")];
  const box = el("setting-hw-accel");
  const select = el("setting-hw-encoder");
  const detected = /^Available/.test(hwStatus);

  if (detected) {
    // Something answered: list it, keep the switch usable, offer every format.
    check("every listed row is a detection, never a failure",
          hwItems.length > 0 && hwItems.every((li) => li.classList.contains("hw-ok")),
          `${hwItems.length} row(s)`);
    check("a detected row names the arguments that worked",
          hwItems.every((li) => !li.querySelector(".hw-reason")
            || /succeeded/.test(li.querySelector(".hw-reason").textContent)),
          (hwItems[0]?.querySelector(".hw-reason")?.textContent || "").slice(0, 70));
    check("and the GPU switch stays usable", box?.disabled === false, `disabled=${box?.disabled}`);
    check("the encoder select stays usable", select?.disabled === false);
  } else {
    // Nothing answered: one honest line, an inert switch, no doomed conversions.
    check("with nothing detected there is exactly one honest row",
          hwItems.length === 1 && /not detected/i.test(hwItems[0].textContent)
          && hwItems[0].classList.contains("hw-bad"),
          hwItems.map((li) => li.textContent.trim().slice(0, 46)).join(" | "));
    check("and the GPU switch is faded out and unclickable",
          box?.disabled === true && box?.checked === false
          && !!box?.closest(".checkbox-group")?.classList.contains("hw-disabled"),
          `disabled=${box?.disabled} checked=${box?.checked}`);
    check("the encoder select is disabled alongside it", select?.disabled === true);
  }

  check("the panel keeps saying GPU encoding is video-only",
        /video/i.test(el("hw-hint")?.textContent || ""),
        (el("hw-hint")?.textContent || "").slice(0, 70));
  check("Re-detect button present", !!el("hw-redetect"));

  /* The reported bug: results landed after the polling loop had stopped looking,
     so the panel stayed on "Testing…" until the page was re-entered. Drive the
     render functions directly - timing a real probe run would be flaky here. */
  // hwClearRows() rather than the Set itself: a top-level `const` in an eval'd
  // script is not reachable from a later eval, while function declarations are.
  const probeSnapshot = window.eval(`(function(){
    hwClearRows();
    renderHardwarePanel({status:'probing', candidates:['h264_nvenc','hevc_nvenc','av1_nvenc'],
      tested:1, pending:2,
      results:[{encoder:'h264_nvenc',label:'NVIDIA NVENC',codec:'h264',usable:true,
                reason:'',args:['-preset','hq','-rc','vbr','-cq','23','-b:v','0']}],
      available:['h264_nvenc'], audio_note:'video only'});
    return document.getElementById('hw-status').textContent + '|' +
           document.querySelectorAll('#hw-details .hw-item').length + '|' +
           document.querySelector('#hw-details .hw-reason').textContent;
  })()`);
  const [probeStatus, probeRows, probeReason] = probeSnapshot.split("|");
  check("probing reports how far detection has got",
        /Testing/.test(probeStatus) && /1 of 3/.test(probeStatus), probeStatus);
  check("partial results render while detection is still running",
        probeRows === "1", `${probeRows} row(s)`);
  check("a working encoder shows the arguments that were proven",
        probeReason.includes("-preset hq") && !probeReason.includes("p5"), probeReason);
  /* The other half of the reported bug: identical content must not touch the DOM.
     If the same snapshot re-renders, the existing row element is reused, not
     replaced - which is what stops the page appearing to refresh every tick. */
  const stable = window.eval(`(function(){
    const snapshot = {status:'ready', tested:2, pending:0,
      candidates:['h264_nvenc','hevc_nvenc'], available:['h264_nvenc'],
      selected:'h264_nvenc', enabled:true, audio_note:'video only',
      ffmpeg_resolved:'/x/ffmpeg',
      results:[{encoder:'h264_nvenc',label:'NVIDIA NVENC',codec:'h264',usable:true,
                reason:'',args:['-rc','vbr','-cq','23']}]};
    hwClearRows();
    renderHardwarePanel(snapshot);
    const first = document.querySelector('#hw-details .hw-item');
    renderHardwarePanel(snapshot);
    return (first === document.querySelector('#hw-details .hw-item')) ? 'reused' : 'replaced';
  })()`);
  check("an unchanged snapshot leaves the rendered rows alone",
        stable === "reused", stable);

  /* A refusal needs to say which kind, or the user cannot tell "no GPU" from
     "GPU present, driver rejected the session" - opposite fixes. */
  const advised = window.eval(`(function(){
    const label = hwRowHtml({encoder:'h264_nvenc',label:'NVIDIA NVENC',codec:'h264',usable:false,
                             reason:'Cannot get the preset configuration: unsupported param (12)',
                             args:[],kind:'driver_refused'});
    hwClearRows();
    renderHardwarePanel({status:'ready', tested:1, pending:0, candidates:['h264_nvenc'],
      available:[], selected:null, enabled:true, audio_note:'video only',
      ffmpeg_resolved:'/x/ffmpeg', ffmpeg_version:'ffmpeg version 6.1.1-essentials_build',
      advice:['The driver refused the encode setup. Update the graphics driver or use a matching FFmpeg build.'],
      results:[{encoder:'h264_nvenc',label:'NVIDIA NVENC',codec:'h264',usable:false,
                reason:'Cannot get the preset configuration: unsupported param (12)',
                args:[],kind:'driver_refused'}]});
    return label + '@@' + document.getElementById('hw-hint').textContent + '@@' +
           document.getElementById('hw-ffmpeg').textContent;
  })()`);
  const [kindLabel, hintText, ffmpegText] = advised.split("@@");
  // "driver refused" and "no device" need opposite fixes; one generic word hides that.
  check("a refused session is labelled as such, not just 'unusable'",
        /driver refused/.test(kindLabel),
        (kindLabel.match(/hw-state">([^<]*)/) || ["", "?"])[1]);
  check("the panel carries the server's advice about what to do",
        /update the graphics driver/i.test(hintText), hintText.slice(0, 70));
  check("the FFmpeg build under test is quoted by version",
        /^FFmpeg 6\.1\.1/.test(ffmpegText.trim()) && /detected$/.test(ffmpegText.trim()),
        ffmpegText.trim());

  /* Two more outcomes that used to be indistinguishable: frames could not be held
     on a GPU that IS present, and backends that cannot exist on this OS at all. */
  const extra = window.eval(`(function(){
    // Row labels are checked straight off the renderer: the panel itself only shows
    // successes now, so a failing kind never reaches the DOM by accident.
    const labels = [hwRowHtml({encoder:'h264_qsv',label:'Intel Quick Sync',usable:false,
                               reason:'x',kind:'session_failed'}),
                    hwRowHtml({encoder:'h264_nvenc',label:'NVIDIA NVENC',usable:false,
                               reason:'y',kind:'device_missing'})].join('');
    hwClearRows();
    renderHardwarePanel({status:'ready', tested:2, pending:0, candidates:['h264_qsv'],
      available:[], selected:null, enabled:true, audio_note:'video only',
      ffmpeg_resolved:'/x/ffmpeg', ffmpeg_version:'ffmpeg version 8.1.1-essentials_build',
      advice:['A GPU was found but FFmpeg could not hold frames on it. Update the driver.'],
      skipped_families:[{family:'vaapi', label:'VAAPI (Intel/AMD on Linux)', reason:'not available on Windows'}],
      results:[]});
    return labels + '@@' + document.getElementById('hw-hint').textContent;
  })()`);
  const [hwKindLabels, extraHint] = extra.split("@@");
  check("frame-session failure is labelled apart from absent hardware",
        hwKindLabels.includes("no frames") && hwKindLabels.includes("no device"),
        hwKindLabels.slice(0, 80));
  check("backends impossible on this OS are explained, not just absent",
        /Not offered on this system/.test(extraHint) && /VAAPI/.test(extraHint),
        extraHint.slice(0, 90));

  // Restore the live view so later checks see the real state again.
  window.eval("hwClearRows(); loadHardware()");

  await click("about");
  const rows = window.document.querySelectorAll("#about-details .about-row");
  check("About renders detail rows", rows.length >= 12, `${rows.length} rows`);
  // Identity, binaries and hardware are the three blocks the page is built around.
  const aboutText = el("page-about")?.textContent || "";
  for (const label of ["Version", "Repository", "Licence", "Python", "Flask", "Downloads", "Configured bind"]) {
    check(`About shows "${label}"`, aboutText.includes(label));
  }
  check("About version badge filled", /^v\d+\.\d+\.\d+$/.test(el("about-version")?.textContent || ""), el("about-version")?.textContent);
  check("About licence is on screen", /MIT/.test(el("about-license")?.textContent || ""), el("about-license")?.textContent);
  check("About heading text is on screen", (el("page-about")?.textContent || "").includes("About"));

  /* Binaries: every row carries a verdict pill, and the colour class must match the
     verdict - a green pill beside "not detected" is worse than no pill at all. */
  const binRows = [...window.document.querySelectorAll("#about-binaries .status-row")];
  check("About lists yt-dlp, FFmpeg and Node.js as status rows", binRows.length === 3,
        `${binRows.length} row(s)`);
  const binNames = binRows.map((row) => row.querySelector(".status-name")?.textContent || "");
  check("the binary rows name the tools",
        /yt-dlp/.test(binNames.join(" ")) && /FFmpeg/.test(binNames.join(" ")) && /Node/.test(binNames.join(" ")),
        binNames.join(", "));
  const pills = binRows.map((row) => {
    const pill = row.querySelector(".status-pill");
    return `${(pill?.textContent || "").trim()}=${(pill?.className || "").replace("status-pill ", "")}`;
  });
  check("every binary row shows detected / not detected in the matching colour",
        binRows.length === 3 && pills.every((p) => /^(detected=status-ok|not detected=status-bad|not usable=status-warn)$/.test(p)),
        pills.join(", "));
  const redRows = binRows.filter((row) => row.querySelector(".status-bad"));
  check("a binary that was not found names the path it tried",
        redRows.every((row) => (row.querySelector(".status-note")?.textContent || "").trim().length > 0),
        `${redRows.length} red row(s)`);

  /* Hardware on About must be a verdict or an honest 'not tested yet' - never a guess -
     and the button that is allowed to start detection has to be present. */
  const hwRows = [...window.document.querySelectorAll("#about-hardware .status-row")];
  check("About reports hardware encoding as a status row", hwRows.length >= 1, `${hwRows.length} row(s)`);
  const hwPill = hwRows[0]?.querySelector(".status-pill");
  check("hardware verdict is green, red, or an honest amber",
        ["status-ok", "status-bad", "status-warn"].includes((hwPill?.className || "").replace("status-pill ", "")),
        `${hwPill?.textContent} / ${hwPill?.className}`);
  // About reports hardware status; it is not allowed to start one. The button that used
  // to sit here (and stayed disabled after its own run answered) is gone by design.
  check("About carries no Test encoders button", !el("about-hw-test"));
  const aboutButtons = [...window.document.querySelectorAll("#page-about button")];
  check("About's only control is its Refresh",
        aboutButtons.length === 1 && aboutButtons[0].id === "about-refresh",
        aboutButtons.map((b) => `${b.id || "(unnamed)"}=${b.textContent.trim()}`).join(", "));
  check("the hardware card still reports the FFmpeg it was measured against, or where to test",
        /FFmpeg under test|Re-detect/.test(el("about-hardware")?.parentElement?.textContent || ""),
        (el("about-hardware")?.parentElement?.textContent || "").replace(/\s+/g, " ").slice(0, 120));
  const hiddenAncestors = visibleChain(el("about-binaries")).concat(visibleChain(el("about-hardware")));
  check("both status blocks actually render (no hidden ancestor)", hiddenAncestors.length === 0,
        hiddenAncestors.join(", "));

  /* This host has no GPU, so the green path can only be proven by feeding the renderer
     the report a Windows box with a working card produces - same technique as the
     Settings checks above. A user must see encoders go green here, not just red. */
  const gpuShaped = window.eval(`(function(){
    renderAboutHardware({status:'ready', tested:3, pending:0, candidates:['h264_nvenc','hevc_nvenc','h264_qsv'],
      available:['h264_nvenc','hevc_nvenc'], selected:'h264_nvenc', selected_label:'NVIDIA NVENC',
      enabled:true, ffmpeg_found:true, ffmpeg_version:'ffmpeg version 9.0.2-full_build Copyright (c)',
      checked_at:'2026-10-12T10:00:00', audio_note:'video only', advice:[],
      results:[{encoder:'h264_nvenc',label:'NVIDIA NVENC',codec:'h264',usable:true,reason:'',
                device:'d3d11va',args:['-preset','p5','-rc','vbr','-cq','23','-b:v','0']},
               {encoder:'hevc_nvenc',label:'NVIDIA NVENC',codec:'hevc',usable:true,reason:'',
                device:'d3d11va',args:['-preset','p5']}]});
    const rows = [...document.querySelectorAll('#about-hardware .status-row')];
    return JSON.stringify({
      count: rows.length,
      pills: rows.map(r => (r.querySelector('.status-pill')||{}).textContent.trim()
                 + '=' + (r.querySelector('.status-pill')||{}).className.replace('status-pill ','')),
      inUse: rows.map(r => (r.querySelector('.status-version')||{}).textContent.trim()),
      detail: (rows[0].querySelector('.status-note')||{}).textContent.trim(),
      progress: document.getElementById('about-hw-progress').textContent,
      ffmpegNote: document.getElementById('about-hw-note').textContent
    });
  })()`);
  const gpu = JSON.parse(gpuShaped);
  check("a machine with working encoders shows one green row each", gpu.count === 2 &&
        gpu.pills.every((p) => p === "detected=status-ok"), gpu.pills.join(", "));
  check("the encoder in use is named, and the proven flags are shown",
        gpu.inUse[0].startsWith("in use (NVIDIA NVENC)") && gpu.detail.includes("-preset p5")
        && gpu.detail.includes("d3d11va"), `${gpu.inUse[0]} | ${gpu.detail}`);
  check("About quotes the FFmpeg build under test",
        /FFmpeg under test: 9\.0\.2-full_build/.test(gpu.ffmpegNote), gpu.ffmpegNote);
  check("a finished probe is dated rather than left blank", /Last tested/.test(gpu.progress), gpu.progress);

  // Put the real state back before the Videos page reads it.
  window.eval("loadAbout()");
  await new Promise((r) => setTimeout(r, 1200));

  /* The Videos menu must stop offering conversions that can only mean a long CPU
     encode once detection has answered "nothing here". MKV is a stream copy and
     audio extraction never needed a GPU. */
  await click("videos");
  const menuOptions = [...window.document.querySelectorAll("#page-videos .convert-option")];
  const disabledFormats = new Set(
    menuOptions.filter((o) => o.classList.contains("convert-option-disabled"))
               .map((o) => o.dataset.format));
  const offeredFormats = new Set(
    menuOptions.filter((o) => !o.classList.contains("convert-option-disabled"))
               .map((o) => o.dataset.format));
  check("videos menu renders conversion options", menuOptions.length > 0,
        `${menuOptions.length} option(s)`);
  // `detected` came from the status line above. On a machine with an encoder the
  // correct behaviour is the opposite, so each branch asserts its own rule rather
  // than one being a lie half the time.
  if (!detected) {
    check("MP4 and WebM are greyed out without a hardware encoder",
          disabledFormats.has("mp4") && disabledFormats.has("webm"),
          `disabled: ${[...disabledFormats].join(",") || "none"}`);
    check("MKV stays offered because it is a remux", offeredFormats.has("mkv"),
          `offered: ${[...offeredFormats].join(",")}`);
    check("audio conversions stay offered",
          ["mp3", "wav", "flac", "aac"].every((f) => offeredFormats.has(f)),
          `offered: ${[...offeredFormats].join(",")}`);
  } else {
    check("with an encoder detected nothing is greyed out", disabledFormats.size === 0,
          `disabled: ${[...disabledFormats].join(",") || "none"}`);
  }

  // The Binaries page is gone; the updating guidance moved into About's Binaries card so
  // a user who only reads About still learns how to replace a stale binary.
  const binCard = el("about-binaries")?.closest(".card")?.textContent || "";
  check("About's Binaries card says how to update a tool",
        /package manager|winget/i.test(binCard),
        binCard.replace(/\s+/g, " ").slice(0, 120));

  /* ── Conversion control: the bar is the only conversion window ─────────
     The bug this exists for: a popup's × detached the UI while ffmpeg kept
     encoding, so the job could neither be seen nor stopped. There is now one window -
     the bar on the Videos page - and its row appears when the job starts.
     Asserted here on structure and rendering; the live end-to-end stop/delete path
     lives in test_features.py. */
  await click("videos");
  const tray = el("conversion-tray");
  check("Videos page carries a conversion tray", !!tray);
  check("the tray starts hidden", tray?.classList.contains("hidden"));
  check("the tray is on the Videos page only",
    !!tray?.closest("#page-videos")
    && !el("page-download")?.querySelector(".conversion-tray")
    && !el("page-audio")?.querySelector(".conversion-tray"));

  // Drive the real function the Convert menu calls, with a job id that does not exist:
  // this asserts both the row and how a job the server cannot answer is presented.
  window.eval(`showConversionProgress("deadbee1", "TrayCheck.mp4", "mp4", {encoder: "libx264 (CPU)", mode: "re-encode"})`);
  await new Promise((r) => setTimeout(r, 600));
  const row = tray?.querySelector(".conversion-row");
  check("starting a conversion renders its row in the bar at once", !!row);
  check("no floating conversion popup is rendered any more",
    window.document.querySelectorAll(".conversion-card").length === 0,
    String(window.document.querySelectorAll(".conversion-card").length));
  check("the tray becomes visible", !tray?.classList.contains("hidden"));
  check("the row actually renders (no hidden ancestor)",
    row ? visibleChain(row).length === 0 : false, row ? visibleChain(row).join(" > ") : "(no row)");
  check("the row carries a progress bar and exactly one control",
    !!row?.querySelector(".progress-bar")
    && row.querySelectorAll("button").length === 1
    && !!row?.querySelector(".conversion-action"),
    `${row?.querySelectorAll("button").length} button(s)`);
  check("that control is Stop while the job runs",
    row?.querySelector(".conversion-action")?.textContent === "Stop"
    && row?.querySelector(".conversion-action")?.classList.contains("conversion-stop"),
    row?.querySelector(".conversion-action")?.textContent);
  check("the bar names the job and counts it",
    /TrayCheck\.mp4/.test(row?.querySelector(".conversion-row-name")?.textContent || "")
    && /conversion/.test(tray?.querySelector("#conversion-tray-title")?.textContent || ""),
    `${row?.querySelector(".conversion-row-name")?.textContent} | ${tray?.querySelector("#conversion-tray-title")?.textContent}`);

  const logBox = row?.querySelector(".conversion-log");
  const logCss = logBox ? window.getComputedStyle(logBox) : null;
  check("the row's log box scrolls",
    logCss?.overflowY === "auto", logCss?.overflowY);
  check("the log box is about four lines tall, not unlimited",
    parseFloat(logCss?.maxHeight || "0") > 0 && parseFloat(logCss?.maxHeight || "0") < 120,
    logCss?.maxHeight);

  // A job the server cannot answer must stay on screen and say so - never vanish silently.
  await new Promise((r) => setTimeout(r, 2600));
  check("an unreachable job is reported, not dropped",
    !!tray.querySelector(".conversion-row")
    && /failed/.test(row.querySelector(".conversion-row-status")?.textContent || ""),
    row.querySelector(".conversion-row-status")?.textContent);
  // The same button changes meaning once the job is finished: Stop while it runs, Close after.
  const doneAction = row.querySelector(".conversion-action");
  check("the control becomes Close when the encoding finishes",
    doneAction?.textContent === "Close"
    && doneAction?.classList.contains("conversion-close")
    && !doneAction?.classList.contains("conversion-stop"),
    `${doneAction?.textContent} / ${doneAction?.className}`);
  check("Close is styled as a neutral control, not a red Stop",
    window.getComputedStyle(doneAction).backgroundColor !== "rgb(248, 81, 73)",
    window.getComputedStyle(doneAction).backgroundColor);
  check("a finished row does not retire itself", !!tray.querySelector(".conversion-row"));

  doneAction?.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
  await new Promise((r) => setTimeout(r, 300));
  check("Close retires the row and hides the bar again",
    tray.querySelectorAll(".conversion-row").length === 0 && tray.classList.contains("hidden"));

  // The bar belongs to the Videos page: it renders there and is hidden with every other page.
  window.eval(`showConversionProgress("deadbee2", "KeepCheck.mp4", "mkv", {mode: "remux"})`);
  await new Promise((r) => setTimeout(r, 300));
  const keptRow = tray?.querySelector(".conversion-row");
  await click("audio");
  check("a running job's row is hidden while another page is shown",
    !!keptRow && visibleChain(keptRow).length > 0,
    keptRow ? (visibleChain(keptRow).join(" > ") || "visible") : "(no row)");
  await click("videos");
  check("and renders again on returning to Videos",
    !!tray.querySelector(".conversion-row") && visibleChain(tray).length === 0,
    visibleChain(tray).join(" > "));
  // Leave the bar empty again: let that job reach a terminal state (the server has no such
  // id, so it is `failed` after 3 polls) and retire it through its own Close rather than by
  // reaching into the JS from here.
  await new Promise((r) => setTimeout(r, 2600));
  check("and that row's control turned into Close too",
    keptRow.querySelector(".conversion-action")?.textContent === "Close",
    keptRow.querySelector(".conversion-action")?.textContent);
  keptRow.querySelector(".conversion-action")?.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
  await new Promise((r) => setTimeout(r, 300));
  check("the bar empties again once every row is dismissed",
    tray.querySelectorAll(".conversion-row").length === 0 && tray.classList.contains("hidden"),
    `${tray.querySelectorAll(".conversion-row").length} row(s)`);

  /* ── Hardware detection: one run per action, never one run per poll ─────
     The bug this exists for: loadHardware(true) re-sent ?refresh=1 on every tick of its own
     wait loop, so a single Re-detect press kept restarting test encodes until the Settings
     page was left. A refresh may be asked for once; everything after it must read with
     probe=0, which the server refuses to probe with. */
  /* Emulate a slow host (Windows with drivers still loading): the next N read-only polls are
     reported as still "probing". Without this, detection on a fast box finishes between two
     clicks and a fresh run really is what each press should ask for - the loop bug would be
     invisible here even if it were back. */
  const hwRequests = [];
  let slowReadsLeft = 0;
  const realFetch = window.fetch;
  window.fetch = async (u, o) => {
    const url = String(u);
    const res = await realFetch(u, o);
    if (!url.includes("/api/hardware")) return res;
    hwRequests.push(url);
    if (slowReadsLeft > 0 && /probe=0/.test(url)) {
      slowReadsLeft -= 1;
      const body = await res.json();
      body.status = "probing";
      body.tested = (body.tested || 0) + 1;
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    }
    return res;
  };
  const refreshCount = () => hwRequests.filter((u) => /refresh=1/.test(u)).length;
  const waitForIdleDetect = async (limit = 40) => {
    for (let i = 0; i < limit; i++) {
      if (el("hw-redetect") && !el("hw-redetect").disabled) return true;
      await new Promise((r) => setTimeout(r, 400));
    }
    return false;
  };

  await click("settings");
  await new Promise((r) => setTimeout(r, 1500));
  check("opening Settings asks for no fresh detection run",
    refreshCount() === 0, hwRequests.join(", ") || "(none)");
  const idle = await waitForIdleDetect();
  check("the panel settles by itself after a run",
    idle && el("hw-redetect")?.textContent === "Re-detect",
    `${el("hw-redetect")?.textContent} disabled=${el("hw-redetect")?.disabled}`);

  const before = refreshCount();
  const beforeIdx = hwRequests.length;      // index the new run's requests start at
  slowReadsLeft = 6;                        // this run now looks like it takes ~6 seconds
  el("hw-redetect")?.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
  await new Promise((r) => setTimeout(r, 500));
  check("Re-detect is disabled while its run is being watched",
    el("hw-redetect")?.disabled === true && el("hw-redetect")?.textContent === "Testing…",
    `${el("hw-redetect")?.textContent} disabled=${el("hw-redetect")?.disabled}`);
  // The old bug lived here: every poll of a run in flight re-sent ?refresh=1 and restarted
  // the test encodes, so detection looped until the page was left.
  for (let i = 0; i < 8; i++) {
    el("hw-redetect")?.dispatchEvent(new window.MouseEvent("click", { bubbles: true }));
    await new Promise((r) => setTimeout(r, 300));
  }
  check("while a run is in flight every poll after the refresh reads only (?probe=0)",
    hwRequests.slice(beforeIdx + 1).length >= 2
    && hwRequests.slice(beforeIdx + 1).every((u) => /probe=0/.test(u)),
    hwRequests.slice(beforeIdx).join(", "));
  const settled = await waitForIdleDetect();
  check("one action starts exactly one detection run, however often it is clicked",
    refreshCount() - before === 1,
    `${refreshCount() - before} refresh request(s) across ${hwRequests.length - before} hardware calls`);
  check("the panel finishes by itself instead of detecting forever",
    settled && el("hw-redetect")?.textContent === "Re-detect",
    `${el("hw-redetect")?.textContent} disabled=${el("hw-redetect")?.disabled}`);
  slowReadsLeft = 0;
  check("the finished run is reported rather than left on 'Testing…'",
    /not detected|Available/i.test(el("hw-status")?.textContent || ""),
    el("hw-status")?.textContent);

  check("no uncaught window errors", errors.length === 0, errors.slice(0, 3).join(" | "));

  const failed = results.filter((ok) => !ok).length;
  console.log(`\n${results.length - failed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
})();

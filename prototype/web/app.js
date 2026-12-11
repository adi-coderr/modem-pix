"use strict";
// SonicShare browser UI. All audio work happens in the local Python server
// (app.py); this page picks the image, shows progress and displays the result.

const $ = (id) => document.getElementById(id);
const MAX_SEND_BYTES = 64 * 1024;
const COPY_SIZES = [
  { key: "tiny", label: "Tiny copy", px: 64 },
  { key: "small", label: "Small copy", px: 128 },
  { key: "medium", label: "Medium copy", px: 256 },
];
const TONE_LABELS = { "1000,2000": "1/2 kHz", "1500,2500": "1.5/2.5 kHz", "2000,3000": "2/3 kHz" };

const ui = {
  settings: { baud: "50", tones: "1000,2000" },
  variants: [],         // [{key, title, sub, bytes: Uint8Array, seconds}]
  selected: null,
  fileName: "",
  senderState: "idle",
  receiverState: "idle",
  resultSha: null,      // which received result is currently displayed
  resultUrl: null,
  transient: null,      // {message, until} for errors caused by a click
  micError: null,       // why the microphone could not be opened (stays until fixed)
  connectionLost: false,
};

// ------------------------------------------------------------------ helpers

async function api(path, { method = "GET", body, json } = {}) {
  const opts = { method, headers: {} };
  if (method === "POST") opts.headers["X-SonicShare"] = "1";
  if (json !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(json);
  } else if (body !== undefined) {
    opts.headers["Content-Type"] = "application/octet-stream";
    opts.body = body;
  }
  const res = await fetch(path, opts);
  const isJson = (res.headers.get("Content-Type") || "").startsWith("application/json");
  const data = isJson ? await res.json() : await res.blob();
  if (!res.ok) throw new Error((isJson && data.error) || res.statusText);
  return data;
}

function fmtBytes(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function fmtDuration(s) {
  if (s < 60) return `${Math.max(1, Math.round(s))} s`;
  if (s < 3600) return `${Math.round(s / 60)} min`;
  const h = Math.floor(s / 3600);
  return `${h} h ${String(Math.round((s % 3600) / 60)).padStart(2, "0")} min`;
}

function fmtClock(s) {
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  const mm = String(m).padStart(h ? 2 : 1, "0"), ss = String(sec).padStart(2, "0");
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

function setProgress(fillId, wrapId, fraction, good = false) {
  const pct = Math.max(0, Math.min(100, fraction * 100));
  $(fillId).style.width = `${pct}%`;
  $(fillId).classList.toggle("good", good);
  $(wrapId).setAttribute("aria-valuenow", String(Math.round(pct)));
  return Math.round(pct);
}

function flashError(message) {
  ui.transient = { message, until: Date.now() + 7000 };
  renderBanner();
}

function renderBanner(receiver, sender) {
  let message = null, kind = "bad";
  if (ui.connectionLost) message = "Lost connection to the SonicShare app. Is app.py still running?";
  else if (ui.micError) message = ui.micError;
  else if (ui.transient && ui.transient.until > Date.now()) message = ui.transient.message;
  else if (receiver && receiver.state === "error") message = `Microphone: ${receiver.error}`;
  else if (sender && sender.state === "error") message = `Speaker: ${sender.error}`;
  else if (receiver && receiver.warning && ["listening", "receiving"].includes(receiver.state)) {
    message = receiver.warning; kind = "warn";
  }
  const b = $("banner");
  b.hidden = !message;
  if (message) { b.textContent = message; b.className = `banner ${kind === "warn" ? "warn" : ""}`; }
}

// ------------------------------------------------------------------ modes

function setMode(mode) {
  for (const tab of document.querySelectorAll(".modes button")) {
    tab.setAttribute("aria-selected", String(tab.dataset.mode === mode));
  }
  $("view-send").hidden = mode !== "send";
  $("view-receive").hidden = mode !== "receive";
  history.replaceState(null, "", `#${mode}`);
}

for (const tab of document.querySelectorAll(".modes button")) {
  tab.addEventListener("click", () => setMode(tab.dataset.mode));
}

// ------------------------------------------------------------------ send: image

const fileInput = $("file-input");
const dropzone = $("dropzone");

fileInput.addEventListener("change", () => fileInput.files[0] && loadImage(fileInput.files[0]));
dropzone.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileInput.click(); }
});
dropzone.addEventListener("dragover", (e) => { e.preventDefault(); dropzone.classList.add("drag"); });
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("drag"));
dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  dropzone.classList.remove("drag");
  if (ui.senderState === "transmitting") return;
  const file = e.dataTransfer.files[0];
  if (file) loadImage(file);
});

async function makeCopy(bitmap, maxPx) {
  const scale = maxPx / Math.max(bitmap.width, bitmap.height);
  const w = Math.max(1, Math.round(bitmap.width * scale));
  const h = Math.max(1, Math.round(bitmap.height * scale));
  const canvas = document.createElement("canvas");
  canvas.width = w; canvas.height = h;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#fff"; // JPEG has no transparency: flatten onto white
  ctx.fillRect(0, 0, w, h);
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(bitmap, 0, 0, w, h);
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.7));
  return { bytes: new Uint8Array(await blob.arrayBuffer()), w, h };
}

async function loadImage(file) {
  if (!file.type.startsWith("image/")) {
    flashError("Please choose an image file.");
    return;
  }
  ui.fileName = file.name;
  const original = new Uint8Array(await file.arrayBuffer());
  const preview = $("preview");
  if (preview.src) URL.revokeObjectURL(preview.src);
  preview.src = URL.createObjectURL(file);
  preview.hidden = false;
  dropzone.querySelector(".dz-empty").hidden = true;

  $("file-meta").hidden = false;
  $("meta-name").textContent = file.name;
  $("meta-size").textContent = fmtBytes(file.size);
  $("meta-dims").textContent = "…";

  const variants = [];
  try {
    const bitmap = await createImageBitmap(file);
    $("meta-dims").textContent = `${bitmap.width} × ${bitmap.height} px`;
    for (const size of COPY_SIZES) {
      if (Math.max(bitmap.width, bitmap.height) <= size.px) continue; // no point upscaling
      const copy = await makeCopy(bitmap, size.px);
      if (copy.bytes.length >= original.length) continue; // not actually smaller
      variants.push({ key: size.key, title: size.label, sub: `${copy.w} × ${copy.h} px JPEG`, bytes: copy.bytes });
    }
    bitmap.close();
  } catch {
    $("meta-dims").textContent = "browser cannot decode this format";
  }
  variants.push({ key: "original", title: "Original file", sub: "exact bytes, unchanged", bytes: original });
  ui.variants = variants;
  ui.selected = null;
  await refreshEstimates();
}

async function refreshEstimates() {
  if (!ui.variants.length) return;
  try {
    const est = await api(`/api/estimate?bytes=${ui.variants.map((v) => v.bytes.length).join(",")}`);
    ui.variants.forEach((v, i) => { v.seconds = est.seconds[i]; });
    $("rate-hint").textContent = String(Math.round(est.bit_rate));
  } catch (e) {
    flashError(`Could not estimate transfer time: ${e.message}`);
  }
  if (!ui.selected || !ui.variants.some((v) => v.key === ui.selected)) {
    // Default: the biggest version that still arrives within ~10 minutes.
    const ok = ui.variants.filter((v) => v.bytes.length <= MAX_SEND_BYTES && v.seconds <= 600);
    ui.selected = (ok.length ? ok[ok.length - 1] : ui.variants[0]).key;
  }
  renderOptions();
}

function renderOptions() {
  const box = $("options");
  box.replaceChildren();
  for (const v of ui.variants) {
    const tooBig = v.bytes.length > MAX_SEND_BYTES;
    const label = document.createElement("label");
    label.className = "option";
    const input = Object.assign(document.createElement("input"), {
      type: "radio", name: "size", value: v.key, checked: v.key === ui.selected,
      disabled: tooBig || ui.senderState === "transmitting",
    });
    input.addEventListener("change", () => { ui.selected = v.key; updateStartButton(); });
    const text = document.createElement("div");
    const title = Object.assign(document.createElement("div"), { className: "o-title", textContent: v.title });
    if (!tooBig && v.seconds <= 300) title.append(Object.assign(document.createElement("span"), { className: "badge", textContent: "quick" }));
    if (!tooBig && v.seconds > 1800) title.append(Object.assign(document.createElement("span"), { className: "badge slow", textContent: "very slow" }));
    const sub = Object.assign(document.createElement("div"), { className: "o-sub", textContent: v.sub });
    text.append(title, sub);
    const time = document.createElement("div");
    time.className = "o-time";
    time.textContent = tooBig ? "too large" : (v.seconds ? `~${fmtDuration(v.seconds)}` : "…");
    time.append(Object.assign(document.createElement("small"), { textContent: fmtBytes(v.bytes.length) }));
    label.append(input, text, time);
    box.append(label);
  }
  updateStartButton();
}

function selectedVariant() {
  return ui.variants.find((v) => v.key === ui.selected) || null;
}

function updateStartButton() {
  const v = selectedVariant();
  const busy = ui.senderState === "transmitting";
  $("tx-start").disabled = busy || !v || v.bytes.length > MAX_SEND_BYTES;
  if (!busy && v && ["idle", "done", "cancelled", "error"].includes(ui.senderState)) {
    if (ui.senderState === "idle") {
      $("tx-status").textContent = `Ready to send ${fmtBytes(v.bytes.length)} (about ${fmtDuration(v.seconds || 0)}).`;
      $("tx-status").className = "status";
    }
  }
}

$("tx-start").addEventListener("click", async () => {
  const v = selectedVariant();
  if (!v) return;
  try {
    $("tx-start").disabled = true;
    await api("/api/send", { method: "POST", body: v.bytes });
    poll();
  } catch (e) {
    flashError(`Could not start transmission: ${e.message}`);
    updateStartButton();
  }
});

$("tx-cancel").addEventListener("click", async () => {
  try { await api("/api/send/cancel", { method: "POST" }); } catch (e) { flashError(e.message); }
});

function renderSender(s) {
  const prev = ui.senderState;
  ui.senderState = s.state;
  const active = s.state === "transmitting";
  $("tx-visual").classList.toggle("active", active);
  $("tx-cancel").hidden = !active;
  $("tx-start").hidden = active;
  fileInput.disabled = active;
  dropzone.style.pointerEvents = active ? "none" : "";
  if (prev !== s.state) renderOptions();
  updateStartButton();

  const status = $("tx-status");
  if (s.state === "idle") {
    setProgress("tx-progress", "tx-progress-wrap", 0);
    $("tx-percent").textContent = "0%";
    $("tx-time").textContent = "—";
    if (!ui.variants.length) status.textContent = "Choose an image to begin.";
    return;
  }
  const fraction = s.duration ? s.elapsed / s.duration : 0;
  const pct = setProgress("tx-progress", "tx-progress-wrap", s.state === "done" ? 1 : fraction, s.state === "done");
  $("tx-percent").textContent = `${s.state === "done" ? 100 : pct}%`;
  $("tx-time").textContent = `${fmtClock(s.elapsed)} / ${fmtClock(s.duration)}`;
  if (active) {
    status.className = "status";
    status.textContent = `Transmitting packet ${Math.min(s.frames_sent + 1, s.frames_total)} of ${s.frames_total}…  ` +
      `${fmtClock(Math.max(0, s.duration - s.elapsed))} left`;
  } else if (s.state === "done") {
    status.className = "status good";
    status.textContent = "✓ Transmission finished. Check the receiving device.";
  } else if (s.state === "cancelled") {
    status.className = "status";
    status.textContent = "Transmission cancelled.";
  } else if (s.state === "error") {
    status.className = "status bad";
    status.textContent = "✗ Transmission failed (see message above).";
  }
}

// ------------------------------------------------------------------ receive

// The microphone is opened by the browser (which asks the user for permission)
// and the raw samples are streamed to the local server, which decodes them.

const capture = { stream: null, ctx: null, node: null, queue: [], sending: false };

const MIC_CONSTRAINTS = {
  audio: {
    channelCount: 1,
    // Voice-call processing would treat the data tones as noise and remove them.
    echoCancellation: false,
    noiseSuppression: false,
    autoGainControl: false,
  },
};

function micErrorMessage(err) {
  const name = err && err.name;
  const text = String((err && err.message) || "");
  if (name === "NotAllowedError" || name === "SecurityError") {
    if (/system/i.test(text)) {
      return "macOS is blocking this browser from using the microphone. Open System Settings → Privacy & " +
        "Security → Microphone, switch on your browser, then reload this page.";
    }
    return "Microphone access was denied. Click the microphone (or lock) icon in the address bar, choose " +
      "Allow, then press the microphone button again.";
  }
  if (name === "NotFoundError" || name === "OverconstrainedError") return "No microphone was found. Connect one and try again.";
  if (name === "NotReadableError") {
    return "The microphone could not be started: another app may be using it, or macOS is blocking the browser " +
      "(System Settings → Privacy & Security → Microphone).";
  }
  return `Could not start the microphone: ${text || name || "unknown error"}`;
}

async function startListening() {
  ui.micError = null;
  if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    ui.micError = "This browser only allows the microphone on secure pages. Open SonicShare at " +
      "http://127.0.0.1:8765 or http://localhost:8765.";
    renderBanner();
    return;
  }
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia(MIC_CONSTRAINTS); // ← permission popup
  } catch (err) {
    ui.micError = micErrorMessage(err);
    renderBanner();
    refreshMicPermission();
    return;
  }
  try {
    let ctx;
    try { ctx = new AudioContext({ sampleRate: 48000 }); } catch { ctx = new AudioContext(); }
    await ctx.audioWorklet.addModule("/mic-worklet.js");
    await ctx.resume();
    const source = ctx.createMediaStreamSource(stream);
    const node = new AudioWorkletNode(ctx, "sonicshare-capture", {
      processorOptions: { blockSize: Math.round(ctx.sampleRate / 10) }, // 100 ms blocks
    });
    const mute = ctx.createGain();
    mute.gain.value = 0; // keeps the graph running without playing the mic back out loud
    source.connect(node).connect(mute).connect(ctx.destination);
    Object.assign(capture, { stream, ctx, node, queue: [], sending: false });
    await api(`/api/receive/start?rate=${ctx.sampleRate}`, { method: "POST" });
    node.port.onmessage = (e) => sendAudio(e.data);
    // If the user revokes permission or unplugs the mic, the track ends.
    stream.getAudioTracks()[0].addEventListener("ended", () => {
      ui.micError = "The microphone was disconnected or its permission was revoked.";
      stopListening();
    });
  } catch (err) {
    stopCapture();
    flashError(`Could not start listening: ${err.message}`);
  }
  refreshMicPermission();
  poll();
}

function sendAudio(block) {
  if (!capture.node) return;
  capture.queue.push(block);
  if (capture.queue.length > 50) capture.queue.splice(0, capture.queue.length - 50); // >5 s behind: drop oldest
  pumpAudio();
}

async function pumpAudio() {
  if (capture.sending) return;
  capture.sending = true;
  try {
    while (capture.queue.length && capture.node) {
      const block = capture.queue.shift();
      const res = await fetch("/api/receive/audio", {
        method: "POST",
        headers: { "X-SonicShare": "1", "Content-Type": "application/octet-stream" },
        body: block,
      });
      if (res.status === 409) { stopCapture(); break; } // server is no longer listening
    }
  } catch {
    stopCapture();
  } finally {
    capture.sending = false;
  }
}

function stopCapture() {
  if (capture.node) { capture.node.port.onmessage = null; capture.node.disconnect(); }
  if (capture.stream) capture.stream.getTracks().forEach((t) => t.stop()); // turns the browser's mic indicator off
  if (capture.ctx) capture.ctx.close().catch(() => {});
  Object.assign(capture, { stream: null, ctx: null, node: null, queue: [] });
}

async function stopListening() {
  stopCapture();
  try { await api("/api/receive/stop", { method: "POST" }); } catch (e) { flashError(e.message); }
  poll();
}

$("rx-toggle").addEventListener("click", async () => {
  const listening = ["listening", "receiving"].includes(ui.receiverState) || capture.node;
  if (listening) {
    await stopListening();
  } else {
    clearResult();
    await startListening();
  }
});

$("res-again").addEventListener("click", async () => {
  clearResult();
  await startListening();
});

// Show whether the browser will ask, has been allowed, or is blocked.
let micPermission = null;
async function refreshMicPermission() {
  const el = $("mic-perm");
  try {
    micPermission = micPermission || await navigator.permissions.query({ name: "microphone" });
    micPermission.onchange = () => { refreshMicPermission(); if (micPermission.state === "granted") { ui.micError = null; renderBanner(); } };
  } catch {
    el.hidden = true; // this browser cannot report it
    return;
  }
  const text = {
    granted: ["ok", "✓ Microphone access allowed"],
    prompt: ["ask", "Your browser will ask for microphone access"],
    denied: ["blocked", "✗ Microphone blocked: allow it from the icon in the address bar"],
  }[micPermission.state];
  el.hidden = !text;
  if (text) { el.className = `mic-perm ${text[0]}`; el.textContent = text[1]; }
}

function clearResult() {
  ui.resultSha = null;
  if (ui.resultUrl) URL.revokeObjectURL(ui.resultUrl);
  ui.resultUrl = null;
  $("result").hidden = true;
}

const RX_TEXT = {
  idle: ["Not listening", "Press the microphone to start listening."],
  listening: ["Listening…", "Waiting for a SonicShare signal."],
  receiving: ["Signal detected", "Receiving a packet…"],
  complete: ["✓ Transfer complete", "Everything arrived and passed the integrity checks."],
  stopped: ["Stopped", "Press the microphone to listen again."],
  error: ["Microphone problem", "See the message above."],
};
const LOG_ICON = { ok: "✓", error: "✗", warn: "!", signal: "◉", info: "i", done: "✓" };

function renderReceiver(r) {
  ui.receiverState = r.state;
  const active = ["listening", "receiving"].includes(r.state);
  // Session over (complete, stopped, error): release the microphone.
  if (!active && capture.node) stopCapture();
  const card = document.querySelector(".listen-card");
  card.classList.toggle("listening", active);
  card.classList.toggle("receiving", r.state === "receiving");
  $("rx-toggle").setAttribute("aria-pressed", String(active));
  $("rx-toggle").setAttribute("aria-label", active ? "Stop listening" : "Start listening");

  let [title, sub] = RX_TEXT[r.state] || [r.state, ""];
  if (r.state === "listening" && r.total) sub = `Waiting for the next packet (${r.received} of ${r.total} so far).`;
  if (r.state === "listening" && r.listening_for) sub += `  ${fmtClock(r.listening_for)}`;
  if (r.state === "complete" && r.result && r.result.mime.startsWith("image/")) title = "✓ Image received";
  $("rx-state").textContent = title;
  $("rx-state").className = `rx-state ${r.state === "complete" ? "good" : r.state === "error" ? "bad" : ""}`;
  $("rx-sub").textContent = sub;

  const levelPct = active ? Math.max(0, Math.min(100, ((r.level_db + 80) / 70) * 100)) : 0;
  $("rx-level").style.width = `${levelPct}%`;
  $("rx-level-text").textContent = active ? `${Math.round(r.level_db)} dB` : "— dB";

  $("st-packets").textContent = r.total ? `${r.received}/${r.total}` : String(r.received);
  $("st-crc").textContent = String(r.crc_errors);
  $("st-missing").textContent = String(r.missing.length);
  $("st-quality").textContent = r.quality == null ? "—" : `${Math.round(r.quality * 100)}%`;
  const fraction = r.total ? r.received / r.total : 0;
  const pct = setProgress("rx-progress", "rx-progress-wrap", fraction, r.state === "complete");
  $("rx-percent").textContent = `${pct}%`;
  $("rx-count").textContent = r.total
    ? `${r.received} of ${r.total} packets${r.missing.length ? `, missing #${r.missing.map((m) => m + 1).join(", #")}` : ""}`
    : (active ? "waiting for first packet" : "—");

  const log = $("rx-log");
  log.replaceChildren();
  if (!r.events.length) {
    log.append(Object.assign(document.createElement("li"), { className: "log-empty", textContent: "Nothing yet." }));
  }
  for (const ev of r.events) {
    const li = document.createElement("li");
    li.className = ev.kind;
    li.append(
      Object.assign(document.createElement("span"), { className: "t", textContent: `${ev.t.toFixed(1)} s` }),
      Object.assign(document.createElement("span"), { className: "i", textContent: LOG_ICON[ev.kind] || "·" }),
      Object.assign(document.createElement("span"), { textContent: ev.text }),
    );
    log.append(li);
  }

  if (r.result && r.result.sha256 !== ui.resultSha) showResult(r.result);
}

async function showResult(result) {
  ui.resultSha = result.sha256;
  let blob;
  try {
    blob = await api("/api/receive/data");
  } catch (e) {
    flashError(`Could not load the received data: ${e.message}`);
    return;
  }
  if (ui.resultUrl) URL.revokeObjectURL(ui.resultUrl);
  ui.resultUrl = URL.createObjectURL(blob);
  const box = $("result-preview");
  box.replaceChildren();
  const isImage = result.mime.startsWith("image/");
  let dims = "—";
  if (isImage) {
    const img = Object.assign(document.createElement("img"), { src: ui.resultUrl, alt: "Received image" });
    box.append(img);
    try {
      await img.decode();
      dims = `${img.naturalWidth} × ${img.naturalHeight} px`;
      // Small copies (e.g. 64 px) would be a speck at actual size: enlarge them for viewing.
      const longest = Math.max(img.naturalWidth, img.naturalHeight);
      if (longest < 240) {
        const scale = Math.min(6, 320 / longest);
        img.style.width = `${Math.round(img.naturalWidth * scale)}px`;
        box.append(Object.assign(document.createElement("p"), {
          className: "enlarged-note", textContent: `Shown enlarged ${scale.toFixed(1)}×. The file is ${dims}.` }));
      }
    } catch {
      dims = "could not decode";
    }
  } else if (result.mime === "text/plain") {
    box.append(Object.assign(document.createElement("pre"), { textContent: await blob.text() }));
  } else {
    box.append(Object.assign(document.createElement("p"), { textContent: "Binary data (not an image)." }));
  }
  const ext = { "image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp",
                "image/bmp": "bmp", "text/plain": "txt" }[result.mime] || "bin";
  const stamp = new Date().toISOString().replace(/[-:]/g, "").replace("T", "-").slice(0, 15);
  const save = $("res-save");
  save.href = ui.resultUrl;
  save.download = `sonicshare-${stamp}.${ext}`;
  save.lastChild.textContent = isImage ? "Save image" : "Save file";
  $("res-size").textContent = fmtBytes(result.bytes);
  $("res-type").textContent = result.mime;
  $("res-dims").textContent = dims;
  $("res-dims-row").hidden = !isImage;
  $("res-sha").textContent = result.sha256;
  $("result").hidden = false;
}

// ------------------------------------------------------------------ settings

const dialog = $("settings");

function renderSettingsSummary() {
  const s = ui.settings;
  $("settings-summary").textContent = `${s.baud} baud · ${TONE_LABELS[s.tones] || s.tones}`;
}

$("open-settings").addEventListener("click", () => {
  const form = $("settings-form");
  form.baud.value = ui.settings.baud;
  form.tones.value = ui.settings.tones;
  $("settings-error").hidden = true;
  dialog.showModal();
});

$("settings-form").addEventListener("submit", async (e) => {
  if (e.submitter && e.submitter.value !== "save") return; // Cancel closes the dialog
  e.preventDefault();
  const form = e.target;
  try {
    ui.settings = await api("/api/settings", { method: "POST", json: { baud: form.baud.value, tones: form.tones.value } });
    renderSettingsSummary();
    dialog.close();
    await refreshEstimates();
  } catch (err) {
    $("settings-error").textContent = err.message;
    $("settings-error").hidden = false;
  }
});

// ------------------------------------------------------------------ polling

let pollTimer = null;

async function poll() {
  clearTimeout(pollTimer);
  try {
    const st = await api("/api/status");
    ui.connectionLost = false;
    if (st.settings.baud !== ui.settings.baud || st.settings.tones !== ui.settings.tones) {
      ui.settings = st.settings;
      renderSettingsSummary();
      refreshEstimates();
    }
    renderSender(st.sender);
    renderReceiver(st.receiver);
    renderBanner(st.receiver, st.sender);
  } catch {
    ui.connectionLost = true;
    renderBanner();
  }
  const active = ["transmitting"].includes(ui.senderState) || ["listening", "receiving"].includes(ui.receiverState);
  pollTimer = setTimeout(poll, active ? 250 : 1000);
}

setMode(location.hash === "#receive" ? "receive" : "send");
renderSettingsSummary();
refreshMicPermission();
poll();

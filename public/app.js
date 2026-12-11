// SonicShare UI. Everything (encoding, playback, recording, decoding) runs in
// this page; the server, if any, only delivers these static files.
import { makeConfig } from "./modem/config.js";
import { estimateAirtime } from "./modem/modem.js";
import { Receiver, Transmitter } from "./modem/audio.js";

const $ = (id) => document.getElementById(id);
const MAX_SEND_BYTES = 64 * 1024;
const COPY_SIZES = [
  { key: "tiny", label: "Tiny copy", px: 64 },
  { key: "small", label: "Small copy", px: 128 },
  { key: "medium", label: "Medium copy", px: 256 },
];
// Speed = number of tones at 50 baud. In simulation, more tones at 50 baud held up far
// better than a faster symbol rate (docs/DESIGN.md, "Speed modes").
const SPEEDS = { reliable: "Reliable", fast: "Fast", fastest: "Fastest" };
const TONE_PLANS = { "1000,2000": [1000, 2000], "1500,2500": [1500, 2500], "2000,3000": [2000, 3000] };
const TONE_LABELS = { "1000,2000": "1–2 kHz", "1500,2500": "1.5–2.5 kHz", "2000,3000": "2–3 kHz" };
const SETTINGS_KEY = "sonicshare.settings";
const QUALITY = 0.7; // image quality of the smaller copies (0..1)

const ui = {
  settings: loadSettings(),
  variants: [],       // [{key, title, sub, bytes: Uint8Array, seconds}]
  selected: null,
  tx: null,           // Transmitter
  txState: { state: "idle" },
  rx: null,           // Receiver
  rxState: { state: "idle", events: [], missing: [], received: 0, total: null, crcErrors: 0, quality: null, levelDb: -120 },
  resultShown: null,  // the Uint8Array currently displayed
  resultUrl: null,
  micError: null,     // why the microphone could not be opened (stays until fixed)
  transient: null,    // {message, until}
};

// ------------------------------------------------------------------ settings

function loadSettings() {
  try {
    const s = JSON.parse(localStorage.getItem(SETTINGS_KEY));
    if (s && SPEEDS[s.speed] && TONE_PLANS[s.tones]) return s;
    if (s && TONE_PLANS[s.tones]) return { speed: "reliable", tones: s.tones }; // settings from an older version
  } catch { /* ignore */ }
  return { speed: "reliable", tones: "1000,2000" };
}

/** Modem parameters for the current settings (sample rate is added by the audio code). */
function modemOverrides() {
  const [lo, hi] = TONE_PLANS[ui.settings.tones];
  const tones = {
    reliable: [lo, hi],
    fast: [0, 1, 2, 3].map((i) => lo + (i * (hi - lo)) / 3),
    fastest: Array.from({ length: 16 }, (_, i) => 900 + 150 * i),
  }[ui.settings.speed];
  return { symbolDuration: 0.020, tones };
}

function estimateConfig() {
  return makeConfig({ ...modemOverrides(), sampleRate: 48000 });
}

// ------------------------------------------------------------------ helpers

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

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

function flashError(message) {
  ui.transient = { message, until: Date.now() + 7000 };
  renderBanner();
  setTimeout(renderBanner, 7100);
}

function renderBanner() {
  const rx = ui.rxState, tx = ui.txState;
  let message = null, warn = false;
  if (ui.micError) message = ui.micError;
  else if (ui.transient && ui.transient.until > Date.now()) message = ui.transient.message;
  else if (rx.state === "error") message = `Microphone: ${rx.error}`;
  else if (tx.state === "error") message = `Speaker: ${tx.error}`;
  else if (rx.warning && ["listening", "receiving"].includes(rx.state)) { message = rx.warning; warn = true; }
  const b = $("banner");
  b.hidden = !message;
  if (message) { b.textContent = message; b.className = warn ? "banner warn" : "banner"; }
}

// ------------------------------------------------------------------ modes

function setMode(mode) {
  for (const tab of document.querySelectorAll(".modes button")) tab.setAttribute("aria-selected", String(tab.dataset.mode === mode));
  $("view-send").hidden = mode !== "send";
  $("view-receive").hidden = mode !== "receive";
  history.replaceState(null, "", `#${mode}`);
}
for (const tab of document.querySelectorAll(".modes button")) tab.addEventListener("click", () => setMode(tab.dataset.mode));

// ================================================================== SEND

const fileInput = $("file-input");
const dropzone = $("dropzone");
const sending = () => ui.txState.state === "transmitting";

fileInput.addEventListener("change", () => fileInput.files[0] && loadImage(fileInput.files[0]));
dropzone.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileInput.click(); }
});
dropzone.addEventListener("dragover", (e) => { e.preventDefault(); dropzone.classList.add("drag"); });
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("drag"));
dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  dropzone.classList.remove("drag");
  if (!sending() && e.dataTransfer.files[0]) loadImage(e.dataTransfer.files[0]);
});

async function makeCopy(bitmap, maxPx) {
  const scale = maxPx / Math.max(bitmap.width, bitmap.height);
  const w = Math.max(1, Math.round(bitmap.width * scale)), h = Math.max(1, Math.round(bitmap.height * scale));
  const canvas = el("canvas", { width: w, height: h });
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#fff"; // flatten transparency onto white (JPEG has none)
  ctx.fillRect(0, 0, w, h);
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(bitmap, 0, 0, w, h);
  // Every byte costs air time, so encode as WebP and JPEG and keep the smaller.
  // (A browser that cannot encode WebP returns PNG instead; that is then skipped.)
  const encode = (type) => new Promise((resolve) => canvas.toBlob(resolve, type, QUALITY));
  let best = null;
  for (const type of ["image/webp", "image/jpeg"]) {
    const blob = await encode(type);
    if (blob && blob.type === type && (!best || blob.size < best.size)) best = blob;
  }
  return { bytes: new Uint8Array(await best.arrayBuffer()), w, h, format: best.type === "image/webp" ? "WebP" : "JPEG" };
}

async function loadImage(file) {
  if (!file.type.startsWith("image/")) { flashError("Please choose an image file."); return; }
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
      variants.push({ key: size.key, title: size.label, sub: `${copy.w} × ${copy.h} px ${copy.format}`, bytes: copy.bytes });
    }
    bitmap.close();
  } catch {
    $("meta-dims").textContent = "browser cannot decode this format";
  }
  variants.push({ key: "original", title: "Original file", sub: "exact bytes, unchanged", bytes: original });
  ui.variants = variants;
  ui.selected = null;
  refreshEstimates();
}

function refreshEstimates() {
  const cfg = estimateConfig();
  $("rate-hint").textContent = String(Math.round(cfg.rawBitRate));
  for (const v of ui.variants) v.seconds = estimateAirtime(cfg, v.bytes.length);
  if (!ui.variants.some((v) => v.key === ui.selected)) {
    // Default: the biggest version that still arrives within ~10 minutes.
    const ok = ui.variants.filter((v) => v.bytes.length <= MAX_SEND_BYTES && v.seconds <= 600);
    ui.selected = (ok.length ? ok[ok.length - 1] : ui.variants[0])?.key ?? null;
  }
  renderOptions();
}

function renderOptions() {
  const box = $("options");
  if (!ui.variants.length) return;
  box.replaceChildren();
  for (const v of ui.variants) {
    const tooBig = v.bytes.length > MAX_SEND_BYTES;
    const input = el("input", { type: "radio", name: "size", value: v.key, checked: v.key === ui.selected, disabled: tooBig || sending() });
    input.addEventListener("change", () => { ui.selected = v.key; renderSender(); });
    const title = el("div", { className: "o-title", textContent: v.title });
    if (!tooBig && v.seconds <= 300) title.append(el("span", { className: "badge", textContent: "quick" }));
    if (!tooBig && v.seconds > 1800) title.append(el("span", { className: "badge slow", textContent: "very slow" }));
    const time = el("div", { className: "o-time", textContent: tooBig ? "too large" : `~${fmtDuration(v.seconds)}` },
      el("small", { textContent: fmtBytes(v.bytes.length) }));
    box.append(el("label", { className: "option" }, input, el("div", {}, title, el("div", { className: "o-sub", textContent: v.sub })), time));
  }
  renderSender();
}

const selectedVariant = () => ui.variants.find((v) => v.key === ui.selected) || null;

$("tx-start").addEventListener("click", () => {
  const v = selectedVariant();
  if (!v || sending()) return;
  if (ui.rx) { flashError("Stop listening on this device before sending."); return; }
  ui.tx = new Transmitter(modemOverrides(), (s) => { ui.txState = s; renderSender(); renderBanner(); });
  try {
    ui.tx.start(v.bytes); // must run inside the click: browsers only allow audio after a gesture
  } catch (err) {
    flashError(`Could not start transmission: ${err.message}`);
  }
});

$("tx-cancel").addEventListener("click", () => ui.tx?.cancel());

function renderSender() {
  const s = ui.txState, active = s.state === "transmitting", v = selectedVariant();
  $("tx-visual").classList.toggle("active", active);
  $("tx-cancel").hidden = !active;
  $("tx-start").hidden = active;
  $("tx-start").disabled = !v || v.bytes.length > MAX_SEND_BYTES;
  fileInput.disabled = active;
  dropzone.style.pointerEvents = active ? "none" : "";
  for (const input of document.querySelectorAll('#options input')) {
    const variant = ui.variants.find((x) => x.key === input.value);
    input.disabled = active || (variant && variant.bytes.length > MAX_SEND_BYTES);
  }
  const status = $("tx-status");
  if (s.state === "idle") {
    setProgress("tx-progress", "tx-progress-wrap", 0);
    $("tx-percent").textContent = "0%";
    $("tx-time").textContent = "—";
    status.className = "status";
    status.textContent = v ? `Ready to send ${fmtBytes(v.bytes.length)} (about ${fmtDuration(v.seconds)}).` : "Choose an image to begin.";
    return;
  }
  const done = s.state === "done", sendingNow = active && s.phase === "sending";
  const pct = setProgress("tx-progress", "tx-progress-wrap", done ? 1 : sendingNow ? s.elapsed / s.duration : active && s.phase === "listening" ? 1 : 0, done && s.confirmed);
  $("tx-percent").textContent = `${pct}%`;
  $("tx-time").textContent = sendingNow ? `${fmtClock(s.elapsed)} / ${fmtClock(s.duration)}` : "—";
  const roundLabel = s.round > 1 ? `Round ${s.round}: ` : "";
  status.className = "status";
  if (active && s.phase === "permission") {
    status.textContent = "Allow the microphone, so the receiver can ask for packets it missed…";
  } else if (sendingNow) {
    const resend = s.round > 1 && s.framesTotal > 1 ? `resending packet ${Math.min(s.framesSent + 1, s.framesTotal - 1)} of ${s.framesTotal - 1} the receiver missed`
      : s.round > 1 ? "asking the receiver what it still needs"
        : `sending packet ${Math.min(s.framesSent + 1, s.framesTotal)} of ${s.framesTotal}`;
    status.textContent = `${roundLabel}${resend[0].toUpperCase()}${resend.slice(1)}…  ${fmtClock(s.duration - s.elapsed)} left`;
  } else if (active && s.phase === "listening") {
    status.textContent = `Listening for the receiver's reply… ${Math.ceil(s.listenLeft)} s`;
  } else if (done && s.confirmed) {
    status.className = "status good";
    status.textContent = s.round > 1
      ? `✓ The receiver confirmed it has everything (after ${s.round - 1} extra round${s.round > 2 ? "s" : ""}).`
      : "✓ The receiver confirmed it has everything.";
  } else if (done) {
    status.textContent = s.note || "Transmission finished. Check the receiving device.";
  } else if (s.state === "cancelled") {
    status.textContent = "Transmission cancelled.";
  } else {
    status.className = "status bad";
    status.textContent = "✗ Transmission failed (see message above).";
  }
}

// =============================================================== RECEIVE

const listening = () => !!ui.rxState.active;

async function startListening() {
  if (sending()) { flashError("Wait for the transmission to finish (or cancel it) before listening."); return; }
  if (listening()) ui.rx?.stop(); // e.g. "Listen again" while still confirming the last transfer
  clearResult();
  ui.micError = null;
  const rx = new Receiver(modemOverrides(), (s) => { ui.rxState = s; renderReceiver(); renderBanner(); });
  try {
    await rx.start(); // ← the browser shows its microphone permission popup here
    ui.rx = rx;
    ui.lastRx = rx;
  } catch (err) {
    ui.micError = err.userMessage || err.message;
    renderBanner();
  }
  refreshMicPermission();
}

function stopListening() {
  ui.rx?.stop();
}

$("rx-toggle").addEventListener("click", () => (listening() ? stopListening() : startListening()));
$("res-again").addEventListener("click", startListening);

function clearResult() {
  ui.resultShown = null;
  if (ui.resultUrl) URL.revokeObjectURL(ui.resultUrl);
  ui.resultUrl = null;
  $("result").hidden = true;
}

const RX_TEXT = {
  idle: ["Not listening", "Press the microphone to start listening."],
  listening: ["Listening…", "Waiting for a SonicShare signal."],
  receiving: ["Signal detected", "Receiving a packet…"],
  complete: ["✓ Transfer complete", "Everything arrived and passed the integrity checks."],
  confirming: ["✓ Transfer complete", "Letting the sender know… (you can save the image now)"],
  stopped: ["Stopped", "Press the microphone to listen again."],
  error: ["Microphone problem", "See the message above."],
};
const LOG_ICON = { ok: "✓", error: "✗", warn: "!", signal: "◉", info: "i", done: "✓" };

function sniffMime(d) {
  const ascii = (a, b) => String.fromCharCode(...d.subarray(a, b));
  if (d[0] === 0xff && d[1] === 0xd8 && d[2] === 0xff) return "image/jpeg";
  if (d[0] === 0x89 && ascii(1, 4) === "PNG") return "image/png";
  if (ascii(0, 4) === "GIF8") return "image/gif";
  if (ascii(0, 4) === "RIFF" && ascii(8, 12) === "WEBP") return "image/webp";
  if (ascii(0, 2) === "BM") return "image/bmp";
  try { new TextDecoder("utf-8", { fatal: true }).decode(d); return "text/plain"; } catch { return "application/octet-stream"; }
}

function renderReceiver() {
  const r = ui.rxState, active = listening();
  if (!active) ui.rx = null;
  const card = document.querySelector(".listen-card");
  card.classList.toggle("listening", active);
  card.classList.toggle("receiving", r.state === "receiving");
  $("rx-toggle").setAttribute("aria-pressed", String(active));
  $("rx-toggle").setAttribute("aria-label", active ? "Stop listening" : "Start listening");

  let [title, sub] = RX_TEXT[r.state === "complete" && active ? "confirming" : r.state] || [r.state, ""];
  if (r.state === "listening" && r.total) sub = `Waiting for the next packet (${r.received} of ${r.total} so far).`;
  if (r.replying === "nack") [title, sub] = ["Asking for missing packets…", `Telling the sender which ${r.missing.length === 1 ? "packet" : "packets"} to resend.`];
  if (r.state === "listening" && r.listeningFor) sub += `  ${fmtClock(r.listeningFor)}`;
  if (r.state === "complete" && r.data && sniffMime(r.data).startsWith("image/")) title = "✓ Image received";
  $("rx-state").textContent = title;
  $("rx-state").className = `rx-state ${r.state === "complete" ? "good" : r.state === "error" ? "bad" : ""}`;
  $("rx-sub").textContent = sub;

  $("rx-level").style.width = `${active ? Math.max(0, Math.min(100, ((r.levelDb + 80) / 70) * 100)) : 0}%`;
  $("rx-level-text").textContent = active ? `${Math.round(r.levelDb)} dB` : "— dB";

  $("st-packets").textContent = r.total ? `${r.received}/${r.total}` : String(r.received);
  $("st-fixed").textContent = String(r.corrected);
  $("st-crc").textContent = String(r.crcErrors);
  $("st-quality").textContent = r.quality == null ? "—" : `${Math.round(r.quality * 100)}%`;
  const pct = setProgress("rx-progress", "rx-progress-wrap", r.total ? r.received / r.total : 0, r.state === "complete");
  $("rx-percent").textContent = `${pct}%`;
  $("rx-count").textContent = r.total
    ? `${r.received} of ${r.total} packets${r.missing.length ? `, missing #${r.missing.map((m) => m + 1).join(", #")}` : ""}`
    : (active ? "waiting for first packet" : "—");

  const log = $("rx-log");
  log.replaceChildren(...(r.events.length ? r.events.map((ev) => el("li", { className: ev.kind },
    el("span", { className: "t", textContent: `${ev.t.toFixed(1)} s` }),
    el("span", { className: "i", textContent: LOG_ICON[ev.kind] || "·" }),
    el("span", { textContent: ev.text }))) : [el("li", { className: "log-empty", textContent: "Nothing yet." })]));

  if (r.data && r.data !== ui.resultShown) showResult(r.data);

  const rec = $("rx-recording");
  rec.hidden = active || !ui.lastRx || !r.hasRecording;
}

// A WAV of what the microphone heard lets a failed transfer be analysed afterwards.
$("rx-recording").addEventListener("click", (e) => {
  const blob = ui.lastRx?.recordingWav();
  if (!blob) { e.preventDefault(); return; }
  const link = e.currentTarget;
  if (link.href) URL.revokeObjectURL(link.href);
  link.href = URL.createObjectURL(blob);
  link.download = `sonicshare-mic-${new Date().toISOString().replace(/[-:]/g, "").replace("T", "-").slice(0, 15)}.wav`;
});

async function showResult(data) {
  ui.resultShown = data;
  const mime = sniffMime(data), isImage = mime.startsWith("image/");
  const blob = new Blob([data], { type: mime });
  if (ui.resultUrl) URL.revokeObjectURL(ui.resultUrl);
  ui.resultUrl = URL.createObjectURL(blob);
  const box = $("result-preview");
  box.replaceChildren();
  let dims = "—";
  if (isImage) {
    const img = el("img", { src: ui.resultUrl, alt: "Received image" });
    box.append(img);
    try {
      await img.decode();
      dims = `${img.naturalWidth} × ${img.naturalHeight} px`;
      const longest = Math.max(img.naturalWidth, img.naturalHeight);
      if (longest < 240) { // small copies would be a speck at actual size
        const scale = Math.min(6, 320 / longest);
        img.style.width = `${Math.round(img.naturalWidth * scale)}px`;
        box.append(el("p", { className: "enlarged-note", textContent: `Shown enlarged ${scale.toFixed(1)}×. The file is ${dims}.` }));
      }
    } catch { dims = "could not decode"; }
  } else if (mime === "text/plain") {
    box.append(el("pre", { textContent: new TextDecoder().decode(data) }));
  } else {
    box.append(el("p", { textContent: "Binary data (not an image)." }));
  }
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", data));
  const ext = { "image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp", "image/bmp": "bmp", "text/plain": "txt" }[mime] || "bin";
  const stamp = new Date().toISOString().replace(/[-:]/g, "").replace("T", "-").slice(0, 15);
  const save = $("res-save");
  save.href = ui.resultUrl;
  save.download = `sonicshare-${stamp}.${ext}`;
  save.lastChild.textContent = isImage ? "Save image" : "Save file";
  $("res-size").textContent = fmtBytes(data.length);
  $("res-type").textContent = mime;
  $("res-dims").textContent = dims;
  $("res-dims-row").hidden = !isImage;
  $("res-sha").textContent = Array.from(digest, (b) => b.toString(16).padStart(2, "0")).join("");
  $("result").hidden = false;
}

// Keep the "listening for" clock and level fresh even between audio blocks.
setInterval(() => { if (ui.rx && listening()) { ui.rxState = ui.rx.snapshot(); renderReceiver(); } }, 1000);

// Show whether the browser will ask, has been allowed, or is blocked.
let micPermission = null;
async function refreshMicPermission() {
  const node = $("mic-perm");
  try {
    micPermission = micPermission || (await navigator.permissions.query({ name: "microphone" }));
    micPermission.onchange = () => {
      refreshMicPermission();
      if (micPermission.state === "granted") { ui.micError = null; renderBanner(); }
    };
  } catch { node.hidden = true; return; } // this browser cannot report it
  const text = {
    granted: ["ok", "✓ Microphone access allowed"],
    prompt: ["ask", "Your browser will ask for microphone access"],
    denied: ["blocked", "✗ Microphone blocked: allow it from the icon in the address bar"],
  }[micPermission.state];
  node.hidden = !text;
  if (text) { node.className = `mic-perm ${text[0]}`; node.textContent = text[1]; }
}

// ============================================================== SETTINGS

const dialog = $("settings");

function renderSettingsSummary() {
  const band = ui.settings.speed === "fastest" ? "0.9–3.15 kHz" : TONE_LABELS[ui.settings.tones];
  $("settings-summary").textContent = `${SPEEDS[ui.settings.speed]} · ${band}`;
  $("rate-hint").textContent = String(Math.round(estimateConfig().rawBitRate));
}

$("open-settings").addEventListener("click", () => {
  const form = $("settings-form");
  form.speed.value = ui.settings.speed;
  form.tones.value = ui.settings.tones;
  $("settings-error").hidden = true;
  dialog.showModal();
});

$("settings-form").addEventListener("submit", (e) => {
  if (e.submitter && e.submitter.value !== "save") return; // Cancel just closes
  e.preventDefault();
  if (sending() || listening()) {
    $("settings-error").textContent = "Stop sending/listening before changing settings.";
    $("settings-error").hidden = false;
    return;
  }
  ui.settings = { speed: e.target.speed.value, tones: e.target.tones.value };
  localStorage.setItem(SETTINGS_KEY, JSON.stringify(ui.settings));
  renderSettingsSummary();
  dialog.close();
  if (ui.variants.length) refreshEstimates();
});

// ================================================================ STARTUP

setMode(location.hash === "#receive" ? "receive" : "send");
renderSettingsSummary();
renderSender();
renderReceiver();
refreshMicPermission();

// Offline support: cache the app after the first visit (needs https or localhost).
if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("./sw.js").catch(() => { /* app still works online */ });
}

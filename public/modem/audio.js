// Browser audio: speaker output (Transmitter) and microphone input (Receiver).
// Everything runs in the page; no audio or image data ever leaves the device
// except as sound.
import { makeConfig } from "./config.js";
import { FRAME_LEAD_IN, Modulator, frameDuration } from "./modem.js";
import { encodePacket } from "./packet.js";
import { StreamDecoder } from "./receiver.js";
import { DEFAULT_CHUNK, Reassembler, newTransferId, packetize } from "./transport.js";

// Keep the screen on during a transfer: a sleeping phone stops its audio.
async function keepAwake() {
  try { return await navigator.wakeLock?.request("screen"); } catch { return null; }
}

// ================================================================ sender

/**
 * Plays a transfer through the speaker. Frames are generated just before they
 * are needed and scheduled on the audio clock, so long transfers never hold
 * minutes of audio in memory and timing stays sample-accurate.
 * onUpdate({state, elapsed, duration, framesSent, framesTotal, error})
 * state: "transmitting" | "done" | "cancelled" | "error"
 */
export class Transmitter {
  constructor(modemOverrides, onUpdate) {
    this.overrides = modemOverrides;
    this.onUpdate = onUpdate;
    this.sources = [];
  }

  /** Must be called from a click handler (browsers only start audio after a user gesture). */
  start(data) {
    this.ctx = new AudioContext();
    const fs = this.ctx.sampleRate;
    this.cfg = makeConfig({ ...this.overrides, sampleRate: fs });
    this.mod = new Modulator(this.cfg);
    this.frames = packetize(data, newTransferId(), DEFAULT_CHUNK).map(encodePacket);
    this.lead = Math.round(FRAME_LEAD_IN * fs);
    this.gap = Math.round(this.cfg.interFrameGap * fs);
    this.ends = [];
    let t = 0;
    for (const f of this.frames) { t += FRAME_LEAD_IN + frameDuration(this.cfg, f.length) + this.cfg.interFrameGap; this.ends.push(t); }
    this.duration = t;
    this.next = 0;
    this.state = "transmitting";
    this.ctx.resume().then(() => {
      this.t0 = this.ctx.currentTime + 0.25;
      this.nextAt = this.t0;
      this.tick();
      this.timer = setInterval(() => this.tick(), 200);
    }).catch((err) => this.fail(err));
    keepAwake().then((lock) => { this.wakeLock = lock; });
    this.report();
  }

  tick() {
    if (this.state !== "transmitting") return;
    try {
      // Keep about 3 seconds of audio scheduled ahead of the playhead.
      while (this.next < this.frames.length && this.nextAt < this.ctx.currentTime + 3) {
        const wave = this.mod.frameWaveform(this.frames[this.next]);
        const buffer = this.ctx.createBuffer(1, this.lead + wave.length + this.gap, this.ctx.sampleRate);
        buffer.copyToChannel(wave, 0, this.lead);
        const src = this.ctx.createBufferSource();
        src.buffer = buffer;
        src.connect(this.ctx.destination);
        src.start(this.nextAt);
        this.sources.push(src);
        this.nextAt += buffer.length / this.ctx.sampleRate;
        this.next++;
      }
      if (this.elapsed >= this.duration) this.finish("done");
      else this.report();
    } catch (err) {
      this.fail(err);
    }
  }

  get elapsed() {
    return this.t0 === undefined ? 0 : Math.max(0, Math.min(this.duration, this.ctx.currentTime - this.t0));
  }

  report(error = null) {
    const elapsed = this.state === "done" ? this.duration : this.elapsed;
    this.onUpdate({
      state: this.state, elapsed, duration: this.duration, error,
      framesTotal: this.frames.length, framesSent: this.ends.filter((e) => e <= elapsed + 1e-6).length,
    });
  }

  cancel() { if (this.state === "transmitting") this.finish("cancelled"); }

  fail(err) { this.finish("error", err.message || String(err)); }

  finish(state, error = null) {
    clearInterval(this.timer);
    for (const s of this.sources) { try { s.stop(); } catch { /* already stopped */ } }
    this.sources = [];
    this.state = state;
    this.ctx.close().catch(() => {});
    this.wakeLock?.release().catch(() => {});
    this.report(error);
  }
}

// ============================================================== receiver

const MIC_CONSTRAINTS = {
  audio: {
    channelCount: 1,
    // Voice-call processing treats the data tones as noise and removes them.
    echoCancellation: false,
    noiseSuppression: false,
    autoGainControl: false,
  },
};

/** Human explanation for a getUserMedia failure. */
export function micErrorMessage(err) {
  const name = err && err.name, text = String((err && err.message) || "");
  if (name === "NotAllowedError" || name === "SecurityError") {
    if (/system/i.test(text)) {
      return "Your operating system is blocking this browser from using the microphone. Allow it in the system " +
        "privacy settings (macOS: System Settings → Privacy & Security → Microphone; Android: Settings → Apps → " +
        "your browser → Permissions), then reload this page.";
    }
    return "Microphone access was denied. Tap the microphone (or lock) icon in the address bar, choose Allow, " +
      "then press the microphone button again.";
  }
  if (name === "NotFoundError" || name === "OverconstrainedError") return "No microphone was found.";
  if (name === "NotReadableError") return "The microphone could not be started. Another app may be using it.";
  return `Could not start the microphone: ${text || name || "unknown error"}`;
}

/**
 * Listens on the microphone and decodes in the page.
 * onUpdate(state) gets a snapshot; see snapshot() for the fields.
 */
export class Receiver {
  static SILENCE_WARNING_SECONDS = 2;

  constructor(modemOverrides, onUpdate) {
    this.overrides = modemOverrides;
    this.onUpdate = onUpdate;
    this.state = "idle";
  }

  /** Throws (with .userMessage) if the microphone cannot be opened. */
  async start() {
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      const err = new Error("insecure");
      err.userMessage = "Browsers only allow the microphone on secure pages. Open SonicShare over https:// " +
        "(or http://localhost when running it locally).";
      throw err;
    }
    try {
      this.stream = await navigator.mediaDevices.getUserMedia(MIC_CONSTRAINTS); // ← permission popup
    } catch (err) {
      err.userMessage = micErrorMessage(err);
      throw err;
    }
    try {
      this.ctx = new AudioContext();
      await this.ctx.audioWorklet.addModule(new URL("../mic-worklet.js", import.meta.url));
      await this.ctx.resume();
      const fs = this.ctx.sampleRate;
      this.cfg = makeConfig({ ...this.overrides, sampleRate: fs });
      this.decoder = new StreamDecoder(this.cfg);
      this.reassembler = new Reassembler();
      Object.assign(this, {
        events: [], crcErrors: 0, quality: null, levelDb: -120, silent: 0, warning: null,
        data: null, startedAt: performance.now(), error: null,
      });
      const source = this.ctx.createMediaStreamSource(this.stream);
      this.node = new AudioWorkletNode(this.ctx, "sonicshare-capture", { processorOptions: { blockSize: Math.round(fs / 10) } });
      const mute = this.ctx.createGain();
      mute.gain.value = 0; // keep the graph running without playing the mic back
      source.connect(this.node).connect(mute).connect(this.ctx.destination);
      this.node.port.onmessage = (e) => this.process(e.data);
      this.stream.getAudioTracks()[0].addEventListener("ended", () => {
        this.close("error", "The microphone was disconnected or its permission was revoked.");
      });
      this.state = "listening";
      keepAwake().then((lock) => { this.wakeLock = lock; });
      this.report();
    } catch (err) {
      this.release();
      err.userMessage = `Could not start listening: ${err.message}`;
      throw err;
    }
  }

  log(time, kind, text) {
    this.events.unshift({ t: time, kind, text });
    if (this.events.length > 40) this.events.pop();
  }

  process(block) {
    if (this.state !== "listening" && this.state !== "receiving") return;
    let sum = 0, allZero = true;
    for (const v of block) { sum += v * v; if (v !== 0) allZero = false; }
    this.levelDb = 10 * Math.log10(sum / block.length + 1e-18);
    // A real microphone always hears some noise; exact zeros mean it is muted or blocked.
    this.silent = allZero ? this.silent + block.length : 0;
    this.warning = this.silent > Receiver.SILENCE_WARNING_SECONDS * this.cfg.sampleRate
      ? "The microphone is sending pure silence. Check that the right microphone is selected and not muted."
      : null;

    const r = this.reassembler;
    for (const ev of this.decoder.feed(block)) {
      if (ev.kind === "preamble") { this.log(ev.time, "signal", "Signal detected, decoding packet…"); continue; }
      if (ev.kind === "crc_error") { this.crcErrors++; this.log(ev.time, "error", "Packet corrupted (CRC mismatch), discarded"); continue; }
      if (ev.kind !== "packet") { this.log(ev.time, "warn", `Not a valid frame (${ev.detail})`); continue; }
      const p = ev.packet, result = r.add(p);
      this.quality = ev.confidence;
      if (result === "new") this.log(ev.time, "ok", `Packet ${p.seq + 1} of ${p.total} received (${p.payload.length} B)`);
      else if (result === "duplicate") this.log(ev.time, "info", `Packet ${p.seq + 1} received again (duplicate)`);
      else if (result === "end") {
        const missing = r.missing;
        this.log(ev.time, missing.length ? "warn" : "info",
          missing.length ? `End of transmission: missing packet(s) ${missing.map((m) => m + 1).join(", ")}` : "End of transmission");
      } else this.log(ev.time, "warn", `Packet ignored (${result})`);
    }
    this.state = this.decoder.busy ? "receiving" : "listening";
    if (r.complete) {
      this.data = r.data();
      this.log(this.decoder.samplesSeen / this.cfg.sampleRate, "done", `Transfer complete: ${this.data.length} bytes`);
      this.close("complete");
      return;
    }
    this.report();
  }

  snapshot() {
    const r = this.reassembler;
    return {
      state: this.state, error: this.error, warning: this.warning,
      levelDb: this.levelDb ?? -120, quality: this.quality ?? null,
      total: r ? r.total : null, received: r ? r.received : 0, crcErrors: this.crcErrors || 0,
      duplicates: r ? r.duplicates : 0, missing: r && r.endSeen ? r.missing : [],
      listeningFor: this.startedAt ? (performance.now() - this.startedAt) / 1000 : 0,
      events: this.events || [], data: this.data || null,
    };
  }

  report() { this.onUpdate(this.snapshot()); }

  stop() { this.close("stopped"); }

  release() {
    if (this.node) { this.node.port.onmessage = null; this.node.disconnect(); this.node = null; }
    if (this.stream) { this.stream.getTracks().forEach((t) => t.stop()); this.stream = null; } // mic indicator off
    if (this.ctx) { this.ctx.close().catch(() => {}); this.ctx = null; }
    this.wakeLock?.release().catch(() => {});
    this.wakeLock = null;
  }

  close(state, error = null) {
    this.release();
    this.state = state;
    this.error = error;
    this.report();
  }
}

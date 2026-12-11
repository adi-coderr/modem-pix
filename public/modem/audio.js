// Browser audio: speaker output (Transmitter) and microphone input (Receiver).
// Everything runs in the page; no audio or image data ever leaves the device
// except as sound.
//
// Retransmission (docs/PROTOCOL.md, "Retransmission"): the sender plays every DATA
// packet and END, then listens. The receiver answers over sound with ACK (all
// there) or NACK (list of missing packets), and the sender resends only those.
// The transfer id comes from the content, so even a manual "send again" just
// fills the receiver's gaps.
import { makeConfig } from "./config.js";
import { FRAME_LEAD_IN, Modulator, framePlayTime } from "./modem.js";
import { PacketType, encodePacket } from "./packet.js";
import { StreamDecoder } from "./receiver.js";
import { DEFAULT_CHUNK, Reassembler, decodeMissing, packetize, replyPacket, transferIdFor } from "./transport.js";

/** Seconds the receiver waits after END before replying (lets the sender open its microphone). */
export const REPLY_DELAY = 2.5;
/** Seconds the sender listens for a reply before asking again. */
export const LISTEN_WINDOW = 9.0;
/** Seconds the receiver stays reachable after sending ACK, in case the sender missed it. */
export const LINGER = 20.0;
const MAX_ROUNDS = 12;
const RECORDING_SECONDS = 360; // receiver keeps the last 6 minutes for troubleshooting

// Keep the screen on during a transfer: a sleeping phone stops its audio.
async function keepAwake() {
  try { return await navigator.wakeLock?.request("screen"); } catch { return null; }
}

// ============================================================ microphone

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

async function getMicStream() {
  if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
    const err = new Error("insecure");
    err.userMessage = "Browsers only allow the microphone on secure pages. Open SonicShare over https:// " +
      "(or http://localhost when running it locally).";
    throw err;
  }
  try {
    return await navigator.mediaDevices.getUserMedia(MIC_CONSTRAINTS); // ← permission popup
  } catch (err) {
    err.userMessage = micErrorMessage(err);
    throw err;
  }
}

/** Make sure the microphone may be used later, asking now if needed. Resolves true/false. */
async function ensureMicPermission() {
  try {
    const status = await navigator.permissions?.query({ name: "microphone" });
    if (status?.state === "granted") return true;
    if (status?.state === "denied") return false;
  } catch { /* this browser cannot report it: just ask */ }
  try {
    (await getMicStream()).getTracks().forEach((t) => t.stop());
    return true;
  } catch {
    return false;
  }
}

const workletLoaded = new WeakSet();

/** Raw microphone blocks (Float32Array, ~0.1 s) from `stream`, delivered to onBlock. */
async function attachMic(ctx, stream, onBlock, onEnded) {
  if (!workletLoaded.has(ctx)) {
    await ctx.audioWorklet.addModule(new URL("../mic-worklet.js", import.meta.url));
    workletLoaded.add(ctx);
  }
  const source = ctx.createMediaStreamSource(stream);
  const node = new AudioWorkletNode(ctx, "sonicshare-capture", { processorOptions: { blockSize: Math.round(ctx.sampleRate / 10) } });
  const mute = ctx.createGain();
  mute.gain.value = 0; // keep the graph running without playing the mic back
  source.connect(node).connect(mute).connect(ctx.destination);
  node.port.onmessage = (e) => onBlock(e.data);
  const track = stream.getAudioTracks()[0];
  track?.addEventListener("ended", onEnded);
  return {
    close() {
      node.port.onmessage = null;
      track?.removeEventListener("ended", onEnded);
      try { source.disconnect(); node.disconnect(); mute.disconnect(); } catch { /* already gone */ }
      stream.getTracks().forEach((t) => t.stop()); // mic indicator off
    },
  };
}

/** One frame as an AudioBuffer: lead-in silence, the frame, the inter-frame gap. */
function frameBuffer(ctx, mod, cfg, packet) {
  const wave = mod.frameWaveform(encodePacket(packet));
  const lead = Math.round(FRAME_LEAD_IN * ctx.sampleRate), gap = Math.round(cfg.interFrameGap * ctx.sampleRate);
  const buffer = ctx.createBuffer(1, lead + wave.length + gap, ctx.sampleRate);
  buffer.copyToChannel(wave, 0, lead);
  return buffer;
}

// ================================================================ sender

/**
 * Sends a file in rounds: all packets, then only what the receiver reports missing.
 * Frames are generated just before they are needed and scheduled on the audio
 * clock, so long transfers never hold minutes of audio in memory.
 *
 * onUpdate(snapshot): {state, phase, round, elapsed, duration, framesSent, framesTotal,
 *   total, confirmed, receiverMissing, listenLeft, oneWay, note, error}
 * state: "transmitting" | "done" | "cancelled" | "error"
 * phase (while transmitting): "permission" | "sending" | "listening"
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
    this.cfg = makeConfig({ ...this.overrides, sampleRate: this.ctx.sampleRate });
    this.mod = new Modulator(this.cfg);
    const packets = packetize(data, transferIdFor(data), DEFAULT_CHUNK);
    this.end = packets.pop();
    this.data = packets;
    this.transferId = this.end.transferId;
    Object.assign(this, {
      state: "transmitting", phase: "permission", round: 0, unanswered: 0,
      confirmed: false, receiverMissing: null, oneWay: false, note: null,
    });
    // The sender needs the microphone to hear which packets the receiver is missing.
    // Ask before the first sound, so the permission popup can't disturb the transfer.
    this.micReady = ensureMicPermission();
    this.ctx.resume()
      .then(() => this.micReady)
      .then(() => this.sendRound(this.data.map((p) => p.seq)))
      .catch((err) => this.fail(err));
    keepAwake().then((lock) => { this.wakeLock = lock; });
    this.report();
  }

  /** Plays the given DATA packets followed by END. */
  sendRound(seqs) {
    if (this.state !== "transmitting") return;
    this.round++;
    this.phase = "sending";
    this.queue = [...seqs.map((s) => this.data[s]), this.end];
    this.ends = [];
    let t = 0;
    for (const p of this.queue) { t += framePlayTime(this.cfg, p.payload.length); this.ends.push(t); }
    this.duration = t;
    this.next = 0;
    this.t0 = this.ctx.currentTime + 0.25;
    this.nextAt = this.t0;
    clearInterval(this.timer);
    this.tick();
    this.timer = setInterval(() => this.tick(), 200);
  }

  tick() {
    if (this.state !== "transmitting" || this.phase !== "sending") return;
    try {
      // Keep about 3 seconds of audio scheduled ahead of the playhead.
      while (this.next < this.queue.length && this.nextAt < this.ctx.currentTime + 3) {
        const src = this.ctx.createBufferSource();
        src.buffer = frameBuffer(this.ctx, this.mod, this.cfg, this.queue[this.next]);
        src.connect(this.ctx.destination);
        src.start(this.nextAt);
        this.sources.push(src);
        this.nextAt += src.buffer.length / this.ctx.sampleRate;
        this.next++;
      }
      // Wait until the speaker has really finished (output latency) before listening.
      const tail = (this.ctx.outputLatency || this.ctx.baseLatency || 0.05) + 0.15;
      if (this.ctx.currentTime - this.t0 >= this.duration + tail) {
        clearInterval(this.timer);
        this.sources = [];
        this.listen();
      } else this.report();
    } catch (err) {
      this.fail(err);
    }
  }

  get elapsed() {
    if (this.t0 === undefined || this.phase !== "sending") return this.duration || 0;
    return Math.max(0, Math.min(this.duration, this.ctx.currentTime - this.t0));
  }

  /** Listen for the receiver's ACK/NACK. */
  async listen() {
    if (this.state !== "transmitting") return;
    if (!(await this.micReady)) { // microphone refused: one-way mode
      this.oneWay = true;
      this.finish("done", null, "Sent once. The microphone is blocked, so the receiver can't ask for missing packets.");
      return;
    }
    this.phase = "listening";
    this.listenStart = this.ctx.currentTime;
    this.decoder = new StreamDecoder(this.cfg);
    this.report();
    try {
      const stream = await getMicStream();
      if (this.state !== "transmitting") { stream.getTracks().forEach((t) => t.stop()); return; }
      this.mic = await attachMic(this.ctx, stream, (block) => this.hear(block), () => this.stopListening());
    } catch {
      this.oneWay = true;
      this.finish("done", null, "Sent once. Could not open the microphone to hear the receiver's reply.");
      return;
    }
    this.listenStart = this.ctx.currentTime;
    this.timer = setInterval(() => this.checkListenTimeout(), 250);
  }

  hear(block) {
    if (this.state !== "transmitting" || this.phase !== "listening") return;
    for (const ev of this.decoder.feed(block)) {
      if (ev.kind !== "packet" || ev.packet.transferId !== this.transferId) continue;
      const p = ev.packet;
      if (p.type === PacketType.ACK) {
        this.receiverMissing = [];
        this.finish("done", null, null, true);
        return;
      }
      if (p.type === PacketType.NACK) {
        let missing;
        try { missing = decodeMissing(p.payload, this.data.length); } catch { continue; }
        this.receiverMissing = missing;
        this.unanswered = 0;
        this.stopListening();
        if (!missing.length) { this.finish("done", null, null, true); return; }
        if (this.round >= MAX_ROUNDS) {
          this.finish("done", null, `Stopped after ${MAX_ROUNDS} rounds; the receiver is still missing ${missing.length} packet(s). ` +
            "Move the phones closer and press Send again: only the gaps will be sent.");
          return;
        }
        this.sendRound(missing);
        return;
      }
    }
  }

  checkListenTimeout() {
    if (this.state !== "transmitting" || this.phase !== "listening") return;
    const waited = this.ctx.currentTime - this.listenStart;
    // While a reply is being decoded, keep listening until it ends (or clearly failed).
    if (waited < LISTEN_WINDOW || (this.decoder.busy && waited < LISTEN_WINDOW + 40)) { this.report(); return; }
    this.stopListening();
    this.unanswered++;
    if (this.unanswered <= 2 && this.round < MAX_ROUNDS) {
      this.sendRound([]); // just END again: asks the receiver for its status
    } else {
      this.finish("done", null, "No reply heard from the receiver. If it hasn't finished, press Send again: only the gaps will be sent.");
    }
  }

  stopListening() {
    clearInterval(this.timer);
    this.mic?.close();
    this.mic = null;
  }

  report(error = null) {
    const listening = this.state === "transmitting" && this.phase === "listening";
    this.onUpdate({
      state: this.state, phase: this.phase, round: this.round, error, note: this.note,
      elapsed: this.elapsed, duration: this.duration || 0,
      framesTotal: this.queue ? this.queue.length : 0,
      framesSent: this.ends ? this.ends.filter((e) => e <= this.elapsed + 1e-6).length : 0,
      total: this.data.length, confirmed: this.confirmed, oneWay: this.oneWay,
      receiverMissing: this.receiverMissing,
      listenLeft: listening && this.listenStart !== undefined && this.ctx
        ? Math.max(0, LISTEN_WINDOW - (this.ctx.currentTime - this.listenStart)) : 0,
    });
  }

  cancel() { if (this.state === "transmitting") this.finish("cancelled"); }

  fail(err) { this.finish("error", err.message || String(err)); }

  finish(state, error = null, note = null, confirmed = false) {
    clearInterval(this.timer);
    this.stopListening();
    for (const s of this.sources) { try { s.stop(); } catch { /* already stopped */ } }
    this.sources = [];
    Object.assign(this, { state, note, confirmed });
    this.report(error);
    this.ctx.close().catch(() => {});
    this.wakeLock?.release().catch(() => {});
  }
}

// ============================================================== receiver

const RX_ACTIVE = ["listening", "receiving", "complete"];

/**
 * Listens on the microphone, decodes in the page, and answers the sender.
 * onUpdate(state) gets a snapshot; see snapshot() for the fields. The state is
 * "complete" as soon as everything arrived; the microphone stays on (active: true)
 * a little longer so the receiver can confirm to the sender.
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
    const stream = await getMicStream();
    try {
      this.ctx = new AudioContext();
      await this.ctx.resume();
      const fs = this.ctx.sampleRate;
      this.cfg = makeConfig({ ...this.overrides, sampleRate: fs });
      this.mod = new Modulator(this.cfg);
      this.decoder = new StreamDecoder(this.cfg);
      this.reassembler = new Reassembler();
      Object.assign(this, {
        events: [], crcErrors: 0, corrected: 0, quality: null, levelDb: -120, silent: 0, warning: null,
        data: null, doneId: null, startedAt: performance.now(), error: null, muteUntil: 0, replying: null,
        replyTimer: null, lingerUntil: null, completeAt: null, recording: [], recorded: 0,
      });
      this.mic = await attachMic(this.ctx, stream, (block) => this.process(block),
        () => this.close("error", "The microphone was disconnected or its permission was revoked."));
      this.state = "listening";
      keepAwake().then((lock) => { this.wakeLock = lock; });
      this.timer = setInterval(() => this.housekeeping(), 250);
      this.report();
    } catch (err) {
      stream.getTracks().forEach((t) => t.stop());
      this.release();
      err.userMessage = `Could not start listening: ${err.message}`;
      throw err;
    }
  }

  log(time, kind, text) {
    this.events.unshift({ t: time, kind, text });
    if (this.events.length > 60) this.events.pop();
  }

  get now() { return this.decoder.samplesSeen / this.cfg.sampleRate; }

  record(block) {
    const pcm = new Int16Array(block.length);
    for (let i = 0; i < block.length; i++) pcm[i] = Math.max(-32767, Math.min(32767, Math.round(block[i] * 32767)));
    this.recording.push(pcm);
    this.recorded += pcm.length;
    while (this.recorded > RECORDING_SECONDS * this.cfg.sampleRate) this.recorded -= this.recording.shift().length;
  }

  process(block) {
    if (!RX_ACTIVE.includes(this.state) || !this.decoder) return;
    let sum = 0, allZero = true;
    for (const v of block) { sum += v * v; if (v !== 0) allZero = false; }
    this.levelDb = 10 * Math.log10(sum / block.length + 1e-18);
    // A real microphone always hears some noise; exact zeros mean it is muted or blocked.
    this.silent = allZero ? this.silent + block.length : 0;
    this.warning = this.silent > Receiver.SILENCE_WARNING_SECONDS * this.cfg.sampleRate
      ? "The microphone is sending pure silence. Check that the right microphone is selected and not muted."
      : null;
    this.record(block);

    // While we play our own reply, the decoder hears silence instead of ourselves.
    const input = this.ctx.currentTime < this.muteUntil ? new Float32Array(block.length) : block;
    const r = this.reassembler;
    for (const ev of this.decoder.feed(input)) {
      if (ev.kind === "preamble") { this.log(ev.time, "signal", "Signal detected, decoding packet…"); continue; }
      if (ev.kind === "crc_error") { this.crcErrors++; this.log(ev.time, "error", "Packet too damaged to repair; it will be asked for again"); continue; }
      if (ev.kind !== "packet") { this.log(ev.time, "warn", `Not a valid frame (${ev.detail})`); continue; }
      const p = ev.packet;
      if (p.type !== PacketType.DATA && p.type !== PacketType.END) continue; // a reply (our own echo)
      if (this.data && p.transferId !== this.doneId) { // a new file after the last one finished
        Object.assign(this, { data: null, doneId: null, completeAt: null, lingerUntil: null });
      }
      const result = r.add(p);
      this.quality = ev.confidence;
      this.corrected += ev.corrected;
      const fixed = ev.corrected ? `, ${ev.corrected} byte${ev.corrected > 1 ? "s" : ""} repaired` : "";
      if (result === "restarted") this.log(ev.time, "warn", "A different file started; the unfinished one was dropped");
      if (p.type === PacketType.END) {
        const missing = r.missing;
        this.log(ev.time, missing.length ? "warn" : "info",
          missing.length ? `End of round: missing packet(s) ${missing.map((m) => m + 1).join(", ")}` : "End of round");
        this.scheduleReply();
      } else if (result === "new" || result === "restarted") {
        this.log(ev.time, "ok", `Packet ${p.seq + 1} of ${p.total} received (${p.payload.length} B${fixed})`);
      } else if (result === "duplicate") this.log(ev.time, "info", `Packet ${p.seq + 1} received again (duplicate)`);
      else this.log(ev.time, "warn", `Packet ignored (${result})`);
    }
    if (r.complete && !this.data) {
      this.data = r.data();
      this.doneId = r.transferId;
      this.completeAt = this.ctx.currentTime;
      this.log(this.now, "done", `Transfer complete: ${this.data.length} bytes` +
        (this.corrected ? ` (${this.corrected} bytes repaired on the way)` : ""));
    }
    this.state = this.data ? "complete" : this.decoder.busy ? "receiving" : "listening";
    this.report();
  }

  /** Reply to an END after REPLY_DELAY (the sender needs a moment to start listening). */
  scheduleReply() {
    if (this.replyTimer || this.replying) return;
    this.replyTimer = setTimeout(() => { this.replyTimer = null; this.sendReply(); }, REPLY_DELAY * 1000);
  }

  sendReply() {
    if (!this.ctx || !RX_ACTIVE.includes(this.state)) return;
    const r = this.reassembler;
    if (r.total === null) return;
    const packet = replyPacket(r);
    const src = this.ctx.createBufferSource();
    src.buffer = frameBuffer(this.ctx, this.mod, this.cfg, packet);
    src.connect(this.ctx.destination);
    const at = this.ctx.currentTime + 0.05;
    src.start(at);
    this.muteUntil = at + src.buffer.duration + (this.ctx.outputLatency || 0.05) + 0.3;
    this.replying = packet.type === PacketType.ACK ? "ack" : "nack";
    src.onended = () => { this.replying = null; this.report(); };
    if (packet.type === PacketType.ACK) {
      this.lingerUntil = this.ctx.currentTime + src.buffer.duration + LINGER;
      this.log(this.now, "info", "Told the sender everything arrived");
    } else {
      this.log(this.now, "info", `Asked the sender to resend ${r.missing.length} packet(s)`);
    }
    this.report();
  }

  housekeeping() {
    if (!this.ctx || !RX_ACTIVE.includes(this.state)) return;
    const t = this.ctx.currentTime, idle = !this.replyTimer && !this.replying && !this.decoder.busy;
    // Complete but the END was lost: confirm anyway once the sender has gone quiet.
    if (this.data && !this.lingerUntil && idle && t - this.completeAt > 4) this.sendReply();
    else if (this.lingerUntil && t > this.lingerUntil && idle) { this.close("complete"); return; }
    this.report();
  }

  /** WAV file of the last few minutes the microphone heard (for troubleshooting). */
  recordingWav() {
    if (!this.recorded) return null;
    const rate = this.cfg.sampleRate, n = this.recorded;
    const out = new DataView(new ArrayBuffer(44 + 2 * n));
    const text = (o, s) => { for (let i = 0; i < s.length; i++) out.setUint8(o + i, s.charCodeAt(i)); };
    text(0, "RIFF"); out.setUint32(4, 36 + 2 * n, true); text(8, "WAVE"); text(12, "fmt ");
    out.setUint32(16, 16, true); out.setUint16(20, 1, true); out.setUint16(22, 1, true);
    out.setUint32(24, rate, true); out.setUint32(28, rate * 2, true); out.setUint16(32, 2, true); out.setUint16(34, 16, true);
    text(36, "data"); out.setUint32(40, 2 * n, true);
    let pos = 44;
    for (const chunk of this.recording) {
      new Int16Array(out.buffer, pos, chunk.length).set(chunk); // 44 is even, so this is aligned
      pos += 2 * chunk.length;
    }
    return new Blob([out.buffer], { type: "audio/wav" });
  }

  snapshot() {
    const r = this.reassembler;
    return {
      state: this.state, error: this.error, warning: this.warning, replying: this.replying || null,
      active: !!this.mic, levelDb: this.levelDb ?? -120, quality: this.quality ?? null,
      total: r ? r.total : null, received: r ? r.received : 0, crcErrors: this.crcErrors || 0,
      corrected: this.corrected || 0, duplicates: r ? r.duplicates : 0, missing: r && r.endSeen ? r.missing : [],
      listeningFor: this.startedAt ? (performance.now() - this.startedAt) / 1000 : 0,
      events: this.events || [], data: this.data || null, hasRecording: !!this.recorded,
    };
  }

  report() { this.onUpdate(this.snapshot()); }

  stop() { this.close(this.data ? "complete" : "stopped"); }

  release() {
    clearInterval(this.timer);
    clearTimeout(this.replyTimer);
    this.replyTimer = null;
    this.mic?.close();
    this.mic = null;
    if (this.ctx) { this.ctx.close().catch(() => {}); this.ctx = null; }
    this.wakeLock?.release().catch(() => {});
    this.wakeLock = null;
  }

  close(state, error = null) {
    this.release();
    this.state = state;
    this.error = error;
    this.replying = null;
    this.report();
  }
}

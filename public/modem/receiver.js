// Streaming frame decoder: port of receiver_engine.py.
// feed() accepts audio blocks of any size and returns events:
//   {kind: "preamble" | "packet" | "crc_error" | "sync_failed" | "header_error",
//    time, packet?, chirpScore, purity, confidence, detail}
import { BandPass, SampleBuffer } from "./dsp.js";
import { ChirpDetector, Demodulator, symbolsForBytes, symbolsToBytes } from "./modem.js";
import { CRCError, HEADER_SIZE, decodePacket, parseHeader } from "./packet.js";

export class StreamDecoder {
  constructor(cfg) {
    this.cfg = cfg;
    this.detector = new ChirpDetector(cfg);
    this.demod = new Demodulator(cfg);
    const [lo, hi] = cfg.band;
    this.filter = new BandPass(lo - cfg.bandpassMargin, hi + cfg.bandpassMargin, cfg.sampleRate);
    this.buf = new SampleBuffer();
    this.bufStart = 0; // absolute sample index of buf[0]
    this.pending = null;
    this.samplesSeen = 0;
  }

  get busy() { return this.pending !== null; }

  feed(samples) {
    if (!samples.length) return [];
    this.buf.append(this.filter.process(samples));
    this.samplesSeen += samples.length;
    const events = [];
    while (this.step(events)) { /* keep going while progress is made */ }
    return events;
  }

  // -------------------------------------------------------------- internals

  time(abs) { return abs / this.cfg.sampleRate; }

  dropUntil(abs) {
    const cut = Math.floor(abs) - this.bufStart;
    if (cut > 0) { this.buf.dropFront(cut); this.bufStart += cut; }
  }

  abandon(events, kind, detail, extra = {}) {
    const p = this.pending;
    events.push({ kind, time: this.time(p.chirpIndex), chirpScore: p.chirpScore, detail, purity: 0, confidence: 0, ...extra });
    this.dropUntil(p.chirpIndex + this.detector.length); // resume right after this chirp
    this.pending = null;
    return true;
  }

  step(events) {
    return this.pending === null ? this.search() : this.decode(events);
  }

  search() {
    const { detection, resume } = this.detector.find(this.buf.view(), this.cfg.detectionThreshold);
    if (!detection) { this.dropUntil(this.bufStart + resume); return false; }
    this.pending = { chirpIndex: this.bufStart + detection.index, chirpScore: detection.score, acq: null, frameBytes: null, announced: false };
    return true;
  }

  decode(events) {
    const { cfg, demod } = this, p = this.pending, x = this.buf.view(), sps = cfg.samplesPerSymbol;
    if (!p.announced) {
      events.push({ kind: "preamble", time: this.time(p.chirpIndex), chirpScore: p.chirpScore });
      p.announced = true;
    }
    if (!p.acq) {
      const nominal = p.chirpIndex + this.detector.length + cfg.gapSamples - this.bufStart;
      if (x.length < demod.lastSampleNeeded(nominal + 0.25 * sps, demod.preamble.length)) return false;
      const acq = demod.acquire(x, nominal);
      if (!acq) return this.abandon(events, "sync_failed", "sync word not found");
      p.acq = { ...acq, dataStart: acq.dataStart + this.bufStart };
    }
    const acq = p.acq, dataStart = acq.dataStart - this.bufStart;

    if (p.frameBytes === null) {
      const nHdr = symbolsForBytes(HEADER_SIZE, cfg);
      if (x.length < demod.lastSampleNeeded(dataStart, nHdr)) return false;
      const { tones } = Demodulator.decide(demod.energies(x, dataStart, nHdr), acq.gains);
      try {
        p.frameBytes = parseHeader(symbolsToBytes(tones, cfg.bitsPerSymbol)).packetSize;
      } catch (err) {
        return this.abandon(events, "header_error", err.message, { purity: acq.purity });
      }
    }

    const nSym = symbolsForBytes(p.frameBytes, cfg);
    if (x.length < demod.lastSampleNeeded(dataStart, nSym)) return false;
    const { tones, conf } = Demodulator.decide(demod.energies(x, dataStart, nSym), acq.gains);
    const confidence = conf.reduce((a, b) => a + b, 0) / conf.length;
    const common = { purity: acq.purity, confidence, chirpScore: p.chirpScore };
    let packet;
    try {
      packet = decodePacket(symbolsToBytes(tones, cfg.bitsPerSymbol));
    } catch (err) {
      return this.abandon(events, err instanceof CRCError ? "crc_error" : "header_error", err.message, common);
    }
    events.push({ kind: "packet", time: this.time(p.chirpIndex), packet, ...common });
    this.dropUntil(acq.dataStart + nSym * sps);
    this.pending = null;
    return true;
  }
}

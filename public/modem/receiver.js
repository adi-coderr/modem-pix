// Streaming frame decoder: port of receiver_engine.py.
// feed() accepts audio blocks of any size and returns events:
//   {kind: "preamble" | "packet" | "crc_error" | "sync_failed" | "header_error",
//    time, packet?, chirpScore, purity, confidence, corrected, detail}
import { BandPass, SampleBuffer } from "./dsp.js";
import { ChirpDetector, Demodulator, symbolsForBytes, symbolsToBytes } from "./modem.js";
import { CRCError, HEADER_CODED_SIZE, decodeBody, decodeHeader } from "./packet.js";

/** Per-byte reliability: the confidence of the weakest symbol in each byte. */
export function byteReliability(conf, bitsPerSymbol) {
  const per = 8 / bitsPerSymbol, out = new Float64Array(conf.length / per);
  for (let i = 0; i < out.length; i++) {
    let m = Infinity;
    for (let j = 0; j < per; j++) m = Math.min(m, conf[i * per + j]);
    out[i] = m;
  }
  return out;
}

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
    this.pending = { chirpIndex: this.bufStart + detection.index, chirpScore: detection.score, acq: null, header: null, headerFixed: 0, headerConf: null, announced: false };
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

    const k = cfg.bitsPerSymbol, nHdr = symbolsForBytes(HEADER_CODED_SIZE, cfg);
    if (p.header === null) {
      if (x.length < demod.lastSampleNeeded(dataStart, nHdr)) return false;
      const { tones, conf } = Demodulator.decide(demod.energies(x, dataStart, nHdr), acq.gains);
      try {
        const { header, corrected } = decodeHeader(symbolsToBytes(tones, k), byteReliability(conf, k));
        Object.assign(p, { header, headerFixed: corrected, headerConf: conf });
      } catch (err) {
        return this.abandon(events, "header_error", err.message, { purity: acq.purity });
      }
    }

    const nBody = symbolsForBytes(p.header.bodyCodedSize, cfg), bodyStart = dataStart + nHdr * sps;
    if (x.length < demod.lastSampleNeeded(bodyStart, nBody)) return false;
    const { tones, conf } = Demodulator.decide(demod.energies(x, bodyStart, nBody), acq.gains);
    let sum = 0;
    for (const c of p.headerConf) sum += c;
    for (const c of conf) sum += c;
    const confidence = sum / (p.headerConf.length + conf.length);
    const common = { purity: acq.purity, confidence, chirpScore: p.chirpScore };
    let decoded;
    try {
      decoded = decodeBody(p.header, symbolsToBytes(tones, k), byteReliability(conf, k));
    } catch (err) {
      return this.abandon(events, err instanceof CRCError ? "crc_error" : "header_error", err.message, common);
    }
    events.push({ kind: "packet", time: this.time(p.chirpIndex), packet: decoded.packet, corrected: p.headerFixed + decoded.corrected, ...common });
    this.dropUntil(acq.dataStart + (nHdr + nBody) * sps);
    this.pending = null;
    return true;
  }
}

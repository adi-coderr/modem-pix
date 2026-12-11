// M-FSK physical layer: port of sync.py and modem.py. See docs/PROTOCOL.md.
//
// Frame on air: | chirp | gap | training tones | sync word | packet bytes |
import { fft, hann, nextPow2, tukey } from "./dsp.js";
import { HEADER_CODED_SIZE, bodyCodedSize } from "./packet.js";
import { DEFAULT_CHUNK } from "./transport.js";

// ------------------------------------------------------------- bits <-> tones

function grayDecode(g) {
  let t = g;
  for (let s = g >> 1; s; s >>= 1) t ^= s;
  return t;
}

/** Bytes -> tone indices. Tone t carries value gray(t) = t ^ (t >> 1). */
export function bytesToSymbols(bytes, k) {
  const out = new Int32Array((bytes.length * 8) / k);
  let n = 0;
  for (const byte of bytes) {
    for (let shift = 8 - k; shift >= 0; shift -= k) out[n++] = grayDecode((byte >> shift) & ((1 << k) - 1));
  }
  return out;
}

/** Tone indices -> bytes (inverse of bytesToSymbols). */
export function symbolsToBytes(tones, k) {
  const out = new Uint8Array((tones.length * k) / 8);
  const perByte = 8 / k;
  for (let i = 0; i < out.length; i++) {
    let byte = 0;
    for (let j = 0; j < perByte; j++) {
      const t = tones[i * perByte + j];
      byte = (byte << k) | (t ^ (t >> 1));
    }
    out[i] = byte;
  }
  return out;
}

export function trainingSymbols(cfg) {
  const out = [];
  for (let r = 0; r < cfg.trainingRepeats; r++) for (let t = 0; t < cfg.numTones; t++) out.push(t);
  return Int32Array.from(out);
}

export function preambleSymbols(cfg) {
  const word = new Uint8Array(cfg.syncBits / 8);
  for (let i = 0; i < word.length; i++) word[i] = (cfg.syncWord >> (8 * (word.length - 1 - i))) & 0xff;
  const sync = bytesToSymbols(word, cfg.bitsPerSymbol);
  const train = trainingSymbols(cfg);
  const out = new Int32Array(train.length + sync.length);
  out.set(train); out.set(sync, train.length);
  return out;
}

export const symbolsForBytes = (n, cfg) => (n * 8) / cfg.bitsPerSymbol;

// ------------------------------------------------------------------ chirp

function chirpPhase(cfg, n) {
  const rate = (cfg.chirpFEnd - cfg.chirpFStart) / cfg.chirpDuration;
  const t = n / cfg.sampleRate;
  return 2 * Math.PI * (cfg.chirpFStart * t + 0.5 * rate * t * t);
}

export function makeChirp(cfg) {
  const taper = tukey(cfg.chirpSamples, 0.1);
  const out = new Float64Array(cfg.chirpSamples);
  for (let n = 0; n < out.length; n++) out[n] = taper[n] * Math.sin(chirpPhase(cfg, n));
  return out;
}

const MIN_RMS = 3e-5; // about -90 dBFS

/** Normalised matched filter for the chirp (see sync.py for the reasoning). */
export class ChirpDetector {
  constructor(cfg) {
    this.cfg = cfg;
    this.length = cfg.chirpSamples;
    const taper = tukey(this.length, 0.1);
    this.tRe = new Float64Array(this.length);
    this.tIm = new Float64Array(this.length);
    let norm = 0;
    for (let n = 0; n < this.length; n++) {
      const ph = chirpPhase(cfg, n);
      this.tRe[n] = taper[n] * Math.cos(ph);
      this.tIm[n] = taper[n] * Math.sin(ph);
      norm += taper[n] * taper[n];
    }
    this.templateNorm = Math.sqrt(norm);
    this.peakSearch = Math.round(0.010 * cfg.sampleRate);
    this.spectra = new Map(); // FFT size -> template spectrum
  }

  templateSpectrum(size) {
    let s = this.spectra.get(size);
    if (!s) {
      const re = new Float64Array(size), im = new Float64Array(size);
      re.set(this.tRe); im.set(this.tIm);
      fft(re, im);
      s = { re, im };
      this.spectra.set(size, s);
    }
    return s;
  }

  /** Normalised correlation for every start position 0 .. x.length - length. */
  correlate(x) {
    const N = this.length;
    if (x.length < N) return new Float64Array(0);
    const size = nextPow2(x.length + N - 1);
    const re = new Float64Array(size), im = new Float64Array(size);
    re.set(x);
    fft(re, im);
    const T = this.templateSpectrum(size);
    for (let i = 0; i < size; i++) { // X * conj(T)
      const a = re[i], b = im[i], c = T.re[i], d = -T.im[i];
      re[i] = a * c - b * d; im[i] = a * d + b * c;
    }
    fft(re, im, true);
    const count = x.length - N + 1;
    const out = new Float64Array(count);
    const floor = N * MIN_RMS * MIN_RMS;
    let energy = 0;
    for (let i = 0; i < N; i++) energy += x[i] * x[i];
    for (let i = 0; i < count; i++) {
      if (i > 0) energy += x[i + N - 1] * x[i + N - 1] - x[i - 1] * x[i - 1];
      const mag = Math.hypot(re[i], im[i]) / size;
      out[i] = (Math.SQRT2 * mag) / (Math.sqrt(Math.max(energy, floor)) * this.templateNorm + 1e-12);
    }
    return out;
  }

  /** Returns {detection: {index, score} | null, resume}. Samples before resume can be dropped. */
  find(x, threshold) {
    const ncc = this.correlate(x);
    if (!ncc.length) return { detection: null, resume: 0 };
    let first = -1;
    for (let i = 0; i < ncc.length; i++) if (ncc[i] >= threshold) { first = i; break; }
    if (first < 0) return { detection: null, resume: ncc.length };
    const end = first + this.peakSearch;
    if (end > ncc.length) return { detection: null, resume: first };
    let peak = first;
    for (let i = first; i < end; i++) if (ncc[i] > ncc[peak]) peak = i;
    return { detection: { index: peak, score: ncc[peak] }, resume: peak };
  }
}

// -------------------------------------------------------------- modulator

export class Modulator {
  constructor(cfg) {
    this.cfg = cfg;
    this.chirp = makeChirp(cfg);
  }

  /** Continuous-phase FSK for a sequence of tone indices. */
  tonesWaveform(symbols) {
    const cfg = this.cfg, sps = cfg.samplesPerSymbol;
    const total = Math.round(symbols.length * sps);
    const wave = new Float64Array(total);
    let phase = 0, pos = 0;
    for (let i = 0; i < symbols.length; i++) {
      const end = Math.round((i + 1) * sps);
      const inc = (2 * Math.PI * cfg.tones[symbols[i]]) / cfg.sampleRate;
      for (; pos < end; pos++) { phase += inc; wave[pos] = Math.sin(phase); }
    }
    const ramp = Math.min(Math.floor(0.003 * cfg.sampleRate), Math.floor(total / 2));
    for (let i = 0; i < ramp; i++) {
      const f = 0.5 - 0.5 * Math.cos((Math.PI * i) / (ramp - 1));
      wave[i] *= f;
      wave[total - 1 - i] *= f;
    }
    return wave;
  }

  /** Audio for one frame (chirp + gap + training + sync + packet bytes). */
  frameWaveform(frameBytes) {
    const cfg = this.cfg;
    const pre = preambleSymbols(cfg);
    const data = bytesToSymbols(frameBytes, cfg.bitsPerSymbol);
    const symbols = new Int32Array(pre.length + data.length);
    symbols.set(pre); symbols.set(data, pre.length);
    const tones = this.tonesWaveform(symbols);
    const out = new Float32Array(this.chirp.length + cfg.gapSamples + tones.length);
    for (let i = 0; i < this.chirp.length; i++) out[i] = cfg.amplitude * this.chirp[i];
    const off = this.chirp.length + cfg.gapSamples;
    for (let i = 0; i < tones.length; i++) out[off + i] = cfg.amplitude * tones[i];
    return out;
  }
}

/** Seconds of audio frameWaveform produces for a frame of frameBytes bytes. */
export function frameDuration(cfg, frameBytes) {
  const nSym = preambleSymbols(cfg).length + symbolsForBytes(frameBytes, cfg);
  return (cfg.chirpSamples + cfg.gapSamples + Math.round(nSym * cfg.samplesPerSymbol)) / cfg.sampleRate;
}

export const FRAME_LEAD_IN = 0.10; // silence before each frame

/** Seconds one frame occupies in the sender's schedule (lead-in + frame + gap). */
export function framePlayTime(cfg, payloadLen) {
  return FRAME_LEAD_IN + frameDuration(cfg, HEADER_CODED_SIZE + bodyCodedSize(payloadLen)) + cfg.interFrameGap;
}

/** Seconds the sender plays for nbytes of data, first round (same packetization as packetize()). */
export function estimateAirtime(cfg, nbytes, chunk = DEFAULT_CHUNK) {
  const full = Math.floor(nbytes / chunk), rest = nbytes % chunk;
  const payloads = Array(full).fill(chunk);
  if (rest || !full) payloads.push(rest);
  return [...payloads, 0].reduce((s, p) => s + framePlayTime(cfg, p), 0);
}

// ------------------------------------------------------------ demodulator

export class Demodulator {
  constructor(cfg) {
    this.cfg = cfg;
    const sps = cfg.samplesPerSymbol;
    this.offset = Math.round(cfg.windowStart * sps);
    this.len = Math.round((cfg.windowEnd - cfg.windowStart) * sps);
    const w = hann(this.len);
    this.cos = cfg.tones.map((f) => Float64Array.from(w, (v, n) => v * Math.cos((2 * Math.PI * f * n) / cfg.sampleRate)));
    this.sin = cfg.tones.map((f) => Float64Array.from(w, (v, n) => v * Math.sin((2 * Math.PI * f * n) / cfg.sampleRate)));
    this.preamble = preambleSymbols(cfg);
    this.nTrain = trainingSymbols(cfg).length;
  }

  lastSampleNeeded(start, nSymbols) {
    return Math.round(start + (nSymbols - 1) * this.cfg.samplesPerSymbol) + this.offset + this.len;
  }

  /** Tone energies: array of nSymbols Float64Array(numTones), or null if outside x. */
  energies(x, start, nSymbols) {
    const M = this.cfg.numTones, sps = this.cfg.samplesPerSymbol, L = this.len;
    const first = Math.round(start) + this.offset;
    if (nSymbols && (first < 0 || this.lastSampleNeeded(start, nSymbols) > x.length)) return null;
    const out = new Array(nSymbols);
    for (let i = 0; i < nSymbols; i++) {
      const s0 = Math.round(start + i * sps) + this.offset;
      const e = new Float64Array(M);
      for (let k = 0; k < M; k++) {
        const c = this.cos[k], s = this.sin[k];
        let re = 0, im = 0;
        for (let n = 0; n < L; n++) { const v = x[s0 + n]; re += v * c[n]; im += v * s[n]; }
        e[k] = re * re + im * im;
      }
      out[i] = e;
    }
    return out;
  }

  /** Strongest gain-normalised tone per symbol, plus confidence 0..1. */
  static decide(energies, gains) {
    const tones = new Int32Array(energies.length), conf = new Float64Array(energies.length);
    energies.forEach((e, i) => {
      let best = -1, b1 = -Infinity, b2 = -Infinity;
      for (let k = 0; k < e.length; k++) {
        const v = e[k] / gains[k];
        if (v > b1) { b2 = b1; b1 = v; best = k; } else if (v > b2) b2 = v;
      }
      tones[i] = best;
      conf[i] = (b1 - b2) / (b1 + b2 + 1e-30);
    });
    return { tones, conf };
  }

  /** Fine timing + per-tone gains + sync word check around nominalStart. */
  acquire(x, nominalStart) {
    const cfg = this.cfg, sps = cfg.samplesPerSymbol, pre = this.preamble, nPre = pre.length;
    let best = null;
    for (let off = -0.25 * sps; off <= 0.25 * sps + 1e-9; off += sps / 32) {
      const start = nominalStart + off;
      const energy = this.energies(x, start, nPre);
      if (!energy) continue;
      const gains = new Float64Array(cfg.numTones);
      const counts = new Float64Array(cfg.numTones);
      for (let i = 0; i < this.nTrain; i++) { gains[pre[i]] += energy[i][pre[i]]; counts[pre[i]]++; }
      for (let k = 0; k < cfg.numTones; k++) gains[k] = Math.max(gains[k] / counts[k], 1e-20);
      let purity = 0;
      for (let i = 0; i < nPre; i++) {
        let sum = 0;
        for (let k = 0; k < cfg.numTones; k++) sum += energy[i][k] / gains[k];
        purity += energy[i][pre[i]] / gains[pre[i]] / (sum + 1e-30);
      }
      purity /= nPre;
      const { tones } = Demodulator.decide(energy.slice(this.nTrain), gains);
      const word = symbolsToBytes(tones, cfg.bitsPerSymbol);
      let rx = 0;
      for (const b of word) rx = (rx << 8) | b;
      let errors = 0;
      for (let v = (rx ^ cfg.syncWord) >>> 0; v; v &= v - 1) errors++;
      if (errors > cfg.maxSyncErrors) continue;
      if (!best || purity > best.purity) best = { start, dataStart: start + nPre * sps, gains, purity, syncErrors: errors };
    }
    return best;
  }
}

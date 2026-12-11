// Modem configuration: JavaScript port of prototype/sonicshare/config.py.
// Both devices must use the same values (except sampleRate, which is local:
// all timing is defined in seconds).

export class ConfigError extends Error {}

export const DEFAULTS = Object.freeze({
  sampleRate: 48000,
  amplitude: 0.8,
  tones: [1000, 2000],      // tones[i] carries symbol value i (after Gray coding)
  symbolDuration: 0.020,    // 50 baud
  windowStart: 0.20,        // part of each symbol the detector analyses
  windowEnd: 0.95,
  chirpFStart: 800,
  chirpFEnd: 3200,
  chirpDuration: 0.120,
  postChirpGap: 0.030,
  trainingRepeats: 4,
  syncWord: 0x2dd4,
  syncBits: 16,
  interFrameGap: 0.25,
  detectionThreshold: 0.30,
  maxSyncErrors: 1,
  bandpassMargin: 300,
});

export function makeConfig(overrides = {}) {
  const c = { ...DEFAULTS, ...overrides };
  c.tones = [...c.tones];
  c.numTones = c.tones.length;
  c.bitsPerSymbol = Math.log2(c.numTones);
  c.baud = 1 / c.symbolDuration;
  c.rawBitRate = c.baud * c.bitsPerSymbol;
  c.samplesPerSymbol = c.symbolDuration * c.sampleRate;
  c.chirpSamples = Math.round(c.chirpDuration * c.sampleRate);
  c.gapSamples = Math.round(c.postChirpGap * c.sampleRate);
  const lo = Math.min(...c.tones, c.chirpFStart, c.chirpFEnd);
  const hi = Math.max(...c.tones, c.chirpFStart, c.chirpFEnd);
  c.band = [lo, hi];
  validate(c);
  return Object.freeze(c);
}

function validate(c) {
  if (![2, 4, 16].includes(c.numTones)) throw new ConfigError("number of tones must be 2, 4 or 16");
  if (new Set(c.tones).size !== c.numTones) throw new ConfigError("tones must be distinct");
  if (!(c.amplitude > 0 && c.amplitude <= 1)) throw new ConfigError("amplitude must be in (0, 1]");
  if (!(c.symbolDuration > 0)) throw new ConfigError("symbolDuration must be positive");
  if (!(c.windowStart >= 0 && c.windowStart < c.windowEnd && c.windowEnd <= 1)) {
    throw new ConfigError("need 0 <= windowStart < windowEnd <= 1");
  }
  const nyquist = c.sampleRate / 2;
  const [lo, hi] = c.band;
  if (lo - c.bandpassMargin <= 0 || hi + c.bandpassMargin >= nyquist * 0.95) {
    throw new ConfigError(`band ${lo}-${hi} Hz does not fit sample rate ${c.sampleRate}`);
  }
  const analysis = (c.windowEnd - c.windowStart) * c.symbolDuration;
  let spacing = Infinity;
  for (let i = 0; i < c.tones.length; i++) {
    for (let j = i + 1; j < c.tones.length; j++) spacing = Math.min(spacing, Math.abs(c.tones[i] - c.tones[j]));
  }
  if (spacing < 2 / analysis) throw new ConfigError(`tone spacing ${spacing} Hz too small for the analysis window`);
  if (c.syncBits % c.bitsPerSymbol || c.syncWord >> c.syncBits) throw new ConfigError("sync word does not fit");
  if (c.trainingRepeats < 1) throw new ConfigError("trainingRepeats must be >= 1");
}

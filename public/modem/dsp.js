// Small DSP toolkit replacing what NumPy/SciPy provide in the Python prototype.

// ------------------------------------------------------------------- FFT

const twiddleCache = new Map();

function twiddles(n) {
  let t = twiddleCache.get(n);
  if (!t) {
    const cos = new Float64Array(n / 2), sin = new Float64Array(n / 2);
    for (let i = 0; i < n / 2; i++) { cos[i] = Math.cos((2 * Math.PI * i) / n); sin[i] = Math.sin((2 * Math.PI * i) / n); }
    t = { cos, sin };
    twiddleCache.set(n, t);
  }
  return t;
}

/** In-place iterative radix-2 FFT. n = re.length must be a power of two. inverse => unscaled IFFT * n. */
export function fft(re, im, inverse = false) {
  const n = re.length;
  for (let i = 1, j = 0; i < n; i++) { // bit-reversal permutation
    let bit = n >> 1;
    for (; j & bit; bit >>= 1) j ^= bit;
    j ^= bit;
    if (i < j) { [re[i], re[j]] = [re[j], re[i]]; [im[i], im[j]] = [im[j], im[i]]; }
  }
  const { cos, sin } = twiddles(n);
  const sign = inverse ? 1 : -1;
  for (let size = 2; size <= n; size <<= 1) {
    const half = size >> 1, step = n / size;
    for (let start = 0; start < n; start += size) {
      for (let k = 0; k < half; k++) {
        const wr = cos[k * step], wi = sign * sin[k * step];
        const a = start + k, b = a + half;
        const xr = re[b] * wr - im[b] * wi, xi = re[b] * wi + im[b] * wr;
        re[b] = re[a] - xr; im[b] = im[a] - xi;
        re[a] += xr; im[a] += xi;
      }
    }
  }
}

export function nextPow2(n) {
  let p = 1;
  while (p < n) p <<= 1;
  return p;
}

// ---------------------------------------------------------------- windows

/** Periodic Hann window (scipy.signal.windows.hann(n, sym=False)). */
export function hann(n) {
  const w = new Float64Array(n);
  for (let i = 0; i < n; i++) w[i] = 0.5 - 0.5 * Math.cos((2 * Math.PI * i) / n);
  return w;
}

/** Tukey window, identical to scipy.signal.windows.tukey(m, alpha) (symmetric). */
export function tukey(m, alpha) {
  const w = new Float64Array(m).fill(1);
  const width = Math.floor((alpha * (m - 1)) / 2);
  for (let n = 0; n <= width; n++) {
    w[n] = 0.5 * (1 + Math.cos(Math.PI * (-1 + (2 * n) / alpha / (m - 1))));
  }
  for (let n = m - width - 1; n < m; n++) {
    w[n] = 0.5 * (1 + Math.cos(Math.PI * (-2 / alpha + 1 + (2 * n) / alpha / (m - 1))));
  }
  return w;
}

// ---------------------------------------------------------------- filters

/** One RBJ biquad section, transposed direct form II, keeps state between calls. */
class Biquad {
  constructor(type, freq, q, fs) {
    const w0 = (2 * Math.PI * freq) / fs, cw = Math.cos(w0), alpha = Math.sin(w0) / (2 * q);
    const a0 = 1 + alpha;
    const b = type === "lowpass" ? [(1 - cw) / 2, 1 - cw, (1 - cw) / 2] : [(1 + cw) / 2, -(1 + cw), (1 + cw) / 2];
    this.b0 = b[0] / a0; this.b1 = b[1] / a0; this.b2 = b[2] / a0;
    this.a1 = (-2 * cw) / a0; this.a2 = (1 - alpha) / a0;
    this.z1 = 0; this.z2 = 0;
  }

  process(x) {
    const { b0, b1, b2, a1, a2 } = this;
    let { z1, z2 } = this;
    for (let i = 0; i < x.length; i++) {
      const v = x[i], y = b0 * v + z1;
      z1 = b1 * v - a1 * y + z2;
      z2 = b2 * v - a2 * y;
      x[i] = y;
    }
    this.z1 = z1; this.z2 = z2;
  }
}

// Q factors of the two sections of a 4th-order Butterworth filter.
const BUTTER4_Q = [1 / (2 * Math.cos(Math.PI / 8)), 1 / (2 * Math.cos((3 * Math.PI) / 8))];

/** Streaming band-pass: 4th-order Butterworth high-pass + 4th-order low-pass. */
export class BandPass {
  constructor(lo, hi, fs) {
    this.sections = [
      ...BUTTER4_Q.map((q) => new Biquad("highpass", lo, q, fs)),
      ...BUTTER4_Q.map((q) => new Biquad("lowpass", hi, q, fs)),
    ];
  }

  /** Filters a copy of x (Float64Array) and returns it. */
  process(x) {
    const y = Float64Array.from(x);
    for (const s of this.sections) s.process(y);
    return y;
  }
}

/** Growable Float64 buffer with cheap append and drop-from-front. */
export class SampleBuffer {
  constructor(capacity = 1 << 16) {
    this.data = new Float64Array(capacity);
    this.length = 0;
  }

  append(x) {
    if (this.length + x.length > this.data.length) {
      const bigger = new Float64Array(nextPow2(this.length + x.length) * 2);
      bigger.set(this.data.subarray(0, this.length));
      this.data = bigger;
    }
    this.data.set(x, this.length);
    this.length += x.length;
  }

  dropFront(n) {
    n = Math.min(Math.max(0, Math.floor(n)), this.length);
    if (!n) return;
    this.data.copyWithin(0, n, this.length);
    this.length -= n;
  }

  view() {
    return this.data.subarray(0, this.length);
  }
}

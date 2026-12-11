// Reed-Solomon forward error correction over GF(256): byte-exact port of fec.py.
// Primitive polynomial 0x11D, generator 2, first consecutive root 2^0, systematic
// codewords (message then parity), at most 255 bytes.
//
// nsym parity bytes repair up to nsym/2 unknown bad bytes, or nsym bytes already
// suspected ("erasures"), or a mix with 2*errors + erasures <= nsym.

export const MAX_CODEWORD = 255;
export class FECError extends Error {}

const EXP = new Uint8Array(512), LOG = new Uint8Array(256);
{
  let x = 1;
  for (let i = 0; i < 255; i++) {
    EXP[i] = x; LOG[x] = i;
    x <<= 1;
    if (x & 0x100) x ^= 0x11d;
  }
  for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
}

const mul = (a, b) => (a === 0 || b === 0 ? 0 : EXP[LOG[a] + LOG[b]]);
const div = (a, b) => (a === 0 ? 0 : EXP[(LOG[a] + 255 - LOG[b]) % 255]);
const pow2 = (n) => EXP[((n % 255) + 255) % 255];

const polyScale = (p, x) => p.map((c) => mul(c, x));
function polyAdd(p, q) {
  const r = new Array(Math.max(p.length, q.length)).fill(0);
  for (let i = 0; i < p.length; i++) r[i + r.length - p.length] = p[i];
  for (let i = 0; i < q.length; i++) r[i + r.length - q.length] ^= q[i];
  return r;
}
function polyMul(p, q) {
  const r = new Array(p.length + q.length - 1).fill(0);
  for (let j = 0; j < q.length; j++) {
    if (!q[j]) continue;
    for (let i = 0; i < p.length; i++) r[i + j] ^= mul(p[i], q[j]);
  }
  return r;
}
function polyEval(p, x) {
  let y = p[0];
  for (let i = 1; i < p.length; i++) y = mul(y, x) ^ p[i];
  return y;
}

const GENERATORS = new Map();
function generator(nsym) {
  if (!GENERATORS.has(nsym)) {
    let g = [1];
    for (let i = 0; i < nsym; i++) g = polyMul(g, [1, pow2(i)]);
    GENERATORS.set(nsym, g);
  }
  return GENERATORS.get(nsym);
}

/** message (Uint8Array) -> message followed by nsym parity bytes. */
export function rsEncode(message, nsym) {
  if (nsym < 2 || message.length + nsym > MAX_CODEWORD) throw new RangeError(`codeword of ${message.length}+${nsym} bytes is not allowed`);
  const gen = generator(nsym);
  const out = new Uint8Array(message.length + nsym);
  out.set(message);
  for (let i = 0; i < message.length; i++) {
    const coef = out[i];
    if (coef) for (let j = 1; j < gen.length; j++) out[i + j] ^= mul(gen[j], coef);
  }
  out.set(message); // the division above overwrote the message part; restore it
  return out;
}

const syndromes = (msg, nsym) => Array.from({ length: nsym }, (_, i) => polyEval(msg, pow2(i)));

function forneySyndromes(synd, erasures, n) {
  const f = synd.slice();
  for (const p of erasures) {
    const x = pow2(n - 1 - p);
    for (let j = 0; j < f.length - 1; j++) f[j] = mul(f[j], x) ^ f[j + 1];
  }
  return f;
}

function errorLocator(synd, nsym, eraseCount) {
  let errLoc = [1], oldLoc = [1];
  for (let i = 0; i < nsym - eraseCount; i++) {
    let delta = synd[i];
    for (let j = 1; j < errLoc.length; j++) delta ^= mul(errLoc[errLoc.length - 1 - j], synd[i - j]);
    oldLoc = [...oldLoc, 0];
    if (delta) {
      if (oldLoc.length > errLoc.length) {
        const newLoc = polyScale(oldLoc, delta);
        oldLoc = polyScale(errLoc, div(1, delta));
        errLoc = newLoc;
      }
      errLoc = polyAdd(errLoc, polyScale(oldLoc, delta));
    }
  }
  while (errLoc.length && errLoc[0] === 0) errLoc = errLoc.slice(1);
  if ((errLoc.length - 1) * 2 + eraseCount > nsym) throw new FECError("too many errors");
  return errLoc;
}

function findErrors(errLoc, n) {
  const rev = errLoc.slice().reverse(), pos = [];
  for (let i = 0; i < n; i++) if (polyEval(rev, pow2(i)) === 0) pos.push(n - 1 - i);
  if (pos.length !== errLoc.length - 1) throw new FECError("error locator does not match the codeword");
  return pos;
}

function correctErrata(msg, synd, positions) {
  const n = msg.length, coefPos = positions.map((p) => n - 1 - p);
  let loc = [1];
  for (const c of coefPos) loc = polyMul(loc, [pow2(c), 1]);
  const prod = polyMul(synd.slice().reverse(), loc);
  const evaluator = prod.slice(prod.length - (loc.length - 1));
  const xs = coefPos.map(pow2), out = msg.slice();
  xs.forEach((xi, i) => {
    const xiInv = div(1, xi);
    let denom = 1;
    xs.forEach((xj, j) => { if (j !== i) denom = mul(denom, 1 ^ mul(xiInv, xj)); });
    if (denom === 0) throw new FECError("could not compute error value");
    out[positions[i]] ^= div(polyEval(evaluator, xiInv), denom);
  });
  return out;
}

/** Repair a codeword. Returns {message, corrected}; throws FECError if impossible. */
export function rsCorrect(codeword, nsym, erasures = []) {
  const msg = Array.from(codeword), n = msg.length;
  const er = [...new Set(erasures)].sort((a, b) => a - b);
  if (er.length > nsym) throw new FECError("too many erasures");
  const synd = syndromes(msg, nsym);
  if (synd.every((s) => s === 0)) return { message: Uint8Array.from(msg.slice(0, n - nsym)), corrected: 0 };
  const errLoc = errorLocator(forneySyndromes(synd, er, n), nsym, er.length);
  const errors = findErrors(errLoc, n);
  const fixed = correctErrata(msg, synd, [...er, ...errors.filter((p) => !er.includes(p))]);
  if (syndromes(fixed, nsym).some((s) => s !== 0)) throw new FECError("correction failed");
  let corrected = 0;
  for (let i = 0; i < n; i++) if (fixed[i] !== msg[i]) corrected++;
  return { message: Uint8Array.from(fixed.slice(0, n - nsym)), corrected };
}

/**
 * Repair using per-byte reliability (higher = more trustworthy): errors-only first,
 * then with the 2, 4, ... least reliable bytes erased. check(message) (e.g. a CRC
 * test) must accept the result. Same algorithm as fec.decode in Python.
 */
export function rsDecode(codeword, nsym, reliability = null, check = null) {
  const attempts = [[]];
  if (reliability) {
    const order = Array.from(codeword, (_, i) => i).sort((a, b) => reliability[a] - reliability[b] || a - b);
    for (let k = 2; k <= nsym; k += 2) attempts.push(order.slice(0, k));
  }
  for (const erasures of attempts) {
    let result;
    try { result = rsCorrect(codeword, nsym, erasures); } catch (err) {
      if (err instanceof FECError) continue;
      throw err;
    }
    if (!check || check(result.message)) return result;
  }
  throw new FECError("uncorrectable");
}

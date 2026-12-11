// Unit and end-to-end tests for the browser modem (run: node --test tests-js/).
import assert from "node:assert/strict";
import test from "node:test";

import { makeConfig, ConfigError } from "../public/modem/config.js";
import { Modulator, bytesToSymbols, symbolsToBytes, estimateAirtime, FRAME_LEAD_IN, ChirpDetector, makeChirp } from "../public/modem/modem.js";
import { crc16, encodePacket, decodePacket, CRCError, PacketError, PacketType } from "../public/modem/packet.js";
import { packetize, Reassembler } from "../public/modem/transport.js";
import { StreamDecoder } from "../public/modem/receiver.js";

const enc = (s) => new TextEncoder().encode(s);

function rng(seed) { // deterministic Gaussian noise (mulberry32 + Box-Muller)
  let a = seed >>> 0;
  const u = () => { a = (a + 0x6d2b79f5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  return () => Math.sqrt(-2 * Math.log(u() + 1e-12)) * Math.cos(2 * Math.PI * u());
}

function transmit(cfg, data, chunk = 64) {
  const mod = new Modulator(cfg);
  const frames = packetize(data, 0x1234, chunk).map(encodePacket);
  const parts = [new Float32Array(Math.round(0.3 * cfg.sampleRate))];
  for (const f of frames) parts.push(mod.frameWaveform(f), new Float32Array(Math.round(cfg.interFrameGap * cfg.sampleRate)));
  const total = parts.reduce((n, p) => n + p.length, 0);
  const out = new Float64Array(total);
  let pos = 0;
  for (const p of parts) { out.set(p, pos); pos += p.length; }
  return out;
}

function room(x, fs, { snrDb = 10, gain = 0.3, seed = 1 } = {}) {
  // echoes + attenuation + white noise
  const y = new Float64Array(x.length + fs);
  const taps = [[0, 1], [0.004, 0.5], [0.013, 0.3], [0.031, 0.15]];
  for (const [d, a] of taps) { const k = Math.round(d * fs); for (let i = 0; i < x.length; i++) y[i + k + fs / 2] += gain * a * x[i]; }
  let p = 0, n = 0;
  for (const v of y) if (Math.abs(v) > 1e-6) { p += v * v; n++; }
  const sigma = Math.sqrt(p / n / 10 ** (snrDb / 10)), g = rng(seed);
  for (let i = 0; i < y.length; i++) y[i] += sigma * g();
  return y;
}

function receive(cfg, audio, block = 4800) {
  const dec = new StreamDecoder(cfg), r = new Reassembler(), events = [];
  for (let i = 0; i < audio.length; i += block) {
    for (const ev of dec.feed(audio.subarray(i, i + block))) { events.push(ev); if (ev.kind === "packet") r.add(ev.packet); }
  }
  return { r, events };
}

test("CRC-16/CCITT-FALSE check value", () => assert.equal(crc16(enc("123456789")), 0x29b1));

test("packet roundtrip and corruption detection", () => {
  const p = { type: PacketType.DATA, transferId: 0xbeef, seq: 7, total: 12, payload: enc("hello world") };
  const raw = encodePacket(p);
  assert.deepEqual(decodePacket(raw), p);
  raw[10] ^= 1;
  assert.throws(() => decodePacket(raw), CRCError);
  assert.throws(() => encodePacket({ ...p, payload: new Uint8Array(256) }), PacketError);
});

test("bits <-> tones roundtrip, Gray neighbours differ by one bit", () => {
  const data = Uint8Array.from({ length: 100 }, (_, i) => (i * 37) & 255);
  for (const k of [1, 2, 4]) assert.deepEqual(symbolsToBytes(bytesToSymbols(data, k), k), data);
  const valueOfTone = {};
  for (let v = 0; v < 16; v++) valueOfTone[bytesToSymbols(Uint8Array.of(v << 4), 4)[0]] = v;
  for (let t = 0; t < 15; t++) {
    const x = valueOfTone[t] ^ valueOfTone[t + 1];
    assert.equal(x & (x - 1), 0, `tones ${t},${t + 1}`);
  }
});

test("config validation", () => {
  assert.throws(() => makeConfig({ tones: [1000, 2000, 3000] }), ConfigError);
  assert.throws(() => makeConfig({ tones: [1000, 1050] }), ConfigError);
  makeConfig({ tones: [1000, 1400, 1800, 2200] });
});

test("air-time estimate matches generated audio", () => {
  const cfg = makeConfig();
  for (const n of [1, 64, 100, 300]) {
    const mod = new Modulator(cfg);
    const frames = packetize(new Uint8Array(n), 1, 64).map(encodePacket);
    const seconds = frames.reduce((s, f) => s + FRAME_LEAD_IN + mod.frameWaveform(f).length / cfg.sampleRate + cfg.interFrameGap, 0);
    assert.ok(Math.abs(estimateAirtime(cfg, n) - seconds) < 0.01);
  }
});

test("chirp detector finds the chirp and rejects noise", () => {
  const cfg = makeConfig(), det = new ChirpDetector(cfg), g = rng(3);
  const noise = Float64Array.from({ length: cfg.sampleRate }, () => 0.01 * g());
  const x = Float64Array.from(noise);
  const chirp = makeChirp(cfg);
  for (let i = 0; i < chirp.length; i++) x[12345 + i] += 0.05 * chirp[i];
  const { detection } = det.find(x, cfg.detectionThreshold);
  assert.ok(detection && Math.abs(detection.index - 12345) <= 2);
  assert.equal(det.find(noise, cfg.detectionThreshold).detection, null);
});

test("end to end: clean, multi-packet", () => {
  const cfg = makeConfig(), data = Uint8Array.from({ length: 150 }, (_, i) => (i * 7 + 3) & 255);
  const { r, events } = receive(cfg, transmit(cfg, data));
  assert.ok(r.complete);
  assert.deepEqual(r.data(), data);
  assert.equal(events.filter((e) => e.kind === "packet").length, 4);
});

for (const [name, opts, rate] of [["room, 10 dB", { snrDb: 10 }, 48000], ["room, 0 dB", { snrDb: 0, seed: 5 }, 48000], ["44.1 kHz", { snrDb: 10 }, 44100]]) {
  test(`end to end: ${name}`, () => {
    const cfg = makeConfig({ sampleRate: rate }), data = enc("Images over sound, decoded in the browser.");
    const { r } = receive(cfg, room(transmit(cfg, data), rate, opts));
    assert.ok(r.complete, `missing ${r.missing}`);
    assert.deepEqual(r.data(), data);
  });
}

test("result does not depend on block size", () => {
  const cfg = makeConfig(), data = enc("block sizes");
  const audio = room(transmit(cfg, data), cfg.sampleRate);
  for (const block of [97, 4096, 1 << 22]) assert.deepEqual(receive(cfg, audio, block).r.data(), data);
});

test("4-FSK works", () => {
  const cfg = makeConfig({ tones: [1000, 1400, 1800, 2200] }), data = enc("four tones, two bits each");
  assert.deepEqual(receive(cfg, room(transmit(cfg, data), cfg.sampleRate)).r.data(), data);
});

test("noise and a steady tone produce no packets", () => {
  const cfg = makeConfig(), g = rng(9);
  const x = Float64Array.from({ length: cfg.sampleRate * 10 }, (_, i) => 0.1 * g() + 0.2 * Math.sin((2 * Math.PI * 1000 * i) / cfg.sampleRate));
  assert.equal(receive(cfg, x).events.filter((e) => e.kind === "packet").length, 0);
});

test("reassembler: duplicates and missing", () => {
  const pk = packetize(new Uint8Array(300), 1, 64), r = new Reassembler();
  for (const p of pk) if (p.seq !== 1 && p.seq !== 3) r.add(p);
  assert.deepEqual(r.missing, [1, 3]);
  assert.equal(r.add(pk[0]), "duplicate");
  r.add(pk[1]); r.add(pk[3]);
  assert.ok(r.complete);
});

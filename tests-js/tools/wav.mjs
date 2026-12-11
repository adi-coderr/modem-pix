// Minimal 16-bit PCM mono WAV reader/writer for the conformance tools.
import { readFileSync, writeFileSync } from "node:fs";

export function writeWav(path, samples, rate) {
  const n = samples.length, buf = Buffer.alloc(44 + n * 2);
  buf.write("RIFF", 0); buf.writeUInt32LE(36 + n * 2, 4); buf.write("WAVE", 8);
  buf.write("fmt ", 12); buf.writeUInt32LE(16, 16); buf.writeUInt16LE(1, 20); buf.writeUInt16LE(1, 22);
  buf.writeUInt32LE(rate, 24); buf.writeUInt32LE(rate * 2, 28); buf.writeUInt16LE(2, 32); buf.writeUInt16LE(16, 34);
  buf.write("data", 36); buf.writeUInt32LE(n * 2, 40);
  for (let i = 0; i < n; i++) buf.writeInt16LE(Math.round(Math.max(-1, Math.min(1, samples[i])) * 32767), 44 + i * 2);
  writeFileSync(path, buf);
}

export function readWav(path) {
  const buf = readFileSync(path);
  let pos = 12, rate = 0, bits = 0, channels = 1;
  while (pos < buf.length) {
    const id = buf.toString("ascii", pos, pos + 4), size = buf.readUInt32LE(pos + 4);
    if (id === "fmt ") { channels = buf.readUInt16LE(pos + 10); rate = buf.readUInt32LE(pos + 12); bits = buf.readUInt16LE(pos + 22); }
    if (id === "data") {
      if (bits !== 16) throw new Error("only 16-bit PCM supported");
      const n = size / 2 / channels, out = new Float64Array(n);
      for (let i = 0; i < n; i++) out[i] = buf.readInt16LE(pos + 8 + i * 2 * channels) / 32767;
      return { samples: out, rate };
    }
    pos += 8 + size + (size & 1);
  }
  throw new Error("no data chunk");
}

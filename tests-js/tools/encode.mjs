// node encode.mjs <out.wav> <hex data> <sample rate>   -> transmission audio made by the JS modem
// node encode.mjs --frame <out.f32> <hex frame> <rate> -> raw float32 waveform of one frame
import { writeFileSync } from "node:fs";
import { makeConfig } from "../../public/modem/config.js";
import { Modulator } from "../../public/modem/modem.js";
import { encodePacket } from "../../public/modem/packet.js";
import { packetize } from "../../public/modem/transport.js";
import { writeWav } from "./wav.mjs";

const args = process.argv.slice(2);
const frameMode = args[0] === "--frame";
const [out, hex, rate] = frameMode ? args.slice(1) : args;
const cfg = makeConfig({ sampleRate: Number(rate) });
const bytes = Uint8Array.from(Buffer.from(hex, "hex"));
const mod = new Modulator(cfg);
if (frameMode) {
  writeFileSync(out, Buffer.from(mod.frameWaveform(bytes).buffer));
} else {
  const parts = [new Float32Array(Math.round(0.3 * cfg.sampleRate))];
  for (const p of packetize(bytes, 0x0b0b, 64)) {
    parts.push(mod.frameWaveform(encodePacket(p)), new Float32Array(Math.round(cfg.interFrameGap * cfg.sampleRate)));
  }
  const all = new Float32Array(parts.reduce((n, p) => n + p.length, 0));
  let pos = 0;
  for (const p of parts) { all.set(p, pos); pos += p.length; }
  writeWav(out, all, cfg.sampleRate);
}

// node decode.mjs <in.wav>  -> JSON {complete, hex, packets, crcErrors} decoded by the JS modem
import { makeConfig } from "../../public/modem/config.js";
import { StreamDecoder } from "../../public/modem/receiver.js";
import { Reassembler } from "../../public/modem/transport.js";
import { readWav } from "./wav.mjs";

const { samples, rate } = readWav(process.argv[2]);
const dec = new StreamDecoder(makeConfig({ sampleRate: rate })), r = new Reassembler();
let packets = 0, crcErrors = 0;
const block = Math.round(rate / 10);
for (let i = 0; i < samples.length; i += block) {
  for (const ev of dec.feed(samples.subarray(i, i + block))) {
    if (ev.kind === "packet") { packets++; r.add(ev.packet); }
    if (ev.kind === "crc_error") crcErrors++;
  }
}
console.log(JSON.stringify({ complete: r.complete, hex: r.complete ? Buffer.from(r.data()).toString("hex") : null, packets, crcErrors }));

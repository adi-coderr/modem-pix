// node packets.mjs '<json list of {type, transferId, seq, total, payloadHex}>'
//   -> JSON list of on-air hex (JS encodePacket), and the data decodeMissing/encodeMissing agree on
import { encodePacket } from "../../public/modem/packet.js";
import { encodeMissing } from "../../public/modem/transport.js";

const { packets, missing } = JSON.parse(process.argv[2]);
const hex = (b) => Buffer.from(b).toString("hex");
console.log(JSON.stringify({
  packets: packets.map((p) => hex(encodePacket({ ...p, payload: Uint8Array.from(Buffer.from(p.payloadHex, "hex")) }))),
  missing: missing.map(([list, total]) => hex(encodeMissing(list, total))),
}));

// CRC-16 and the link-layer packet format, protocol version 2 (port of crc.py and packet.py).
// Fields (big-endian), see docs/PROTOCOL.md:
//   0: version<<4 | type, 1-2: transfer id, 3-4: seq, 5-6: total, 7: payload length,
//   8..: payload, then CRC-16/CCITT-FALSE over everything before it.
// On air: header codeword (8 B + 8 Reed-Solomon parity) then body codeword
// (payload + CRC + bodyParity(n) parity bytes).
import { FECError, rsDecode, rsEncode } from "./fec.js";

export const PROTOCOL_VERSION = 2;
export const HEADER_SIZE = 8;
export const CRC_SIZE = 2;
export const MAX_PAYLOAD = 200;
export const HEADER_PARITY = 8;
export const HEADER_CODED_SIZE = HEADER_SIZE + HEADER_PARITY;
export const PacketType = Object.freeze({ DATA: 1, END: 2, NACK: 4, ACK: 5 });

/** Parity bytes protecting payload + CRC: about 25 %, at least 8. */
export const bodyParity = (payloadLen) => Math.max(8, 2 * Math.ceil((payloadLen + CRC_SIZE) / 8));
export const bodyCodedSize = (payloadLen) => payloadLen + CRC_SIZE + bodyParity(payloadLen);

export class PacketError extends Error {}
export class CRCError extends PacketError {}

const CRC_TABLE = (() => {
  const table = new Uint16Array(256);
  for (let b = 0; b < 256; b++) {
    let crc = b << 8;
    for (let i = 0; i < 8; i++) crc = (crc & 0x8000 ? (crc << 1) ^ 0x1021 : crc << 1) & 0xffff;
    table[b] = crc;
  }
  return table;
})();

/** CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF). crc16("123456789") === 0x29B1. */
export function crc16(bytes, crc = 0xffff) {
  for (let i = 0; i < bytes.length; i++) {
    crc = ((crc << 8) & 0xffff) ^ CRC_TABLE[((crc >> 8) ^ bytes[i]) & 0xff];
  }
  return crc;
}

function check16(name, v) {
  if (!Number.isInteger(v) || v < 0 || v > 0xffff) throw new PacketError(`${name}=${v} does not fit in 16 bits`);
}

/** Header + payload + CRC, before error-correction coding. */
export function rawPacket({ type, transferId, seq, total, payload = new Uint8Array(0) }) {
  if (payload.length > MAX_PAYLOAD) throw new PacketError(`payload of ${payload.length} bytes exceeds ${MAX_PAYLOAD}`);
  check16("transferId", transferId); check16("seq", seq); check16("total", total);
  const out = new Uint8Array(HEADER_SIZE + payload.length + CRC_SIZE);
  const v = new DataView(out.buffer);
  v.setUint8(0, (PROTOCOL_VERSION << 4) | type);
  v.setUint16(1, transferId);
  v.setUint16(3, seq);
  v.setUint16(5, total);
  v.setUint8(7, payload.length);
  out.set(payload, HEADER_SIZE);
  v.setUint16(HEADER_SIZE + payload.length, crc16(out.subarray(0, HEADER_SIZE + payload.length)));
  return out;
}

/** packet: {type, transferId, seq, total, payload: Uint8Array} -> bytes sent on air */
export function encodePacket(packet) {
  const raw = rawPacket(packet);
  const header = rsEncode(raw.subarray(0, HEADER_SIZE), HEADER_PARITY);
  const body = rsEncode(raw.subarray(HEADER_SIZE), bodyParity(raw.length - HEADER_SIZE - CRC_SIZE));
  const out = new Uint8Array(header.length + body.length);
  out.set(header); out.set(body, header.length);
  return out;
}

export function parseHeader(bytes) {
  if (bytes.length < HEADER_SIZE) throw new PacketError("header too short");
  const v = new DataView(bytes.buffer, bytes.byteOffset, HEADER_SIZE);
  const version = v.getUint8(0) >> 4;
  const type = v.getUint8(0) & 0x0f;
  if (version !== PROTOCOL_VERSION) throw new PacketError(`unsupported protocol version ${version}`);
  if (!Object.values(PacketType).includes(type)) throw new PacketError(`unknown packet type ${type}`);
  const payloadLen = v.getUint8(7);
  if (payloadLen > MAX_PAYLOAD) throw new PacketError(`payload length ${payloadLen} exceeds ${MAX_PAYLOAD}`);
  return {
    version, type, transferId: v.getUint16(1), seq: v.getUint16(3), total: v.getUint16(5),
    payloadLen, bodyCodedSize: bodyCodedSize(payloadLen), header: bytes.slice(0, HEADER_SIZE),
  };
}

/** Repair and parse the 16-byte header codeword -> {header, corrected}. */
export function decodeHeader(coded, reliability = null) {
  if (coded.length !== HEADER_CODED_SIZE) throw new PacketError("header codeword has the wrong size");
  const valid = (raw) => { try { parseHeader(raw); return true; } catch { return false; } };
  try {
    const { message, corrected } = rsDecode(coded, HEADER_PARITY, reliability, valid);
    return { header: parseHeader(message), corrected };
  } catch (err) {
    if (err instanceof FECError) throw new PacketError("header unreadable (too many errors)");
    throw err;
  }
}

/** Repair the body codeword and check the CRC -> {packet, corrected}. */
export function decodeBody(header, coded, reliability = null) {
  if (coded.length !== header.bodyCodedSize) throw new PacketError("body codeword has the wrong size");
  const crcOk = (body) => {
    const n = body.length - CRC_SIZE;
    const crc = crc16(body.subarray(0, n), crc16(header.header));
    return crc === ((body[n] << 8) | body[n + 1]);
  };
  let result;
  try {
    result = rsDecode(coded, bodyParity(header.payloadLen), reliability, crcOk);
  } catch (err) {
    if (err instanceof FECError) throw new CRCError("packet corrupted beyond repair");
    throw err;
  }
  const { message, corrected } = result;
  return {
    packet: { type: header.type, transferId: header.transferId, seq: header.seq, total: header.total, payload: message.slice(0, header.payloadLen) },
    corrected,
  };
}

/** Decode on-air bytes (both codewords) without reliability hints. */
export function decodePacket(bytes, reliability = null) {
  const { header } = decodeHeader(bytes.subarray(0, HEADER_CODED_SIZE), reliability && reliability.slice(0, HEADER_CODED_SIZE));
  if (bytes.length !== HEADER_CODED_SIZE + header.bodyCodedSize) {
    throw new PacketError(`expected ${HEADER_CODED_SIZE + header.bodyCodedSize} bytes, got ${bytes.length}`);
  }
  return decodeBody(header, bytes.subarray(HEADER_CODED_SIZE), reliability && reliability.slice(HEADER_CODED_SIZE)).packet;
}

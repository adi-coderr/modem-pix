// CRC-16 and the link-layer packet format (port of crc.py and packet.py).
// Layout (big-endian), see docs/PROTOCOL.md:
//   0: version<<4 | type, 1-2: transfer id, 3-4: seq, 5-6: total, 7: payload length,
//   8..: payload, then CRC-16/CCITT-FALSE over everything before it.

export const PROTOCOL_VERSION = 1;
export const HEADER_SIZE = 8;
export const CRC_SIZE = 2;
export const MAX_PAYLOAD = 255;
export const PacketType = Object.freeze({ DATA: 1, END: 2 });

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

/** packet: {type, transferId, seq, total, payload: Uint8Array} -> Uint8Array */
export function encodePacket({ type, transferId, seq, total, payload = new Uint8Array(0) }) {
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

export function parseHeader(bytes) {
  if (bytes.length < HEADER_SIZE) throw new PacketError("header too short");
  const v = new DataView(bytes.buffer, bytes.byteOffset, HEADER_SIZE);
  const version = v.getUint8(0) >> 4;
  const type = v.getUint8(0) & 0x0f;
  if (version !== PROTOCOL_VERSION) throw new PacketError(`unsupported protocol version ${version}`);
  if (!Object.values(PacketType).includes(type)) throw new PacketError(`unknown packet type ${type}`);
  const payloadLen = v.getUint8(7);
  return {
    version, type, transferId: v.getUint16(1), seq: v.getUint16(3), total: v.getUint16(5),
    payloadLen, packetSize: HEADER_SIZE + payloadLen + CRC_SIZE,
  };
}

export function decodePacket(bytes) {
  const h = parseHeader(bytes);
  if (bytes.length !== h.packetSize) throw new PacketError(`expected ${h.packetSize} bytes, got ${bytes.length}`);
  const body = bytes.subarray(0, bytes.length - CRC_SIZE);
  const received = (bytes[bytes.length - 2] << 8) | bytes[bytes.length - 1];
  if (crc16(body) !== received) throw new CRCError("CRC mismatch");
  return { type: h.type, transferId: h.transferId, seq: h.seq, total: h.total, payload: bytes.slice(HEADER_SIZE, HEADER_SIZE + h.payloadLen) };
}

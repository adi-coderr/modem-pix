// Byte stream <-> packets and the missing-packet report (port of transport.py).
import { MAX_PAYLOAD, PacketError, PacketType, crc16 } from "./packet.js";

export const DEFAULT_CHUNK = 128; // payload bytes per packet; see docs/DESIGN.md ("Packet size")

export function newTransferId() {
  return crypto.getRandomValues(new Uint16Array(1))[0];
}

/** Transfer id derived from the content: resending the same file continues the transfer. */
export const transferIdFor = (data) => crc16(data);

/** NACK payload: whichever is shorter of a bitmap (kind 0) or a list of u16 seqs (kind 1). */
export function encodeMissing(missing, total) {
  const sorted = [...missing].sort((a, b) => a - b);
  const list = new Uint8Array(1 + 2 * sorted.length);
  list[0] = 1;
  sorted.forEach((s, i) => { list[1 + 2 * i] = s >> 8; list[2 + 2 * i] = s & 0xff; });
  const bitmap = new Uint8Array(1 + Math.ceil(total / 8));
  for (const s of sorted) bitmap[1 + (s >> 3)] |= 0x80 >> (s & 7);
  const best = list.length <= bitmap.length ? list : bitmap;
  if (best.length > MAX_PAYLOAD) throw new RangeError("missing-packet report does not fit in one packet");
  return best;
}

export function decodeMissing(payload, total) {
  if (!payload.length) throw new PacketError("empty missing-packet report");
  const body = payload.subarray(1);
  let out;
  if (payload[0] === 1 && body.length % 2 === 0) {
    out = [...new Set(Array.from({ length: body.length / 2 }, (_, i) => (body[2 * i] << 8) | body[2 * i + 1]))].sort((a, b) => a - b);
  } else if (payload[0] === 0 && body.length === Math.ceil(total / 8)) {
    out = [];
    for (let s = 0; s < total; s++) if (body[s >> 3] & (0x80 >> (s & 7))) out.push(s);
  } else throw new PacketError("malformed missing-packet report");
  if (out.some((s) => s >= total)) throw new PacketError("missing-packet report names a packet that does not exist");
  return out;
}

/** The receiver's answer after an END: ACK, or NACK with the missing list. */
export function replyPacket(r) {
  return r.complete
    ? { type: PacketType.ACK, transferId: r.transferId, seq: 0, total: r.total, payload: new Uint8Array(0) }
    : { type: PacketType.NACK, transferId: r.transferId, seq: 0, total: r.total, payload: encodeMissing(r.missing, r.total) };
}

/** Split data into DATA packets followed by one END packet. */
export function packetize(data, transferId, chunk = DEFAULT_CHUNK) {
  if (!(chunk >= 1 && chunk <= MAX_PAYLOAD)) throw new RangeError(`chunk must be 1..${MAX_PAYLOAD}`);
  const chunks = [];
  for (let i = 0; i < data.length; i += chunk) chunks.push(data.subarray(i, i + chunk));
  if (!chunks.length) chunks.push(new Uint8Array(0));
  const total = chunks.length;
  if (total > 0xffff) throw new RangeError("data too large for 16-bit sequence numbers");
  const packets = chunks.map((payload, seq) => ({ type: PacketType.DATA, transferId, seq, total, payload }));
  packets.push({ type: PacketType.END, transferId, seq: total, total, payload: new Uint8Array(0) });
  return packets;
}

function sameBytes(a, b) {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
  return true;
}

/** Collects packets; reports duplicates and missing sequence numbers. */
export class Reassembler {
  constructor() { this.reset(null); }

  reset(transferId) {
    this.transferId = transferId;
    this.total = null;
    this.endSeen = false;
    this.duplicates = 0;
    this.chunks = new Map();
  }

  /** Returns "new" | "restarted" | "duplicate" | "end" | "ignored" | "inconsistent". */
  add(p) {
    if (p.type !== PacketType.DATA && p.type !== PacketType.END) return "ignored"; // e.g. our own NACK heard back
    let restarted = false;
    if (this.transferId === null) this.transferId = p.transferId;
    else if (p.transferId !== this.transferId) {
      // A different file is being sent: the sender gave up on the previous one.
      restarted = !this.complete && this.chunks.size > 0;
      this.reset(p.transferId);
    }
    if (this.total !== null && p.total !== this.total) return "inconsistent";
    this.total = p.total;
    if (p.type === PacketType.END) { this.endSeen = true; return restarted ? "restarted" : "end"; }
    if (p.seq >= p.total) return "inconsistent";
    if (this.chunks.has(p.seq)) {
      if (!sameBytes(this.chunks.get(p.seq), p.payload)) return "inconsistent";
      this.duplicates++;
      return "duplicate";
    }
    this.chunks.set(p.seq, p.payload);
    return restarted ? "restarted" : "new";
  }

  get received() { return this.chunks.size; }
  get complete() { return this.total !== null && this.chunks.size === this.total; }
  get missing() {
    if (this.total === null) return [];
    const out = [];
    for (let s = 0; s < this.total; s++) if (!this.chunks.has(s)) out.push(s);
    return out;
  }

  data() {
    if (!this.complete) throw new Error(`transfer incomplete, missing ${this.missing}`);
    let n = 0;
    for (const c of this.chunks.values()) n += c.length;
    const out = new Uint8Array(n);
    let pos = 0;
    for (let s = 0; s < this.total; s++) { const c = this.chunks.get(s); out.set(c, pos); pos += c.length; }
    return out;
  }
}

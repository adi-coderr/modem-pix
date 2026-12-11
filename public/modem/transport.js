// Byte stream <-> packets (port of transport.py).
import { MAX_PAYLOAD, PacketType } from "./packet.js";

export const DEFAULT_CHUNK = 64;

export function newTransferId() {
  return crypto.getRandomValues(new Uint16Array(1))[0];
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

  /** Returns "new" | "duplicate" | "end" | "ignored" | "inconsistent". */
  add(p) {
    if (this.transferId === null) this.transferId = p.transferId;
    else if (p.transferId !== this.transferId) {
      if (!this.complete) return "ignored";
      this.reset(p.transferId); // previous transfer finished: start a new one
    }
    if (this.total !== null && p.total !== this.total) return "inconsistent";
    this.total = p.total;
    if (p.type === PacketType.END) { this.endSeen = true; return "end"; }
    if (p.seq >= p.total) return "inconsistent";
    if (this.chunks.has(p.seq)) {
      if (!sameBytes(this.chunks.get(p.seq), p.payload)) return "inconsistent";
      this.duplicates++;
      return "duplicate";
    }
    this.chunks.set(p.seq, p.payload);
    return "new";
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

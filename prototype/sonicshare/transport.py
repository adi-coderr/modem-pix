"""Transport layer: byte stream <-> packets, and the missing-packet report.

The sender sends every DATA packet and then END. The receiver answers over sound:
ACK if it has everything, otherwise NACK listing the missing sequence numbers, and
the sender resends only those (see docs/PROTOCOL.md, "Retransmission"). The
transfer id is derived from the content, so pressing *Send* again for the same file
also just fills the receiver's gaps; duplicates are harmless.
"""

from __future__ import annotations

import secrets
import struct
from dataclasses import dataclass, field
from enum import Enum

from .crc import crc16
from .packet import MAX_PAYLOAD, Packet, PacketError, PacketType

DEFAULT_CHUNK = 128  # payload bytes per packet; ~28 s of air time at 50 baud BFSK (see docs/DESIGN.md)


def new_transfer_id() -> int:
    return secrets.randbelow(0x10000)


def transfer_id_for(data: bytes) -> int:
    """Transfer id derived from the content: resending the same file continues the transfer."""
    return crc16(bytes(data))


# Missing-packet report (NACK payload): first byte says how the rest is encoded.
_MISSING_BITMAP = 0  # one bit per DATA packet, MSB first, 1 = missing
_MISSING_LIST = 1  # big-endian 16-bit sequence numbers


def encode_missing(missing: list[int], total: int) -> bytes:
    """Encode a missing-packet list in whichever form is shorter."""
    as_list = bytes([_MISSING_LIST]) + b"".join(struct.pack(">H", s) for s in sorted(missing))
    bitmap = bytearray((total + 7) // 8)
    for s in missing:
        bitmap[s // 8] |= 0x80 >> (s % 8)
    as_bitmap = bytes([_MISSING_BITMAP]) + bytes(bitmap)
    best = min(as_list, as_bitmap, key=len)
    if len(best) > MAX_PAYLOAD:
        raise ValueError("missing-packet report does not fit in one packet")
    return best


def decode_missing(payload: bytes, total: int) -> list[int]:
    if not payload:
        raise PacketError("empty missing-packet report")
    kind, body = payload[0], payload[1:]
    if kind == _MISSING_LIST and len(body) % 2 == 0:
        out = sorted({s for (s,) in struct.iter_unpack(">H", body)})
    elif kind == _MISSING_BITMAP and len(body) == (total + 7) // 8:
        out = [s for s in range(total) if body[s // 8] & (0x80 >> (s % 8))]
    else:
        raise PacketError("malformed missing-packet report")
    if any(s >= total for s in out):
        raise PacketError("missing-packet report names a packet that does not exist")
    return out


def reply_packet(reassembler: "Reassembler") -> Packet:
    """The receiver's answer after an END: ACK, or NACK with the missing list."""
    r = reassembler
    if r.complete:
        return Packet(PacketType.ACK, r.transfer_id, 0, r.total)
    return Packet(PacketType.NACK, r.transfer_id, 0, r.total, encode_missing(r.missing, r.total))


def packetize(data: bytes, transfer_id: int, chunk_size: int = DEFAULT_CHUNK) -> list[Packet]:
    """Split ``data`` into DATA packets followed by one END packet."""
    if not 1 <= chunk_size <= MAX_PAYLOAD:
        raise ValueError(f"chunk_size must be 1..{MAX_PAYLOAD}")
    chunks = [data[i : i + chunk_size] for i in range(0, len(data), chunk_size)] or [b""]
    total = len(chunks)
    if total > 0xFFFF:
        raise ValueError("data too large for 16-bit sequence numbers")
    packets = [Packet(PacketType.DATA, transfer_id, seq, total, chunk) for seq, chunk in enumerate(chunks)]
    packets.append(Packet(PacketType.END, transfer_id, total, total))
    return packets


class AddResult(str, Enum):
    NEW = "new"
    DUPLICATE = "duplicate"
    END = "end"
    RESTARTED = "restarted"  # first packet of a new transfer; an unfinished one was dropped
    IGNORED = "ignored"  # not a DATA/END packet
    INCONSISTENT = "inconsistent"  # contradicts packets already received


@dataclass
class Reassembler:
    transfer_id: int | None = None
    total: int | None = None
    end_seen: bool = False
    duplicates: int = 0
    _chunks: dict[int, bytes] = field(default_factory=dict)

    def _reset(self, transfer_id: int) -> None:
        self.transfer_id, self.total, self.end_seen, self.duplicates = transfer_id, None, False, 0
        self._chunks = {}

    def add(self, packet: Packet) -> AddResult:
        if packet.ptype not in (PacketType.DATA, PacketType.END):
            return AddResult.IGNORED  # e.g. our own NACK/ACK heard back
        restarted = False
        if self.transfer_id is None:
            self.transfer_id = packet.transfer_id
        elif packet.transfer_id != self.transfer_id:
            # A different file is being sent: the sender gave up on the previous one.
            restarted = not self.complete and bool(self._chunks)
            self._reset(packet.transfer_id)

        if self.total is not None and packet.total != self.total:
            return AddResult.INCONSISTENT
        self.total = packet.total

        if packet.ptype == PacketType.END:
            self.end_seen = True
            return AddResult.RESTARTED if restarted else AddResult.END

        if packet.seq >= packet.total:
            return AddResult.INCONSISTENT
        if packet.seq in self._chunks:
            if self._chunks[packet.seq] != packet.payload:
                return AddResult.INCONSISTENT
            self.duplicates += 1
            return AddResult.DUPLICATE
        self._chunks[packet.seq] = packet.payload
        return AddResult.RESTARTED if restarted else AddResult.NEW

    @property
    def received(self) -> int:
        return len(self._chunks)

    @property
    def missing(self) -> list[int]:
        if self.total is None:
            return []
        return [s for s in range(self.total) if s not in self._chunks]

    @property
    def complete(self) -> bool:
        return self.total is not None and len(self._chunks) == self.total

    def data(self) -> bytes:
        if not self.complete:
            raise RuntimeError(f"transfer incomplete, missing packets {self.missing}")
        return b"".join(self._chunks[s] for s in range(self.total))

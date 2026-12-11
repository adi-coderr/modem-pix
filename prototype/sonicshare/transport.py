"""Transport layer: byte stream <-> packets.

One-way for now. The receiver tracks which sequence numbers it holds, so it can
report exactly which packets are missing; a later phase can send that list back as
a NACK (or the sender can simply repeat the transfer: duplicates are harmless).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from enum import Enum

from .packet import MAX_PAYLOAD, Packet, PacketType

DEFAULT_CHUNK = 64  # payload bytes per packet; ~10 s of air time at 50 bps BFSK


def new_transfer_id() -> int:
    return secrets.randbelow(0x10000)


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
    IGNORED = "ignored"  # belongs to a different transfer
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
        if self.transfer_id is None:
            self.transfer_id = packet.transfer_id
        elif packet.transfer_id != self.transfer_id:
            if not self.complete:
                return AddResult.IGNORED
            self._reset(packet.transfer_id)  # previous transfer finished: start a new one

        if self.total is not None and packet.total != self.total:
            return AddResult.INCONSISTENT
        self.total = packet.total

        if packet.ptype == PacketType.END:
            self.end_seen = True
            return AddResult.END

        if packet.seq >= packet.total:
            return AddResult.INCONSISTENT
        if packet.seq in self._chunks:
            if self._chunks[packet.seq] != packet.payload:
                return AddResult.INCONSISTENT
            self.duplicates += 1
            return AddResult.DUPLICATE
        self._chunks[packet.seq] = packet.payload
        return AddResult.NEW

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

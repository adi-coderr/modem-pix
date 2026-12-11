"""Link-layer packet format.

Every acoustic frame carries exactly one packet (big-endian)::

    offset size field
    0      1    version (high nibble) | packet type (low nibble)
    1      2    transfer id   - random per transfer; separates overlapping transfers
    3      2    sequence number
    5      2    total         - number of DATA packets in the transfer
    7      1    payload length (0..255)
    8      n    payload
    8+n    2    CRC-16/CCITT-FALSE over bytes 0 .. 8+n-1

The receiver decodes the 8-byte header first to learn how many symbols follow.
A corrupted length field is caught by the CRC (and bounded by MAX_PAYLOAD).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum

from .crc import crc16

PROTOCOL_VERSION = 1
HEADER_SIZE = 8
CRC_SIZE = 2
MAX_PAYLOAD = 255

_HEADER = struct.Struct(">BHHHB")


class PacketType(IntEnum):
    DATA = 1  # a chunk of the payload stream
    END = 2  # end-of-transmission marker; ``total`` repeats the DATA count
    # Reserved for later phases: 3 = START/metadata, 4 = NACK/retransmit request.


class PacketError(ValueError):
    """Malformed packet (bad version/type/length)."""


class CRCError(PacketError):
    """Packet was received but its checksum does not match."""


@dataclass(frozen=True)
class Header:
    version: int
    ptype: PacketType
    transfer_id: int
    seq: int
    total: int
    payload_len: int

    @property
    def packet_size(self) -> int:
        return HEADER_SIZE + self.payload_len + CRC_SIZE


@dataclass(frozen=True)
class Packet:
    ptype: PacketType
    transfer_id: int
    seq: int
    total: int
    payload: bytes = b""

    def __post_init__(self) -> None:
        if len(self.payload) > MAX_PAYLOAD:
            raise PacketError(f"payload of {len(self.payload)} bytes exceeds {MAX_PAYLOAD}")
        for name in ("transfer_id", "seq", "total"):
            value = getattr(self, name)
            if not 0 <= value <= 0xFFFF:
                raise PacketError(f"{name}={value} does not fit in 16 bits")

    def encode(self) -> bytes:
        header = _HEADER.pack(
            (PROTOCOL_VERSION << 4) | int(self.ptype),
            self.transfer_id,
            self.seq,
            self.total,
            len(self.payload),
        )
        body = header + self.payload
        return body + crc16(body).to_bytes(2, "big")

    @staticmethod
    def decode(data: bytes) -> "Packet":
        header = parse_header(data[:HEADER_SIZE])
        if len(data) != header.packet_size:
            raise PacketError(f"expected {header.packet_size} bytes, got {len(data)}")
        body, received_crc = data[:-CRC_SIZE], int.from_bytes(data[-CRC_SIZE:], "big")
        if crc16(body) != received_crc:
            raise CRCError("CRC mismatch")
        return Packet(
            header.ptype, header.transfer_id, header.seq, header.total, bytes(body[HEADER_SIZE:])
        )


def parse_header(data: bytes) -> Header:
    """Validate and parse the fixed header (CRC is checked later, on the full packet)."""
    if len(data) < HEADER_SIZE:
        raise PacketError("header too short")
    vt, transfer_id, seq, total, payload_len = _HEADER.unpack(data[:HEADER_SIZE])
    version, ptype = vt >> 4, vt & 0x0F
    if version != PROTOCOL_VERSION:
        raise PacketError(f"unsupported protocol version {version}")
    try:
        ptype = PacketType(ptype)
    except ValueError:
        raise PacketError(f"unknown packet type {ptype}") from None
    return Header(version, ptype, transfer_id, seq, total, payload_len)

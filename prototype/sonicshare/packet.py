"""Link-layer packet format (protocol version 2).

Packet fields (big-endian)::

    offset size field
    0      1    version (high nibble) | packet type (low nibble)
    1      2    transfer id   - derived from the content, so a resend of the same
                                file continues the same transfer
    3      2    sequence number
    5      2    total         - number of DATA packets in the transfer
    7      1    payload length (0..MAX_PAYLOAD)
    8      n    payload
    8+n    2    CRC-16/CCITT-FALSE over bytes 0 .. 8+n-1

On air, a packet is sent as two Reed-Solomon codewords (see :mod:`.fec`)::

    header codeword: header (8 B) + 8 parity bytes          -> fixes up to 4 bad bytes
    body codeword:   payload + CRC + body_parity(n) bytes   -> fixes ~1 bad byte in 8

The receiver repairs the header first to learn the payload length, then the body.
The CRC is checked after correction, so a wrong "repair" is still rejected.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum

from . import fec
from .crc import crc16

PROTOCOL_VERSION = 2
HEADER_SIZE = 8
CRC_SIZE = 2
MAX_PAYLOAD = 200  # keeps the body codeword within Reed-Solomon's 255-byte limit
HEADER_PARITY = 8
HEADER_CODED_SIZE = HEADER_SIZE + HEADER_PARITY


def body_parity(payload_len: int) -> int:
    """Parity bytes protecting payload + CRC: about 25 %, at least 8."""
    return max(8, 2 * -(-(payload_len + CRC_SIZE) // 8))


def body_coded_size(payload_len: int) -> int:
    return payload_len + CRC_SIZE + body_parity(payload_len)

_HEADER = struct.Struct(">BHHHB")


class PacketType(IntEnum):
    DATA = 1  # a chunk of the payload stream
    END = 2  # end of a round; ``total`` repeats the DATA count
    # 3 is reserved for a START/metadata packet.
    NACK = 4  # receiver -> sender: these packets are missing (payload: transport.encode_missing)
    ACK = 5  # receiver -> sender: transfer complete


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

    @property
    def body_coded_size(self) -> int:
        return body_coded_size(self.payload_len)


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

    def raw(self) -> bytes:
        """Header + payload + CRC, before error-correction coding."""
        header = _HEADER.pack(
            (PROTOCOL_VERSION << 4) | int(self.ptype),
            self.transfer_id,
            self.seq,
            self.total,
            len(self.payload),
        )
        body = header + self.payload
        return body + crc16(body).to_bytes(2, "big")

    def encode(self) -> bytes:
        """The bytes sent on air: header codeword followed by body codeword."""
        raw = self.raw()
        return (fec.encode(raw[:HEADER_SIZE], HEADER_PARITY)
                + fec.encode(raw[HEADER_SIZE:], body_parity(len(self.payload))))

    @staticmethod
    def decode(data: bytes, reliability: Sequence[float] | None = None) -> "Packet":
        """Decode on-air bytes (both codewords). See :func:`decode_header`/:func:`decode_body`."""
        rel = list(reliability) if reliability is not None else None
        header, _ = decode_header(data[:HEADER_CODED_SIZE], rel[:HEADER_CODED_SIZE] if rel else None)
        if len(data) != HEADER_CODED_SIZE + header.body_coded_size:
            raise PacketError(f"expected {HEADER_CODED_SIZE + header.body_coded_size} bytes, got {len(data)}")
        packet, _ = decode_body(header, data[HEADER_CODED_SIZE:], rel[HEADER_CODED_SIZE:] if rel else None)
        return packet


def decode_header(coded: bytes, reliability: Sequence[float] | None = None) -> tuple[Header, int]:
    """Repair and parse the header codeword. Returns (header, bytes corrected)."""
    if len(coded) != HEADER_CODED_SIZE:
        raise PacketError("header codeword has the wrong size")

    def valid(raw: bytes) -> bool:
        try:
            parse_header(raw)
            return True
        except PacketError:
            return False

    try:
        raw, fixed = fec.decode(coded, HEADER_PARITY, reliability, valid)
    except fec.FECError:
        raise PacketError("header unreadable (too many errors)") from None
    return parse_header(raw), fixed


def decode_body(header: Header, coded: bytes, reliability: Sequence[float] | None = None) -> tuple[Packet, int]:
    """Repair the body codeword and check the CRC. Returns (packet, bytes corrected)."""
    if len(coded) != header.body_coded_size:
        raise PacketError("body codeword has the wrong size")
    head = _HEADER.pack((header.version << 4) | int(header.ptype), header.transfer_id,
                        header.seq, header.total, header.payload_len)

    def crc_ok(body: bytes) -> bool:
        return crc16(head + body[:-CRC_SIZE]) == int.from_bytes(body[-CRC_SIZE:], "big")

    try:
        body, fixed = fec.decode(coded, body_parity(header.payload_len), reliability, crc_ok)
    except fec.FECError:
        raise CRCError("packet corrupted beyond repair") from None
    payload = bytes(body[:-CRC_SIZE])
    return Packet(header.ptype, header.transfer_id, header.seq, header.total, payload), fixed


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
    if payload_len > MAX_PAYLOAD:
        raise PacketError(f"payload length {payload_len} exceeds {MAX_PAYLOAD}")
    return Header(version, ptype, transfer_id, seq, total, payload_len)

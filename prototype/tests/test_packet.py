import random

import pytest

from sonicshare import fec
from sonicshare.packet import (
    HEADER_CODED_SIZE, HEADER_SIZE, MAX_PAYLOAD, CRCError, Packet, PacketError, PacketType,
    body_parity, decode_header, parse_header,
)


def test_roundtrip():
    pkt = Packet(PacketType.DATA, 0xBEEF, 7, 12, b"hello world")
    raw = pkt.encode()
    assert len(raw) == HEADER_CODED_SIZE + 11 + 2 + body_parity(11)
    assert pkt.raw()[:HEADER_SIZE] == raw[:HEADER_SIZE]  # systematic: header readable as is
    assert Packet.decode(raw) == pkt


def test_header_gives_length_before_payload_arrives():
    raw = Packet(PacketType.DATA, 1, 2, 3, bytes(200)).encode()
    header, fixed = decode_header(raw[:HEADER_CODED_SIZE])
    assert (header.seq, header.total, header.payload_len, fixed) == (2, 3, 200, 0)
    assert HEADER_CODED_SIZE + header.body_coded_size == len(raw)
    assert len(raw) - HEADER_CODED_SIZE <= fec.MAX_CODEWORD


def test_byte_errors_are_repaired():
    pkt = Packet(PacketType.DATA, 1, 0, 1, bytes(range(64)))
    raw = bytearray(pkt.encode())
    rng = random.Random(3)
    for pos in rng.sample(range(HEADER_CODED_SIZE), 4) + rng.sample(range(HEADER_CODED_SIZE, len(raw)), 9):
        raw[pos] ^= rng.randrange(1, 256)
    assert Packet.decode(bytes(raw)) == pkt


def test_reliability_hints_double_what_can_be_repaired():
    pkt = Packet(PacketType.DATA, 1, 0, 1, bytes(range(64)))
    raw = bytearray(pkt.encode())
    bad = list(range(HEADER_CODED_SIZE + 10, HEADER_CODED_SIZE + 26))  # 16 bad bytes > 9 correctable
    for pos in bad:
        raw[pos] ^= 0x5A
    with pytest.raises(CRCError):
        Packet.decode(bytes(raw))
    reliability = [0.1 if i in bad else 0.9 for i in range(len(raw))]
    assert Packet.decode(bytes(raw), reliability) == pkt


def test_heavy_corruption_is_detected():
    raw = bytearray(Packet(PacketType.DATA, 1, 0, 1, bytes(64)).encode())
    for pos in range(HEADER_CODED_SIZE, HEADER_CODED_SIZE + 30):
        raw[pos] ^= 0xFF
    with pytest.raises(CRCError):
        Packet.decode(bytes(raw))


def test_bad_version_type_and_length_rejected():
    raw = Packet(PacketType.END, 1, 1, 1).raw()
    with pytest.raises(PacketError):
        parse_header(bytes([0x11]) + raw[1:HEADER_SIZE])  # version 1
    with pytest.raises(PacketError):
        parse_header(bytes([0x2F]) + raw[1:HEADER_SIZE])  # type 15
    with pytest.raises(PacketError):
        parse_header(raw[:7] + bytes([MAX_PAYLOAD + 1]))


def test_limits():
    with pytest.raises(PacketError):
        Packet(PacketType.DATA, 1, 0, 1, bytes(MAX_PAYLOAD + 1))
    with pytest.raises(PacketError):
        Packet(PacketType.DATA, 0x10000, 0, 1)


def test_truncated_packet_rejected():
    raw = Packet(PacketType.DATA, 1, 0, 1, b"abc").encode()
    with pytest.raises(PacketError):
        Packet.decode(raw[:-1])


def test_fec_reference_vector():
    # Pinned so the JavaScript port (and a future Kotlin port) can check byte-exactness.
    assert fec.encode(b"123456789", 8)[9:].hex() == "0e38e1207f6ec81f"

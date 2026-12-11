import pytest

from sonicshare.packet import (
    HEADER_SIZE, MAX_PAYLOAD, CRCError, Packet, PacketError, PacketType, parse_header,
)


def test_roundtrip():
    pkt = Packet(PacketType.DATA, 0xBEEF, 7, 12, b"hello world")
    raw = pkt.encode()
    assert len(raw) == HEADER_SIZE + 11 + 2
    assert Packet.decode(raw) == pkt


def test_header_gives_length_before_payload_arrives():
    raw = Packet(PacketType.DATA, 1, 2, 3, bytes(200)).encode()
    header = parse_header(raw[:HEADER_SIZE])
    assert (header.seq, header.total, header.payload_len) == (2, 3, 200)
    assert header.packet_size == len(raw)


def test_corruption_is_detected():
    raw = bytearray(Packet(PacketType.DATA, 1, 0, 1, b"payload").encode())
    raw[10] ^= 0x01
    with pytest.raises(CRCError):
        Packet.decode(bytes(raw))


def test_bad_version_and_type_rejected():
    raw = bytearray(Packet(PacketType.END, 1, 1, 1).encode())
    with pytest.raises(PacketError):
        parse_header(bytes([0x21]) + raw[1:HEADER_SIZE])  # version 2
    with pytest.raises(PacketError):
        parse_header(bytes([0x1F]) + raw[1:HEADER_SIZE])  # type 15


def test_limits():
    with pytest.raises(PacketError):
        Packet(PacketType.DATA, 1, 0, 1, bytes(MAX_PAYLOAD + 1))
    with pytest.raises(PacketError):
        Packet(PacketType.DATA, 0x10000, 0, 1)


def test_truncated_packet_rejected():
    raw = Packet(PacketType.DATA, 1, 0, 1, b"abc").encode()
    with pytest.raises(PacketError):
        Packet.decode(raw[:-1])

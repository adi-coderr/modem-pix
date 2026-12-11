import binascii
import os

from sonicshare.crc import crc16


def test_standard_check_value():
    assert crc16(b"123456789") == 0x29B1  # CRC-16/CCITT-FALSE catalogue value


def test_matches_stdlib_implementation():
    for n in (0, 1, 7, 64, 255, 1000):
        data = os.urandom(n)
        assert crc16(data) == binascii.crc_hqx(data, 0xFFFF)


def test_detects_every_single_bit_flip():
    data = bytearray(os.urandom(64))
    good = crc16(bytes(data))
    for bit in range(len(data) * 8):
        data[bit // 8] ^= 1 << (bit % 8)
        assert crc16(bytes(data)) != good
        data[bit // 8] ^= 1 << (bit % 8)

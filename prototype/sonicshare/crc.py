"""CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflection, no final XOR).

Written out bit by bit (rather than calling ``binascii.crc_hqx``) so the algorithm
is explicit and can be ported line-for-line to the Android (Kotlin) client.
Check value: crc16(b"123456789") == 0x29B1.
"""

from __future__ import annotations

POLY = 0x1021
INIT = 0xFFFF


def _make_table() -> list[int]:
    table = []
    for byte in range(256):
        crc = byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ POLY) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
        table.append(crc)
    return table


_TABLE = _make_table()


def crc16(data: bytes, crc: int = INIT) -> int:
    for byte in data:
        crc = ((crc << 8) & 0xFFFF) ^ _TABLE[((crc >> 8) ^ byte) & 0xFF]
    return crc

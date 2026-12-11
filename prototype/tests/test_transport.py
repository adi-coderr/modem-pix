import os
import random

import pytest

from sonicshare.packet import Packet, PacketType
from sonicshare.transport import (
    AddResult, Reassembler, decode_missing, encode_missing, packetize, reply_packet, transfer_id_for,
)


def test_packetize_layout():
    pkts = packetize(bytes(150), 9, 64)
    assert [p.ptype for p in pkts] == [PacketType.DATA] * 3 + [PacketType.END]
    assert [len(p.payload) for p in pkts] == [64, 64, 22, 0]
    assert all(p.total == 3 for p in pkts)


def test_out_of_order_and_duplicates():
    data = os.urandom(1000)
    pkts = packetize(data, 42, 50)
    stream = pkts + pkts[:5]
    random.Random(3).shuffle(stream)
    r = Reassembler()
    for p in stream:
        r.add(p)
    assert r.complete and r.data() == data
    assert r.duplicates == 5


def test_missing_packets_reported():
    pkts = packetize(os.urandom(300), 1, 64)  # 5 data packets
    r = Reassembler()
    for p in pkts:
        if p.seq not in (1, 3):
            r.add(p)
    assert not r.complete
    assert r.end_seen
    assert r.missing == [1, 3]


def test_new_transfer_replaces_unfinished_one():
    r = Reassembler()
    a = packetize(b"a" * 100, 1, 64)
    b = packetize(b"b" * 100, 2, 64)
    assert r.add(a[0]) == AddResult.NEW
    assert r.add(b[0]) == AddResult.RESTARTED  # sender moved on to another file
    assert r.transfer_id == 2 and r.received == 1
    r.add(b[1])
    assert r.complete and r.data() == b"b" * 100


def test_resend_of_same_file_fills_gaps():
    data = bytes(range(200))
    tid = transfer_id_for(data)
    assert tid == transfer_id_for(bytes(data)) and tid != transfer_id_for(data[:-1])
    first, second = packetize(data, tid, 64), packetize(data, tid, 64)
    r = Reassembler()
    for p in first:
        if p.seq != 2:
            r.add(p)
    assert r.missing == [2]
    for p in second:
        r.add(p)
    assert r.complete and r.data() == data


def test_replies_ignored_by_reassembler():
    r = Reassembler()
    r.add(packetize(b"x" * 100, 7, 64)[0])
    assert r.add(Packet(PacketType.NACK, 7, 0, 2, encode_missing([1], 2))) == AddResult.IGNORED


@pytest.mark.parametrize("missing,total", [
    ([], 5), ([0], 1), ([1, 3], 16), (list(range(0, 1024, 2)), 1024), ([5, 900], 1024), ([65535 - 1], 65535),
])
def test_missing_report_roundtrip(missing, total):
    payload = encode_missing(missing, total)
    assert decode_missing(payload, total) == missing
    assert len(payload) <= 1 + min(2 * len(missing), (total + 7) // 8)


def test_reply_packet():
    data = bytes(150)
    r = Reassembler()
    pkts = packetize(data, 9, 64)
    for p in pkts:
        if p.seq != 1:
            r.add(p)
    nack = reply_packet(r)
    assert nack.ptype == PacketType.NACK and decode_missing(nack.payload, nack.total) == [1]
    r.add(pkts[1])
    assert reply_packet(r).ptype == PacketType.ACK


def test_conflicting_duplicate_flagged():
    r = Reassembler()
    p = packetize(b"x" * 10, 1, 64)[0]
    r.add(p)
    from sonicshare.packet import Packet
    assert r.add(Packet(p.ptype, 1, 0, 1, b"y" * 10)) == AddResult.INCONSISTENT


def test_empty_message():
    r = Reassembler()
    for p in packetize(b"", 5):
        r.add(p)
    assert r.complete and r.data() == b""

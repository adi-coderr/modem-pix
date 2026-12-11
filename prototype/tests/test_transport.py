import os
import random

from sonicshare.packet import PacketType
from sonicshare.transport import AddResult, Reassembler, packetize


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


def test_other_transfer_ignored_while_incomplete():
    r = Reassembler()
    a = packetize(b"a" * 100, 1, 64)
    b = packetize(b"b" * 100, 2, 64)
    assert r.add(a[0]) == AddResult.NEW
    assert r.add(b[0]) == AddResult.IGNORED
    r.add(a[1])
    assert r.complete
    assert r.add(b[0]) == AddResult.NEW  # previous transfer done: new one accepted
    assert r.transfer_id == 2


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

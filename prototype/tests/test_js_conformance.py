"""Cross-language conformance: the browser (JavaScript) modem and this Python
reference must interoperate. Skipped when Node.js is not installed."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from sonicshare.audio_io import read_wav, write_wav
from sonicshare.channel import ChannelModel
from sonicshare.config import ModemConfig
from sonicshare.modem import Modulator
from sonicshare.packet import Packet, PacketType
from sonicshare.receiver_engine import EventKind, StreamDecoder
from sonicshare.transport import Reassembler, packetize

NODE = shutil.which("node")
TOOLS = Path(__file__).resolve().parents[2] / "tests-js" / "tools"
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js not installed")

DATA = bytes(range(256))[:200] + "Ünïcødé ✓".encode()


def node(*args) -> str:
    return subprocess.run([NODE, *map(str, args)], check=True, capture_output=True, text=True).stdout


def py_decode(samples, rate) -> bytes | None:
    dec, r = StreamDecoder(ModemConfig(sample_rate=rate)), Reassembler()
    for i in range(0, len(samples), rate // 10):
        for ev in dec.feed(samples[i : i + rate // 10]):
            if ev.kind == EventKind.PACKET:
                r.add(ev.packet)
    return r.data() if r.complete else None


@pytest.mark.parametrize("rate", [44_100, 48_000])
def test_frame_waveforms_match(tmp_path, rate):
    frame = Packet(PacketType.DATA, 0x1234, 3, 9, DATA[:64]).encode()
    out = tmp_path / "frame.f32"
    node(TOOLS / "encode.mjs", "--frame", out, frame.hex(), rate)
    js = np.fromfile(out, dtype="<f4")
    py = Modulator(ModemConfig(sample_rate=rate)).frame_waveform(frame)
    assert js.shape == py.shape
    assert np.max(np.abs(js - py)) < 1e-4  # same samples up to float rounding


@pytest.mark.parametrize("rate", [44_100, 48_000])
def test_python_decodes_js_audio_through_a_room(tmp_path, rate):
    wav = tmp_path / "js.wav"
    node(TOOLS / "encode.mjs", wav, DATA.hex(), rate)
    samples, file_rate = read_wav(wav)
    rx = ChannelModel(snr_db=10, noise_kind="pink", reverb_t60=0.4, drift_ppm=50, seed=2).apply(samples, file_rate)
    assert py_decode(rx, file_rate) == DATA


@pytest.mark.parametrize("rate", [44_100, 48_000])
def test_js_decodes_python_audio_through_a_room(tmp_path, rate):
    cfg = ModemConfig(sample_rate=rate)
    tx, _ = Modulator(cfg).transmission([p.encode() for p in packetize(DATA, 0x0c0c, 64)])
    rx = ChannelModel(snr_db=6, noise_kind="babble", reverb_t60=0.4, drift_ppm=50, seed=3).apply(tx, rate)
    wav = tmp_path / "py.wav"
    write_wav(wav, rx, rate)
    result = json.loads(node(TOOLS / "decode.mjs", wav))
    assert result["complete"] and bytes.fromhex(result["hex"]) == DATA


def test_packet_bytes_identical_including_error_correction():
    from sonicshare.transport import encode_missing
    rng = np.random.default_rng(4)
    pkts = [Packet(PacketType.DATA, 0xBEEF, s, 40, rng.integers(0, 256, n, dtype=np.uint8).tobytes())
            for s, n in enumerate([0, 1, 7, 64, 133, 200])]
    pkts += [Packet(PacketType.END, 1, 40, 40), Packet(PacketType.ACK, 9, 0, 3),
             Packet(PacketType.NACK, 9, 0, 1024, encode_missing([3, 700], 1024))]
    missing = [([], 5), ([1, 3], 16), (list(range(0, 1024, 2)), 1024)]
    request = {
        "packets": [dict(type=int(p.ptype), transferId=p.transfer_id, seq=p.seq, total=p.total,
                         payloadHex=p.payload.hex()) for p in pkts],
        "missing": missing,
    }
    out = json.loads(node(TOOLS / "packets.mjs", json.dumps(request)))
    assert out["packets"] == [p.encode().hex() for p in pkts]
    assert out["missing"] == [encode_missing(m, t).hex() for m, t in missing]

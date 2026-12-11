"""Sender -> simulated channel -> streaming receiver, through the real code paths."""

import os

import numpy as np
import pytest

from sonicshare.audio_io import read_wav, write_wav
from sonicshare.channel import ChannelModel
from sonicshare.config import ModemConfig, evenly_spaced_tones
from sonicshare.modem import Modulator
from sonicshare.receiver_engine import EventKind, StreamDecoder
from sonicshare.transport import Reassembler, packetize


def transmit(cfg, data, chunk=64, channel=None, repeat=1):
    frames = [p.encode() for p in packetize(data, 0x1234, chunk)] * repeat
    wave, _ = Modulator(cfg).transmission(frames)
    return channel.apply(wave, cfg.sample_rate) if channel else wave


def receive(cfg, audio, block=4800):
    decoder, reassembler, events = StreamDecoder(cfg), Reassembler(), []
    for i in range(0, len(audio), block):
        for ev in decoder.feed(audio[i : i + block]):
            events.append(ev)
            if ev.kind == EventKind.PACKET:
                reassembler.add(ev.packet)
    return reassembler, events


def kinds(events):
    return [e.kind for e in events if e.kind != EventKind.PREAMBLE]


CLEAN = ChannelModel(snr_db=None, echoes=(), tilt_hz=None, gain=1.0)


def test_clean_channel_multi_packet():
    cfg = ModemConfig()
    data = os.urandom(150)
    r, events = receive(cfg, transmit(cfg, data, channel=CLEAN))
    assert r.complete and r.data() == data
    assert kinds(events) == [EventKind.PACKET] * 4  # 3 data + END, no spurious frames


@pytest.mark.parametrize("block", [97, 960, 48_000, 10**7])
def test_result_independent_of_block_size(block):
    cfg = ModemConfig()
    data = b"block size must not matter"
    audio = transmit(cfg, data, channel=ChannelModel())
    r, _ = receive(cfg, audio, block)
    assert r.complete and r.data() == data


@pytest.mark.parametrize(
    "channel",
    [
        ChannelModel(snr_db=0.0, seed=1),
        ChannelModel(snr_db=5.0, reverb_t60=0.5, seed=2),
        ChannelModel(snr_db=10.0, drift_ppm=300, seed=3),
        ChannelModel(snr_db=10.0, gain=0.01, hum_level=0.02, seed=4),  # quiet signal, loud hum
    ],
    ids=["noise-0dB", "reverb", "clock-drift", "quiet+hum"],
)
def test_impaired_channels(channel):
    cfg = ModemConfig()
    data = os.urandom(100)
    r, _ = receive(cfg, transmit(cfg, data, channel=channel))
    assert r.complete and r.data() == data


def test_sender_and_receiver_sample_rates_differ():
    tx_cfg, rx_cfg = ModemConfig(sample_rate=44_100), ModemConfig(sample_rate=48_000)
    data = b"44.1k sender, 48k receiver"
    audio = transmit(tx_cfg, data)
    # Resample 44.1k -> 48k (what the air in between effectively does).
    t = np.arange(int(len(audio) * 48_000 / 44_100)) * 44_100 / 48_000
    audio48 = np.interp(t, np.arange(len(audio)), audio)
    r, _ = receive(rx_cfg, ChannelModel().apply(audio48, 48_000))
    assert r.complete and r.data() == data


def test_four_fsk():
    cfg = ModemConfig(tones=evenly_spaced_tones(1000, 400, 4))
    data = os.urandom(80)
    r, _ = receive(cfg, transmit(cfg, data, channel=ChannelModel(snr_db=10)))
    assert r.complete and r.data() == data


def test_noise_only_produces_no_packets():
    cfg = ModemConfig()
    rng = np.random.default_rng(7)
    noise = 0.1 * rng.standard_normal(cfg.sample_rate * 20)
    noise += 0.2 * np.sin(2 * np.pi * 1000 * np.arange(len(noise)) / cfg.sample_rate)  # a steady 1 kHz tone
    _, events = receive(cfg, noise)
    assert not [e for e in events if e.kind == EventKind.PACKET]


def jam_first_payload(cfg, audio, seconds=3.0):
    """Replace ``seconds`` inside the first frame's payload with a loud 1 kHz tone.

    (Broadband noise is not enough: the band-pass filter and the narrow tone
    detectors reject most of it. An in-band interferer forces bit errors.)
    """
    audio = np.array(audio, dtype=np.float64)
    start = int((0.3 + 0.12 + 0.03 + 3.0) * cfg.sample_rate)  # lead-in, chirp, gap, ~3 s in
    n = int(cfg.sample_rate * seconds)
    audio[start : start + n] = 2.0 * np.sin(2 * np.pi * 1000 * np.arange(n) / cfg.sample_rate)
    return audio


def test_short_burst_is_repaired_by_error_correction():
    cfg = ModemConfig()
    data = os.urandom(150)
    audio = jam_first_payload(cfg, transmit(cfg, data, channel=CLEAN), seconds=0.5)
    r, events = receive(cfg, audio)
    assert r.complete and r.data() == data
    first = next(e for e in events if e.kind == EventKind.PACKET)
    assert first.packet.seq == 0 and first.corrected >= 3  # 25 jammed symbols ~ 3-4 bytes


def test_corrupted_frame_reported_and_next_frame_still_decoded():
    cfg = ModemConfig()
    data = os.urandom(150)
    audio = jam_first_payload(cfg, transmit(cfg, data, channel=CLEAN))
    r, events = receive(cfg, audio)
    assert EventKind.CRC_ERROR in kinds(events)
    assert r.missing == [0]
    assert r.received == 2 and r.end_seen


def test_repeat_fills_gaps():
    cfg = ModemConfig()
    data = os.urandom(150)
    audio = jam_first_payload(cfg, transmit(cfg, data, channel=CLEAN, repeat=2))
    r, _ = receive(cfg, audio)
    assert r.complete and r.data() == data and r.duplicates == 2


def test_through_wav_file(tmp_path):
    cfg = ModemConfig()
    data = "Ünïcødé over sound ✓".encode()
    path = tmp_path / "tx.wav"
    write_wav(path, transmit(cfg, data, channel=ChannelModel()), cfg.sample_rate)
    audio, rate = read_wav(path)
    assert rate == 48_000
    r, _ = receive(cfg, audio)
    assert r.complete and r.data() == data

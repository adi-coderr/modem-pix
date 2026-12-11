import os

import numpy as np
import pytest

from sonicshare.config import ConfigError, ModemConfig, evenly_spaced_tones
from sonicshare.modem import Demodulator, Modulator, bytes_to_symbols, preamble_symbols, symbols_to_bytes
from sonicshare.sync import ChirpDetector, make_chirp


@pytest.mark.parametrize("k", [1, 2, 4])
def test_symbol_mapping_roundtrip(k):
    data = os.urandom(100)
    sym = bytes_to_symbols(data, k)
    assert len(sym) == 800 // k
    assert sym.max() < 2**k
    assert symbols_to_bytes(sym, k) == data


def test_gray_code_adjacent_tones_differ_by_one_bit():
    # Confusing a tone with its neighbour (the likeliest M-FSK error) must cost one bit.
    tone_of = {v: int(bytes_to_symbols(bytes([v << 4]), 4)[0]) for v in range(16)}
    value_of = {t: v for v, t in tone_of.items()}
    assert sorted(value_of) == list(range(16))
    for t in range(15):
        assert bin(value_of[t] ^ value_of[t + 1]).count("1") == 1


def test_bfsk_mapping_is_plain():
    assert list(bytes_to_symbols(b"\xa5", 1)) == [1, 0, 1, 0, 0, 1, 0, 1]


def test_config_validation():
    with pytest.raises(ConfigError):
        ModemConfig(tones=(1000.0, 2000.0, 3000.0))  # 3 tones
    with pytest.raises(ConfigError):
        ModemConfig(tones=(1000.0, 1050.0))  # too close for a 15 ms window
    with pytest.raises(ConfigError):
        ModemConfig(sample_rate=8000, tones=(1000.0, 3900.0))  # above Nyquist
    ModemConfig(tones=evenly_spaced_tones(1200, 200, 4), symbol_duration=0.02)


def test_waveform_is_bounded_and_sized():
    cfg = ModemConfig()
    frame = bytes(10)
    wave = Modulator(cfg).frame_waveform(frame)
    n_sym = len(preamble_symbols(cfg)) + 80
    expected = cfg.chirp_samples + cfg.gap_samples + round(n_sym * cfg.samples_per_symbol)
    assert len(wave) == expected
    assert np.max(np.abs(wave)) <= cfg.amplitude + 1e-6


@pytest.mark.parametrize("rate", [44_100, 48_000])
def test_clean_demodulation(rate):
    cfg = ModemConfig(sample_rate=rate)
    data = os.urandom(32)
    wave = np.concatenate([Modulator(cfg).frame_waveform(data), np.zeros(2000)])
    demod = Demodulator(cfg)
    acq = demod.acquire(wave, cfg.chirp_samples + cfg.gap_samples)
    assert acq is not None and acq.sync_errors == 0 and acq.purity > 0.99
    tones, conf = demod.decide(demod.energies(wave, acq.data_start, 256), acq.gains)
    assert symbols_to_bytes(tones, 1) == data
    assert conf.min() > 0.9


def test_gain_equalisation_handles_unbalanced_speaker():
    # Received 1 kHz tone ~20 dB weaker than the 2 kHz tone, plus a strong echo:
    # the training sequence must measure that imbalance and decoding must survive it.
    cfg = ModemConfig()
    data = os.urandom(32)
    wave = Modulator(cfg).frame_waveform(data).astype(np.float64)
    from scipy.signal import butter, sosfilt
    tilted = sosfilt(butter(4, 1900, "highpass", fs=cfg.sample_rate, output="sos"), wave)
    echo = np.zeros_like(tilted)
    d = int(0.012 * cfg.sample_rate)
    echo[d:] = 0.6 * tilted[:-d]
    rx = np.concatenate([tilted + echo, np.zeros(2000)])  # room for timing offsets
    demod = Demodulator(cfg)
    acq = demod.acquire(rx, cfg.chirp_samples + cfg.gap_samples)
    assert acq is not None
    assert acq.gains[1] / acq.gains[0] > 10
    energies = demod.energies(rx, acq.data_start, 256)
    tones, _ = demod.decide(energies, acq.gains)
    assert symbols_to_bytes(tones, 1) == data


def test_chirp_detection_position_and_noise_rejection():
    cfg = ModemConfig()
    rng = np.random.default_rng(0)
    det = ChirpDetector(cfg)
    noise = 0.01 * rng.standard_normal(cfg.sample_rate)
    x = noise.copy()
    pos = 12_345
    x[pos : pos + cfg.chirp_samples] += 0.05 * make_chirp(cfg)  # chirp RMS ~3.5x noise RMS
    found, _ = det.find(x, cfg.detection_threshold)
    assert found is not None and abs(found.index - pos) <= 2
    assert det.find(noise, cfg.detection_threshold)[0] is None
    assert det.correlate(noise).max() < 0.15

"""Simulated speaker -> air -> microphone channel.

Used by the tests and ``simulate.py`` to exercise the receiver against the
impairments a real room adds. It is a sanity check, not a substitute for testing
with two real devices.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import butter, fftconvolve, sosfilt


@dataclass
class ChannelModel:
    gain: float = 0.3  # overall attenuation (distance, volume)
    delay: float = 0.4  # seconds of silence before the signal arrives
    tail: float = 0.5  # seconds of silence appended
    snr_db: float | None = 20.0  # white noise, relative to signal power; None = no noise
    echoes: tuple[tuple[float, float], ...] = ((0.004, 0.5), (0.013, 0.3), (0.031, 0.15))
    reverb_t60: float = 0.0  # seconds; diffuse exponential reverb tail, 0 = off
    reverb_level: float = 0.3
    tilt_hz: float | None = 1500.0  # 1st-order high-pass corner: small-speaker bass loss
    drift_ppm: float = 0.0  # sender/receiver clock mismatch
    hum_level: float = 0.0  # 50 Hz mains hum amplitude
    seed: int = 0

    def apply(self, x: np.ndarray, fs: int) -> np.ndarray:
        rng = np.random.default_rng(self.seed)
        y = np.asarray(x, dtype=np.float64)

        if self.drift_ppm:
            # Resample by (1 + ppm): the receiver's clock runs at a different rate.
            factor = 1.0 + self.drift_ppm * 1e-6
            t_new = np.arange(int(len(y) * factor)) / factor
            y = np.interp(t_new, np.arange(len(y)), y)

        if self.tilt_hz:
            y = sosfilt(butter(1, self.tilt_hz, "highpass", fs=fs, output="sos"), y)

        taps_len = int(max([d for d, _ in self.echoes] + [0.0]) * fs) + 1
        if self.reverb_t60:
            taps_len = max(taps_len, int(self.reverb_t60 * fs))
        h = np.zeros(taps_len)
        h[0] = 1.0
        for delay, amp in self.echoes:
            h[int(delay * fs)] += amp
        if self.reverb_t60:
            t = np.arange(taps_len) / fs
            envelope = np.exp(-6.9 * t / self.reverb_t60)  # -60 dB after t60 seconds
            tail = rng.standard_normal(taps_len) * envelope
            # Scale so the diffuse tail carries reverb_level^2 of the direct-path energy.
            h += self.reverb_level * tail / np.sqrt(np.sum(tail**2))
        y = fftconvolve(y, h)[: len(y) + taps_len - 1]

        y = self.gain * y
        signal_power = np.mean(y[np.abs(y) > 1e-6] ** 2) if np.any(np.abs(y) > 1e-6) else 0.0
        y = np.concatenate([np.zeros(int(self.delay * fs)), y, np.zeros(int(self.tail * fs))])

        if self.snr_db is not None and signal_power > 0:
            noise_power = signal_power / (10 ** (self.snr_db / 10))
            y = y + rng.standard_normal(len(y)) * np.sqrt(noise_power)
        if self.hum_level:
            y = y + self.hum_level * np.sin(2 * np.pi * 50 * np.arange(len(y)) / fs)
        return np.clip(y, -1.0, 1.0).astype(np.float32)

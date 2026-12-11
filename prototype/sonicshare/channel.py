"""Simulated speaker -> air -> microphone channel.

Used by the tests and ``simulate.py`` to exercise the receiver against the
impairments a real room adds. It is a sanity check, not a substitute for testing
with two real devices: real speakers, rooms and microphones are messier than any
of these models.

Processing order mirrors the physical path:

    speaker overdrive -> speaker frequency response -> room (echoes + reverb)
    -> distance (gain) -> clock mismatch -> background noise / interference
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import butter, fftconvolve, sosfilt

NOISE_KINDS = ("white", "pink", "babble")


@dataclass
class ChannelModel:
    gain: float = 0.3  # overall attenuation (distance, volume)
    delay: float = 0.4  # seconds of silence before the signal arrives
    tail: float = 0.5  # seconds of silence appended
    snr_db: float | None = 20.0  # noise level relative to received signal power; None = no noise
    noise_kind: str = "white"  # "white", "pink" (more low-frequency energy) or "babble" (speech-like)
    echoes: tuple[tuple[float, float], ...] = ((0.004, 0.5), (0.013, 0.3), (0.031, 0.15))
    reverb_t60: float = 0.0  # seconds; diffuse exponential reverb tail, 0 = off
    reverb_level: float = 0.3
    tilt_hz: float | None = 1500.0  # high-pass corner: small-speaker bass loss
    tilt_order: int = 1  # 1 = gentle (6 dB/octave), 2+ = steeper
    overdrive: float = 0.0  # speaker distortion; 0 = clean, 2-4 = clearly overdriven
    interferer_hz: float | None = None  # a steady tone in the room (fan whine, alarm...)
    interferer_db: float = 0.0  # its level relative to the received signal
    drift_ppm: float = 0.0  # sender/receiver clock mismatch
    hum_level: float = 0.0  # 50 Hz mains hum amplitude
    seed: int = 0

    def apply(self, x: np.ndarray, fs: int) -> np.ndarray:
        if self.noise_kind not in NOISE_KINDS:
            raise ValueError(f"noise_kind must be one of {NOISE_KINDS}")
        rng = np.random.default_rng(self.seed)
        y = np.asarray(x, dtype=np.float64)

        if self.overdrive:
            # Soft clipping, as when a small speaker is driven past its limits.
            y = np.tanh(self.overdrive * y) / np.tanh(self.overdrive)

        if self.tilt_hz:
            y = sosfilt(butter(self.tilt_order, self.tilt_hz, "highpass", fs=fs, output="sos"), y)

        y = self._room(y, fs, rng)
        y = self.gain * y

        if self.drift_ppm:
            # Resample by (1 + ppm): the receiver's clock runs at a different rate.
            factor = 1.0 + self.drift_ppm * 1e-6
            t_new = np.arange(int(len(y) * factor)) / factor
            y = np.interp(t_new, np.arange(len(y)), y)

        active = np.abs(y) > 1e-6
        signal_power = float(np.mean(y[active] ** 2)) if np.any(active) else 0.0
        y = np.concatenate([np.zeros(int(self.delay * fs)), y, np.zeros(int(self.tail * fs))])
        n = len(y)

        if self.snr_db is not None and signal_power > 0:
            noise = self._noise(n, fs, rng)
            y += noise * np.sqrt(signal_power / 10 ** (self.snr_db / 10))
        if self.interferer_hz and signal_power > 0:
            amp = np.sqrt(2 * signal_power * 10 ** (self.interferer_db / 10))
            y += amp * np.sin(2 * np.pi * self.interferer_hz * np.arange(n) / fs + rng.uniform(0, 2 * np.pi))
        if self.hum_level:
            y += self.hum_level * np.sin(2 * np.pi * 50 * np.arange(n) / fs)
        return np.clip(y, -1.0, 1.0).astype(np.float32)

    # ------------------------------------------------------------------ parts

    def _room(self, y: np.ndarray, fs: int, rng: np.random.Generator) -> np.ndarray:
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
        return fftconvolve(y, h)[: len(y) + taps_len - 1]

    def _noise(self, n: int, fs: int, rng: np.random.Generator) -> np.ndarray:
        """Unit-power noise of the requested kind."""
        if self.noise_kind == "white":
            return rng.standard_normal(n)
        if self.noise_kind == "pink":
            # 1/f power spectrum, shaped in the frequency domain.
            spectrum = np.fft.rfft(rng.standard_normal(n))
            f = np.fft.rfftfreq(n, 1 / fs)
            spectrum[1:] /= np.sqrt(f[1:])
            spectrum[0] = 0
            noise = np.fft.irfft(spectrum, n)
            return noise / np.std(noise)
        # "babble": several talkers. Each is noise shaped like the long-term speech
        # spectrum (300-3400 Hz, falling above ~1 kHz) and switched on and off at
        # syllable rate (~4 Hz). It overlaps the data tones, like real conversation.
        sos_band = butter(2, [300, 3400], "bandpass", fs=fs, output="sos")
        sos_tilt = butter(1, 1000, "lowpass", fs=fs, output="sos")
        total = np.zeros(n)
        t = np.arange(n) / fs
        for _ in range(4):
            voice = sosfilt(sos_tilt, sosfilt(sos_band, rng.standard_normal(n))) * 0.7
            voice += sosfilt(sos_band, rng.standard_normal(n)) * 0.3
            rate = rng.uniform(3.0, 5.0)
            # Level dips between syllables and in pauses but never reaches silence:
            # with several people talking the room is rarely quiet.
            syllables = 0.3 + 0.7 * np.clip(np.sin(2 * np.pi * rate * t + rng.uniform(0, 2 * np.pi)), 0, None) ** 2
            pauses = np.where(np.sin(2 * np.pi * rng.uniform(0.1, 0.3) * t + rng.uniform(0, 2 * np.pi)) > -0.5, 1.0, 0.4)
            total += voice * syllables * pauses
        return total / np.std(total)

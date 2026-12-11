"""Modem configuration shared by the sender and the receiver.

Both ends must use the same values (except ``sample_rate``, which is local to each
device: timing is defined in seconds, so a 44.1 kHz sender and a 48 kHz receiver
interoperate).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace


class ConfigError(ValueError):
    """Raised when a modem configuration is physically or logically invalid."""


@dataclass(frozen=True)
class ModemConfig:
    # --- Audio -----------------------------------------------------------------
    sample_rate: int = 48_000
    amplitude: float = 0.8  # peak amplitude of generated audio, 0..1

    # --- Data tones (M-FSK) ----------------------------------------------------
    # tones[i] is the frequency that carries symbol value i (after Gray coding).
    # Two tones = BFSK. 4 or 16 tones = 4-FSK / 16-FSK (2 or 4 bits per symbol).
    tones: tuple[float, ...] = (1000.0, 2000.0)
    symbol_duration: float = 0.020  # seconds; 0.020 s = 50 baud

    # Part of each symbol the detector looks at, as fractions of the symbol.
    # Skipping the start ignores the echo/reverb tail of the previous symbol,
    # which is the dominant source of inter-symbol interference indoors.
    window_start: float = 0.20
    window_end: float = 0.95

    # --- Preamble --------------------------------------------------------------
    # Linear up-chirp: detected with a matched filter, it gives sub-millisecond
    # timing and ~24 dB processing gain, and is unlike speech or steady tones.
    chirp_f_start: float = 800.0
    chirp_f_end: float = 3200.0
    chirp_duration: float = 0.120
    post_chirp_gap: float = 0.030  # silence after the chirp, lets its echo die down

    # After the gap: every tone in order, repeated (lets the receiver learn the
    # per-tone gain of this speaker/room/mic), then the start-of-frame sync word.
    training_repeats: int = 4
    sync_word: int = 0x2DD4
    sync_bits: int = 16

    inter_frame_gap: float = 0.25  # silence between frames (reverb decay)

    # --- Receiver tuning -------------------------------------------------------
    detection_threshold: float = 0.30  # normalised chirp correlation, 0..1
    max_sync_errors: int = 1  # bit errors tolerated in the sync word
    bandpass_margin: float = 300.0  # Hz outside the used band kept by the filter

    # ---------------------------------------------------------------------------

    def __post_init__(self) -> None:
        self.validate()

    @property
    def num_tones(self) -> int:
        return len(self.tones)

    @property
    def bits_per_symbol(self) -> int:
        return int(math.log2(self.num_tones))

    @property
    def baud(self) -> float:
        return 1.0 / self.symbol_duration

    @property
    def raw_bit_rate(self) -> float:
        """Bits per second while data symbols are being sent (excludes preamble)."""
        return self.baud * self.bits_per_symbol

    @property
    def samples_per_symbol(self) -> float:
        return self.symbol_duration * self.sample_rate

    @property
    def chirp_samples(self) -> int:
        return int(round(self.chirp_duration * self.sample_rate))

    @property
    def gap_samples(self) -> int:
        return int(round(self.post_chirp_gap * self.sample_rate))

    @property
    def band(self) -> tuple[float, float]:
        """Lowest and highest frequency the transmitter uses."""
        lo = min(min(self.tones), self.chirp_f_start, self.chirp_f_end)
        hi = max(max(self.tones), self.chirp_f_start, self.chirp_f_end)
        return lo, hi

    def with_sample_rate(self, sample_rate: int) -> "ModemConfig":
        return replace(self, sample_rate=int(sample_rate))

    def validate(self) -> None:
        if self.num_tones not in (2, 4, 16):
            # 1, 2 or 4 bits per symbol divide a byte and the 16-bit sync word evenly.
            raise ConfigError("number of tones must be 2, 4 or 16")
        if len(set(self.tones)) != self.num_tones:
            raise ConfigError("tones must be distinct")
        if not 0 < self.amplitude <= 1:
            raise ConfigError("amplitude must be in (0, 1]")
        if self.symbol_duration <= 0:
            raise ConfigError("symbol_duration must be positive")
        if not 0 <= self.window_start < self.window_end <= 1:
            raise ConfigError("need 0 <= window_start < window_end <= 1")
        nyquist = self.sample_rate / 2
        lo, hi = self.band
        if lo - self.bandpass_margin <= 0 or hi + self.bandpass_margin >= nyquist * 0.95:
            raise ConfigError(
                f"band {lo:.0f}-{hi:.0f} Hz (+/- margin) does not fit sample rate {self.sample_rate}"
            )
        # A Hann-windowed DFT bin is 4/T wide (null to null). Tones closer than half
        # that leak into each other's detector.
        analysis = (self.window_end - self.window_start) * self.symbol_duration
        spacing = min(abs(a - b) for i, a in enumerate(self.tones) for b in self.tones[i + 1 :])
        if spacing < 2.0 / analysis:
            raise ConfigError(
                f"tone spacing {spacing:.0f} Hz is too small for a {analysis * 1000:.1f} ms "
                f"analysis window (need >= {2.0 / analysis:.0f} Hz)"
            )
        if self.sync_bits % self.bits_per_symbol or self.sync_word >> self.sync_bits:
            raise ConfigError("sync word does not fit sync_bits / bits_per_symbol")
        if self.training_repeats < 1:
            raise ConfigError("training_repeats must be >= 1")


def evenly_spaced_tones(f_low: float, spacing: float, count: int) -> tuple[float, ...]:
    """Convenience helper for M-FSK tone plans."""
    return tuple(f_low + i * spacing for i in range(count))

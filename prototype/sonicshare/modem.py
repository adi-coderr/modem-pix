"""M-FSK physical layer: symbol mapping, modulation and per-symbol tone detection.

On-air layout of one frame::

    | chirp | gap | training tones | sync word | packet bytes | (inter-frame gap)
      sync.py       every tone x R   16 bits    header+payload+CRC

Bits are sent MSB first. Each group of ``bits_per_symbol`` bits is Gray-coded and
picks a tone, so confusing two neighbouring tones costs one bit, not several.
With two tones (BFSK) the mapping is simply 0 -> tones[0], 1 -> tones[1].
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal.windows import hann

from .config import ModemConfig
from .sync import make_chirp

# --------------------------------------------------------------------------- bits


def _gray_decode(g: np.ndarray) -> np.ndarray:
    """Inverse of gray(t) = t ^ (t >> 1)."""
    t = np.asarray(g, dtype=np.int64).copy()
    shift = t >> 1
    while shift.any():
        t ^= shift
        shift >>= 1
    return t


def bytes_to_symbols(data: bytes, bits_per_symbol: int) -> np.ndarray:
    """Bytes -> tone indices (Gray coded)."""
    bits = np.unpackbits(np.frombuffer(bytes(data), dtype=np.uint8))
    groups = bits.reshape(-1, bits_per_symbol).astype(np.int64)
    weights = 1 << np.arange(bits_per_symbol - 1, -1, -1)
    values = groups @ weights
    return _gray_decode(values)  # tone index t carries value gray(t)


def symbols_to_bytes(tones: np.ndarray, bits_per_symbol: int) -> bytes:
    """Tone indices (Gray coded) -> bytes. Inverse of :func:`bytes_to_symbols`."""
    tones = np.asarray(tones, dtype=np.int64)
    values = tones ^ (tones >> 1)  # neighbouring tones differ in exactly one bit
    bits = (values[:, None] >> np.arange(bits_per_symbol - 1, -1, -1)) & 1
    return np.packbits(bits.reshape(-1).astype(np.uint8)).tobytes()


def word_to_symbols(word: int, nbits: int, bits_per_symbol: int) -> np.ndarray:
    return bytes_to_symbols(word.to_bytes(nbits // 8, "big"), bits_per_symbol)


def training_symbols(cfg: ModemConfig) -> np.ndarray:
    return np.tile(np.arange(cfg.num_tones), cfg.training_repeats)


def preamble_symbols(cfg: ModemConfig) -> np.ndarray:
    """Training tones followed by the sync word, as tone indices."""
    sync = word_to_symbols(cfg.sync_word, cfg.sync_bits, cfg.bits_per_symbol)
    return np.concatenate([training_symbols(cfg), sync])


def symbols_for_bytes(nbytes: int, cfg: ModemConfig) -> int:
    return nbytes * 8 // cfg.bits_per_symbol


# ---------------------------------------------------------------------- modulator


class Modulator:
    def __init__(self, cfg: ModemConfig):
        self.cfg = cfg
        self._chirp = make_chirp(cfg)

    def _boundaries(self, n_symbols: int) -> np.ndarray:
        return np.round(np.arange(n_symbols + 1) * self.cfg.samples_per_symbol).astype(np.int64)

    def tones_waveform(self, symbols: np.ndarray) -> np.ndarray:
        """Continuous-phase FSK: the phase never jumps, so there are no clicks."""
        cfg = self.cfg
        bounds = self._boundaries(len(symbols))
        freqs = np.repeat(np.asarray(cfg.tones)[symbols], np.diff(bounds))
        phase = 2 * np.pi * np.cumsum(freqs) / cfg.sample_rate
        wave = np.sin(phase)
        ramp = min(int(0.003 * cfg.sample_rate), len(wave) // 2)
        if ramp:
            fade = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, ramp))
            wave[:ramp] *= fade
            wave[-ramp:] *= fade[::-1]
        return wave

    def frame_waveform(self, frame: bytes) -> np.ndarray:
        """Audio for one frame (preamble + packet bytes), float32 in [-1, 1]."""
        cfg = self.cfg
        symbols = np.concatenate([preamble_symbols(cfg), bytes_to_symbols(frame, cfg.bits_per_symbol)])
        wave = np.concatenate(
            [self._chirp, np.zeros(cfg.gap_samples), self.tones_waveform(symbols)]
        )
        return (cfg.amplitude * wave).astype(np.float32)

    def transmission(self, frames: list[bytes], lead_in: float = 0.3) -> tuple[np.ndarray, list[int]]:
        """Audio for a sequence of frames with silence around them.

        Returns the waveform and the sample index at which each frame ends (for
        progress reporting while playing).
        """
        cfg = self.cfg
        gap = np.zeros(int(round(cfg.inter_frame_gap * cfg.sample_rate)), dtype=np.float32)
        parts = [np.zeros(int(round(lead_in * cfg.sample_rate)), dtype=np.float32)]
        ends, pos = [], len(parts[0])
        for frame in frames:
            wave = self.frame_waveform(frame)
            parts += [wave, gap]
            pos += len(wave)
            ends.append(pos)
            pos += len(gap)
        return np.concatenate(parts), ends


def frame_duration(cfg: ModemConfig, frame_bytes: int) -> float:
    """Seconds of audio :meth:`Modulator.frame_waveform` produces for a frame."""
    n_sym = len(preamble_symbols(cfg)) + symbols_for_bytes(frame_bytes, cfg)
    samples = cfg.chirp_samples + cfg.gap_samples + int(round(n_sym * cfg.samples_per_symbol))
    return samples / cfg.sample_rate


# -------------------------------------------------------------------- demodulator


@dataclass(frozen=True)
class Acquisition:
    """Result of fine timing + gain estimation on a frame's training/sync symbols."""

    start: float  # sample index of the first training symbol
    data_start: float  # sample index of the first packet symbol
    gains: np.ndarray  # per-tone received energy learned from the training tones
    purity: float  # mean fraction of energy in the expected tone (1.0 = perfect)
    sync_errors: int


class Demodulator:
    """Non-coherent tone detector.

    For every symbol it takes the central part of the symbol (see
    ``window_start``/``window_end``), applies a Hann window and measures the energy
    at each tone frequency with a single-bin DFT (the same thing a Goertzel filter
    computes). Energies are divided by the per-tone gain learned from the training
    sequence, so a speaker that is 15 dB quieter at 1 kHz than at 2 kHz does not
    bias decisions toward the louder tone.
    """

    def __init__(self, cfg: ModemConfig):
        self.cfg = cfg
        sps = cfg.samples_per_symbol
        self._offset = int(round(cfg.window_start * sps))
        length = int(round((cfg.window_end - cfg.window_start) * sps))
        self._length = length
        n = np.arange(length)
        window = hann(length, sym=False)
        freqs = np.asarray(cfg.tones)[:, None]
        self._basis = (window * np.exp(-2j * np.pi * freqs * n / cfg.sample_rate)).T  # (L, M)
        self._preamble = preamble_symbols(cfg)
        self._n_train = len(training_symbols(cfg))

    # -- low level ---------------------------------------------------------------

    def span(self, n_symbols: int) -> float:
        """Number of samples occupied by ``n_symbols`` symbols."""
        return n_symbols * self.cfg.samples_per_symbol

    def last_sample_needed(self, start: float, n_symbols: int) -> int:
        """Index one past the last sample :meth:`energies` will read."""
        last_start = int(round(start + (n_symbols - 1) * self.cfg.samples_per_symbol))
        return last_start + self._offset + self._length

    def energies(self, x: np.ndarray, start: float, n_symbols: int) -> np.ndarray:
        """Tone energies, shape (n_symbols, num_tones)."""
        starts = np.round(start + np.arange(n_symbols) * self.cfg.samples_per_symbol).astype(np.int64)
        idx = starts[:, None] + self._offset + np.arange(self._length)
        if n_symbols and (idx[0, 0] < 0 or idx[-1, -1] >= len(x)):
            raise IndexError("symbol window outside buffer")
        segments = np.asarray(x, dtype=np.float64)[idx]
        return np.abs(segments @ self._basis) ** 2

    @staticmethod
    def decide(energies: np.ndarray, gains: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Pick the strongest (gain-normalised) tone per symbol.

        Returns (tone indices, confidence in 0..1), where confidence compares the
        best and second-best tones: 1 = unambiguous, 0 = coin toss.
        """
        norm = energies / gains
        order = np.sort(norm, axis=1)
        best, second = order[:, -1], order[:, -2]
        confidence = (best - second) / (best + second + 1e-30)
        return np.argmax(norm, axis=1), confidence

    # -- frame acquisition -------------------------------------------------------

    def acquire(self, x: np.ndarray, nominal_start: float) -> Acquisition | None:
        """Refine symbol timing around ``nominal_start`` and check the sync word.

        The chirp already gives timing to within ~1 ms; this search absorbs the
        residual error (filter group delay, multipath) by trying small offsets and
        keeping the one where the known training+sync tones are cleanest.
        """
        cfg = self.cfg
        sps = cfg.samples_per_symbol
        n_pre = len(self._preamble)
        expected = self._preamble
        best: Acquisition | None = None
        for off in np.arange(-0.25 * sps, 0.25 * sps + 1e-9, sps / 32):
            start = nominal_start + off
            try:
                energy = self.energies(x, start, n_pre)
            except IndexError:
                continue
            train_e = energy[: self._n_train]
            train_sym = expected[: self._n_train]
            gains = np.array(
                [max(train_e[train_sym == k, k].mean(), 1e-20) for k in range(cfg.num_tones)]
            )
            norm = energy / gains
            purity = float(np.mean(norm[np.arange(n_pre), expected] / (norm.sum(axis=1) + 1e-30)))
            decided, _ = self.decide(energy[self._n_train :], gains)
            sync_bits_rx = symbols_to_bytes(decided, cfg.bits_per_symbol)
            sync_errors = bin(
                int.from_bytes(sync_bits_rx, "big") ^ cfg.sync_word
            ).count("1")
            if sync_errors > cfg.max_sync_errors:
                continue
            if best is None or purity > best.purity:
                best = Acquisition(start, start + n_pre * sps, gains, purity, sync_errors)
        return best

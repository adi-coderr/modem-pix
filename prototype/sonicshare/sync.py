"""Chirp preamble: generation and matched-filter detection."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import fftconvolve
from scipy.signal.windows import tukey

from .config import ModemConfig

MIN_RMS = 3e-5  # about -90 dBFS, below any real microphone's noise floor


def _chirp_phase(cfg: ModemConfig) -> np.ndarray:
    n = cfg.chirp_samples
    t = np.arange(n) / cfg.sample_rate
    rate = (cfg.chirp_f_end - cfg.chirp_f_start) / cfg.chirp_duration
    return 2 * np.pi * (cfg.chirp_f_start * t + 0.5 * rate * t * t)


def _chirp_taper(cfg: ModemConfig) -> np.ndarray:
    # Short cosine tapers at both ends avoid clicks (broadband energy) at the edges.
    return tukey(cfg.chirp_samples, alpha=0.1)


def make_chirp(cfg: ModemConfig) -> np.ndarray:
    """Real-valued, tapered linear chirp with unit peak amplitude."""
    return (_chirp_taper(cfg) * np.sin(_chirp_phase(cfg))).astype(np.float32)


@dataclass(frozen=True)
class ChirpDetection:
    index: int  # sample index (in the searched array) where the chirp starts
    score: float  # normalised correlation at the peak, 0..1


class ChirpDetector:
    """Normalised matched filter for the preamble chirp.

    The template is the *analytic* (complex) chirp, so the correlation magnitude
    does not depend on the carrier phase the channel happens to add. The result is
    normalised by the local signal energy: ~1.0 for a clean chirp, ~0.05 for noise,
    independent of volume. That makes one threshold work at any distance.
    """

    def __init__(self, cfg: ModemConfig):
        self.cfg = cfg
        template = _chirp_taper(cfg) * np.exp(1j * _chirp_phase(cfg))
        self.length = len(template)
        self._kernel = np.conj(template[::-1])
        self._template_norm = float(np.linalg.norm(template))
        # After the first threshold crossing, look this far ahead for the true peak.
        self.peak_search = int(round(0.010 * cfg.sample_rate))

    def correlate(self, x: np.ndarray) -> np.ndarray:
        """Normalised correlation for every start position 0 .. len(x)-length."""
        x = np.asarray(x, dtype=np.float64)
        if len(x) < self.length:
            return np.zeros(0)
        corr = np.abs(fftconvolve(x, self._kernel, mode="valid"))
        csum = np.concatenate(([0.0], np.cumsum(x * x)))
        # Energy floor at -90 dBFS RMS: in digital silence (WAV files, simulations)
        # the ratio would otherwise be FFT rounding noise divided by ~zero.
        floor = self.length * MIN_RMS**2
        local_energy = np.maximum(csum[self.length :] - csum[: -self.length], floor)
        denom = np.sqrt(local_energy) * self._template_norm + 1e-12
        # A real sinusoid correlates with an analytic template at 1/sqrt(2) of the
        # Cauchy-Schwarz bound; rescale so a perfect match scores ~1.
        return np.sqrt(2.0) * corr / denom

    def find(self, x: np.ndarray, threshold: float) -> tuple[ChirpDetection | None, int]:
        """Search ``x`` for the first chirp.

        Returns ``(detection, resume)``. If nothing was found (or the peak is not
        fully inside ``x`` yet), ``detection`` is None and every sample before
        ``resume`` can be discarded safely.
        """
        ncc = self.correlate(x)
        if len(ncc) == 0:
            return None, 0
        above = np.flatnonzero(ncc >= threshold)
        if len(above) == 0:
            return None, len(ncc)
        first = int(above[0])
        end = first + self.peak_search
        if end > len(ncc):
            return None, first  # peak may still be arriving
        # Strongest point shortly after the first crossing: the direct path, not
        # a later (weaker or stronger) echo far down the line.
        peak = first + int(np.argmax(ncc[first:end]))
        return ChirpDetection(peak, float(ncc[peak])), peak

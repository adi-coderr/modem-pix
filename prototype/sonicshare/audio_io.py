"""Audio input/output: speaker, microphone and WAV files.

``sounddevice`` (PortAudio) is imported lazily so the DSP code and the test suite
work on machines without an audio stack.
"""

from __future__ import annotations

import queue
from pathlib import Path

import numpy as np
from scipy.io import wavfile


class AudioError(RuntimeError):
    pass


def _sd():
    try:
        import sounddevice
    except (ImportError, OSError) as exc:  # OSError: PortAudio library missing
        raise AudioError(f"audio device support unavailable: {exc}") from exc
    return sounddevice


# ------------------------------------------------------------------------- WAV


def write_wav(path: str | Path, samples: np.ndarray, sample_rate: int) -> None:
    pcm = np.clip(np.asarray(samples, dtype=np.float64), -1.0, 1.0)
    wavfile.write(str(path), sample_rate, (pcm * 32767).astype(np.int16))


def read_wav(path: str | Path) -> tuple[np.ndarray, int]:
    """Read a WAV file as mono float32 in [-1, 1]. Returns (samples, sample_rate)."""
    try:
        rate, data = wavfile.read(str(path))
    except (OSError, ValueError) as exc:
        raise AudioError(f"cannot read {path}: {exc}") from exc
    if data.dtype == np.uint8:
        data = (data.astype(np.float32) - 128) / 128
    elif np.issubdtype(data.dtype, np.integer):
        data = data.astype(np.float32) / np.iinfo(data.dtype).max
    else:
        data = data.astype(np.float32)
    if data.ndim == 2:
        data = data.mean(axis=1)  # downmix stereo
    return data, int(rate)


# ----------------------------------------------------------------- live devices


def list_devices() -> str:
    return str(_sd().query_devices())


def default_sample_rate(device: int | None, kind: str) -> int:
    info = _sd().query_devices(device, kind)
    return int(info["default_samplerate"])


class Player:
    """Non-blocking playback with position tracking and cancel."""

    def __init__(self, samples: np.ndarray, sample_rate: int, device: int | None = None):
        self.samples = np.asarray(samples, dtype=np.float32)
        self.sample_rate = sample_rate
        self.device = device
        self._sd = _sd()

    def start(self) -> None:
        try:
            self._sd.play(self.samples, self.sample_rate, device=self.device)
        except Exception as exc:  # PortAudioError and friends
            raise AudioError(f"cannot start playback: {exc}") from exc

    def position(self) -> int:
        """Samples played so far (approximate)."""
        stream = self._sd.get_stream()
        return int(stream.time * self.sample_rate) if stream else 0

    @property
    def active(self) -> bool:
        stream = self._sd.get_stream()
        return bool(stream and stream.active)

    def stop(self) -> None:
        self._sd.stop()


class Microphone:
    """Context manager that streams mono float32 blocks from an input device."""

    def __init__(self, sample_rate: int, device: int | None = None, block: float = 0.1):
        self.sample_rate = sample_rate
        self.device = device
        self.blocksize = int(sample_rate * block)
        self._queue: queue.Queue[np.ndarray] = queue.Queue()
        self.overflows = 0
        self._stream = None

    def _callback(self, indata, frames, time, status) -> None:  # runs on the audio thread
        if status.input_overflow:
            self.overflows += 1
        self._queue.put(indata[:, 0].copy())

    def __enter__(self) -> "Microphone":
        sd = _sd()
        try:
            self._stream = sd.InputStream(
                samplerate=self.sample_rate, channels=1, dtype="float32",
                blocksize=self.blocksize, device=self.device, callback=self._callback,
            )
            self._stream.start()
        except Exception as exc:
            raise AudioError(
                f"cannot open microphone: {exc}. On macOS, allow microphone access for "
                "your terminal in System Settings > Privacy & Security > Microphone."
            ) from exc
        return self

    def read(self, timeout: float = 1.0) -> np.ndarray | None:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def __exit__(self, *exc) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()

"""Background sender / receiver jobs with pollable status, used by the UI server.

UI-agnostic: the web app (app.py) drives these, and a future desktop or Android
port would mirror the same states. Audio devices are injected (``player_factory``,
``mic_factory``) so the services can be tested without hardware.

Sender states:   idle -> transmitting -> done | cancelled | error
Receiver states: idle -> listening <-> receiving -> complete | stopped | error
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from .audio_io import AudioError, Microphone, Player
from .config import ModemConfig
from .modem import Modulator, frame_duration
from .packet import CRC_SIZE, HEADER_SIZE
from .receiver_engine import EventKind, StreamDecoder
from .transport import DEFAULT_CHUNK, AddResult, Reassembler, new_transfer_id, packetize

FRAME_LEAD_IN = 0.10  # silence before each frame (lets the output device settle)


def estimate_airtime(cfg: ModemConfig, nbytes: int, chunk: int = DEFAULT_CHUNK, repeat: int = 1) -> float:
    """Seconds the sender will play for ``nbytes`` of data (exact, no audio generated)."""
    n_full, rest = divmod(nbytes, chunk)
    payloads = [chunk] * n_full + ([rest] if rest or not n_full else [])
    sizes = [HEADER_SIZE + p + CRC_SIZE for p in payloads] + [HEADER_SIZE + CRC_SIZE]  # + END
    per_round = sum(FRAME_LEAD_IN + frame_duration(cfg, s) + cfg.inter_frame_gap for s in sizes)
    return per_round * repeat


def sniff_mime(data: bytes) -> str:
    """Identify common image formats by their magic bytes."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    try:
        data.decode("utf-8")
        return "text/plain"
    except UnicodeDecodeError:
        return "application/octet-stream"


# ===================================================================== sender


class SenderService:
    def __init__(self, player_factory: Callable[..., Player] = Player, device: int | None = None):
        self._player_factory = player_factory
        self._device = device
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._status: dict = {"state": "idle"}

    def status(self) -> dict:
        with self._lock:
            return dict(self._status)

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, cfg: ModemConfig, data: bytes, chunk: int = DEFAULT_CHUNK, repeat: int = 1) -> dict:
        if self.busy:
            raise RuntimeError("a transmission is already running")
        packets = packetize(data, new_transfer_id(), chunk)  # raises ValueError on bad input
        frames = [p.encode() for p in packets] * repeat
        total = estimate_airtime(cfg, len(data), chunk, repeat)
        with self._lock:
            self._status = {
                "state": "transmitting", "bytes": len(data), "frames_total": len(frames), "frames_sent": 0,
                "elapsed": 0.0, "duration": total, "error": None, "started_at": time.time(),
            }
        self._cancel.clear()
        self._thread = threading.Thread(target=self._run, args=(cfg, frames), daemon=True, name="sender")
        self._thread.start()
        return self.status()

    def cancel(self) -> None:
        self._cancel.set()

    def _update(self, **kw) -> None:
        with self._lock:
            self._status.update(kw)

    def _run(self, cfg: ModemConfig, frames: list[bytes]) -> None:
        modulator = Modulator(cfg)
        lead = np.zeros(int(FRAME_LEAD_IN * cfg.sample_rate), dtype=np.float32)
        gap = np.zeros(int(round(cfg.inter_frame_gap * cfg.sample_rate)), dtype=np.float32)
        done_seconds = 0.0
        try:
            for i, frame in enumerate(frames):
                # Frames are generated and played one at a time, so even a long
                # transfer never holds hours of audio in memory.
                wave = np.concatenate([lead, modulator.frame_waveform(frame), gap])
                player = self._player_factory(wave, cfg.sample_rate, self._device)
                player.start()
                length = len(wave) / cfg.sample_rate
                started = time.monotonic()
                while True:
                    if self._cancel.is_set():
                        player.stop()
                        self._update(state="cancelled")
                        return
                    played = time.monotonic() - started
                    self._update(elapsed=done_seconds + min(played, length))
                    if not player.active and played >= min(0.2, length):
                        break
                    time.sleep(0.05)
                done_seconds += length
                self._update(frames_sent=i + 1, elapsed=done_seconds)
            self._update(state="done")
        except AudioError as exc:
            self._update(state="error", error=str(exc))
        except Exception as exc:  # keep the UI informed instead of dying silently
            self._update(state="error", error=f"unexpected error: {exc}")


# =================================================================== receiver


@dataclass
class _RxState:
    state: str = "idle"
    level_db: float = -120.0
    total: int | None = None
    received: int = 0
    crc_errors: int = 0
    duplicates: int = 0
    missing: list = field(default_factory=list)
    end_seen: bool = False
    quality: float | None = None  # mean decision confidence of the last good packet, 0..1
    error: str | None = None
    warning: str | None = None
    listening_for: float = 0.0
    events: deque = field(default_factory=lambda: deque(maxlen=40))
    data: bytes | None = None


class ReceiverService:
    SILENCE_WARNING_SECONDS = 2.0

    def __init__(self, mic_factory: Callable[..., Microphone] = Microphone, device: int | None = None):
        self._mic_factory = mic_factory
        self._device = device
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._s = _RxState()

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> dict:
        with self._lock:
            s = self._s
            out = {k: getattr(s, k) for k in (
                "state", "level_db", "total", "received", "crc_errors", "duplicates", "missing",
                "end_seen", "quality", "error", "warning", "listening_for")}
            out["events"] = list(s.events)
            if s.data is not None:
                out["result"] = {
                    "bytes": len(s.data), "mime": sniff_mime(s.data),
                    "sha256": hashlib.sha256(s.data).hexdigest(),
                }
            return out

    def data(self) -> bytes | None:
        with self._lock:
            return self._s.data

    def start(self, cfg: ModemConfig) -> dict:
        if self.busy:
            raise RuntimeError("already listening")
        with self._lock:
            self._s = _RxState(state="listening")
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, args=(cfg,), daemon=True, name="receiver")
        self._thread.start()
        return self.status()

    def stop(self) -> None:
        self._stop.set()

    def _event(self, t: float, kind: str, text: str) -> None:
        self._s.events.appendleft({"t": round(t, 2), "kind": kind, "text": text})

    def _run(self, cfg: ModemConfig) -> None:
        decoder, reassembler = StreamDecoder(cfg), Reassembler()
        silent = 0
        started = time.monotonic()
        try:
            with self._mic_factory(cfg.sample_rate, self._device) as mic:
                while not self._stop.is_set():
                    block = mic.read(timeout=0.5)
                    if block is None:
                        continue
                    events = decoder.feed(block)
                    rms = float(np.sqrt(np.mean(np.square(block, dtype=np.float64))))
                    silent = silent + len(block) if not np.any(block) else 0
                    with self._lock:
                        s = self._s
                        s.level_db = 20 * np.log10(rms + 1e-9)
                        s.listening_for = time.monotonic() - started
                        if silent > self.SILENCE_WARNING_SECONDS * cfg.sample_rate:
                            s.warning = ("The microphone is returning pure silence. Allow microphone access "
                                         "for the app that started SonicShare (macOS: System Settings > "
                                         "Privacy & Security > Microphone), then restart it.")
                        elif silent == 0:
                            s.warning = None
                        for ev in events:
                            self._handle(ev, reassembler)
                        s.state = "receiving" if decoder.busy else "listening"
                        if reassembler.complete:
                            s.data = reassembler.data()
                            s.state = "complete"
                            self._event(decoder.samples_seen / cfg.sample_rate, "done",
                                        f"Transfer complete: {len(s.data)} bytes")
                            return
            with self._lock:
                self._s.state = "stopped"
        except AudioError as exc:
            with self._lock:
                self._s.state, self._s.error = "error", str(exc)
        except Exception as exc:
            with self._lock:
                self._s.state, self._s.error = "error", f"unexpected error: {exc}"

    def _handle(self, ev, reassembler: Reassembler) -> None:
        """Apply one decoder event to the state. Caller holds the lock."""
        s = self._s
        if ev.kind == EventKind.PREAMBLE:
            self._event(ev.time, "signal", "Signal detected, decoding packet…")
            return
        if ev.kind == EventKind.CRC_ERROR:
            s.crc_errors += 1
            self._event(ev.time, "error", "Packet corrupted (CRC mismatch), discarded")
            return
        if ev.kind != EventKind.PACKET:
            self._event(ev.time, "warn", f"Not a valid frame ({ev.detail})")
            return
        result = reassembler.add(ev.packet)
        s.total, s.received, s.duplicates = reassembler.total, reassembler.received, reassembler.duplicates
        s.end_seen, s.missing = reassembler.end_seen, reassembler.missing if reassembler.end_seen else []
        s.quality = ev.confidence
        pkt = ev.packet
        if result == AddResult.NEW:
            self._event(ev.time, "ok", f"Packet {pkt.seq + 1} of {pkt.total} received ({len(pkt.payload)} B)")
        elif result == AddResult.DUPLICATE:
            self._event(ev.time, "info", f"Packet {pkt.seq + 1} received again (duplicate)")
        elif result == AddResult.END:
            text = "End of transmission"
            if not reassembler.complete:
                text += f": missing packet(s) {', '.join(str(m + 1) for m in reassembler.missing)}"
            self._event(ev.time, "info" if reassembler.complete else "warn", text)
        else:
            self._event(ev.time, "warn", f"Packet ignored ({result.value})")

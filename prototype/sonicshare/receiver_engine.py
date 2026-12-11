"""Streaming frame decoder.

Feed it audio in chunks of any size (live microphone blocks or a whole WAV file);
it returns events as frames are found and decoded::

    SEARCHING --chirp found--> ACQUIRING --sync ok--> read header --> read frame
        ^                          |                     |               |
        +------ sync/header fail --+---------------------+--- CRC ok/fail+

Every frame carries its own preamble, so timing is re-established per packet. This
keeps clock drift between two phones (tens of ppm) from accumulating over a long
transfer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

import numpy as np
from scipy.signal import butter, sosfilt, sosfilt_zi

from .config import ModemConfig
from .modem import Acquisition, Demodulator, symbols_for_bytes, symbols_to_bytes
from .packet import HEADER_SIZE, MAX_PAYLOAD, CRCError, Packet, PacketError, parse_header
from .sync import ChirpDetector


class EventKind(str, Enum):
    PREAMBLE = "preamble"  # chirp detected, frame decoding started
    PACKET = "packet"  # frame decoded, CRC valid
    CRC_ERROR = "crc_error"  # frame decoded, CRC invalid (corrupted)
    SYNC_FAILED = "sync_failed"  # chirp-like sound but no valid sync word
    HEADER_ERROR = "header_error"  # sync ok but header unusable


@dataclass
class FrameEvent:
    kind: EventKind
    time: float  # seconds since the decoder started (position of the chirp)
    packet: Packet | None = None
    chirp_score: float = 0.0
    purity: float = 0.0  # preamble tone purity, 0..1
    confidence: float = 0.0  # mean per-symbol decision confidence in the frame, 0..1
    detail: str = ""
    # Diagnostics: confidence of every packet symbol, and when the first one starts.
    confidences: np.ndarray | None = field(default=None, repr=False)
    data_time: float = 0.0


@dataclass
class _Pending:
    chirp_index: int  # absolute sample index of the chirp start
    chirp_score: float
    acquisition: Acquisition | None = None
    frame_bytes: int | None = None  # set once the header is decoded
    announced: bool = False


class StreamDecoder:
    def __init__(self, cfg: ModemConfig):
        self.cfg = cfg
        self.detector = ChirpDetector(cfg)
        self.demod = Demodulator(cfg)
        lo, hi = cfg.band
        # Band-pass the input: removes hum, rumble, handling noise and hiss outside
        # the band in use. Causal filtering so it can run on a live stream.
        self._sos = butter(
            4, [lo - cfg.bandpass_margin, hi + cfg.bandpass_margin],
            btype="bandpass", fs=cfg.sample_rate, output="sos",
        )
        self._zi = sosfilt_zi(self._sos) * 0.0
        self._buf = np.zeros(0, dtype=np.float64)
        self._buf_start = 0  # absolute sample index of _buf[0]
        self._pending: _Pending | None = None
        self.samples_seen = 0

    # ------------------------------------------------------------------ public

    def feed(self, samples: np.ndarray) -> list[FrameEvent]:
        samples = np.asarray(samples, dtype=np.float64).reshape(-1)
        if samples.size == 0:
            return []
        filtered, self._zi = sosfilt(self._sos, samples, zi=self._zi)
        self._buf = np.concatenate([self._buf, filtered])
        self.samples_seen += samples.size
        events: list[FrameEvent] = []
        while self._step(events):
            pass
        return events

    @property
    def busy(self) -> bool:
        """True while a frame is being received."""
        return self._pending is not None

    # ---------------------------------------------------------------- internals

    def _rel(self, absolute: float) -> float:
        return absolute - self._buf_start

    def _drop_until(self, absolute: int) -> None:
        cut = int(absolute) - self._buf_start
        if cut > 0:
            self._buf = self._buf[cut:]
            self._buf_start += cut

    def _time(self, absolute: float) -> float:
        return absolute / self.cfg.sample_rate

    def _abandon(self, events: list[FrameEvent], kind: EventKind, detail: str, **kw) -> bool:
        p = self._pending
        events.append(FrameEvent(kind, self._time(p.chirp_index), chirp_score=p.chirp_score, detail=detail, **kw))
        # Resume searching right after this chirp: if the header lied about the
        # length we must not skip over the next frame.
        self._drop_until(p.chirp_index + self.detector.length)
        self._pending = None
        return True

    def _step(self, events: list[FrameEvent]) -> bool:
        """Advance the state machine once. Returns True if progress was made."""
        if self._pending is None:
            return self._search(events)
        return self._decode(events)

    def _search(self, events: list[FrameEvent]) -> bool:
        det, resume = self.detector.find(self._buf, self.cfg.detection_threshold)
        if det is None:
            self._drop_until(self._buf_start + resume)
            return False
        self._pending = _Pending(self._buf_start + det.index, det.score)
        return True

    def _decode(self, events: list[FrameEvent]) -> bool:
        cfg, demod, p = self.cfg, self.demod, self._pending
        sps = cfg.samples_per_symbol
        if not p.announced:
            events.append(FrameEvent(EventKind.PREAMBLE, self._time(p.chirp_index), chirp_score=p.chirp_score))
            p.announced = True

        if p.acquisition is None:
            nominal = self._rel(p.chirp_index + self.detector.length + cfg.gap_samples)
            n_pre = len(demod._preamble)
            # Enough audio for the widest timing offset acquire() will try.
            needed = demod.last_sample_needed(nominal + 0.25 * sps, n_pre)
            if len(self._buf) < needed:
                return False
            acq = demod.acquire(self._buf, nominal)
            if acq is None:
                return self._abandon(events, EventKind.SYNC_FAILED, "sync word not found")
            p.acquisition = Acquisition(
                acq.start + self._buf_start, acq.data_start + self._buf_start,
                acq.gains, acq.purity, acq.sync_errors,
            )

        acq = p.acquisition
        data_start = self._rel(acq.data_start)

        if p.frame_bytes is None:
            n_hdr = symbols_for_bytes(HEADER_SIZE, cfg)
            if len(self._buf) < demod.last_sample_needed(data_start, n_hdr):
                return False
            tones, _ = demod.decide(demod.energies(self._buf, data_start, n_hdr), acq.gains)
            try:
                header = parse_header(symbols_to_bytes(tones, cfg.bits_per_symbol))
            except PacketError as exc:
                return self._abandon(events, EventKind.HEADER_ERROR, str(exc), purity=acq.purity)
            if header.payload_len > MAX_PAYLOAD:  # cannot happen with a 1-byte field; kept for safety
                return self._abandon(events, EventKind.HEADER_ERROR, "payload too long", purity=acq.purity)
            p.frame_bytes = header.packet_size

        n_sym = symbols_for_bytes(p.frame_bytes, cfg)
        end = demod.last_sample_needed(data_start, n_sym)
        if len(self._buf) < end:
            return False
        tones, conf = demod.decide(demod.energies(self._buf, data_start, n_sym), acq.gains)
        raw = symbols_to_bytes(tones, cfg.bits_per_symbol)
        common = dict(
            purity=acq.purity, confidence=float(conf.mean()),
            confidences=conf, data_time=self._time(acq.data_start),
        )
        try:
            packet = Packet.decode(raw)
        except CRCError:
            return self._abandon(events, EventKind.CRC_ERROR, "CRC mismatch", **common)
        except PacketError as exc:
            return self._abandon(events, EventKind.HEADER_ERROR, str(exc), **common)

        events.append(FrameEvent(
            EventKind.PACKET, self._time(p.chirp_index), packet=packet, chirp_score=p.chirp_score, **common
        ))
        self._drop_until(int(acq.data_start + n_sym * sps))
        self._pending = None
        return True

"""End-to-end simulation: sender -> simulated room -> streaming receiver.

Everything here runs the production code paths (Modulator, StreamDecoder,
Reassembler); only the air between the devices is simulated by
:class:`~sonicshare.channel.ChannelModel`.

Scenarios come in two kinds:

* **core**: conditions the app must handle. All core scenarios passing is the
  bar for "working in simulation".
* **stress**: conditions chosen to find the breaking point. Failures here are
  expected and informative, not bugs.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field, replace

import numpy as np

from .channel import ChannelModel
from .config import ModemConfig
from .modem import Modulator
from .receiver_engine import EventKind, FrameEvent, StreamDecoder
from .transport import DEFAULT_CHUNK, Reassembler, packetize

BLOCK_SECONDS = 0.1  # receiver is fed in 100 ms blocks, like a live microphone


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    channel: ChannelModel
    core: bool = True


_NO_ECHO: tuple = ()

SCENARIOS: tuple[Scenario, ...] = (
    # ---- core: must work -------------------------------------------------------
    Scenario("ideal", "Perfect channel: no noise, echo or distortion (sanity check)",
             ChannelModel(gain=0.5, snr_db=None, echoes=_NO_ECHO, tilt_hz=None)),
    Scenario("quiet-room", "Quiet room, phones 30 cm apart",
             ChannelModel(gain=0.4, snr_db=25, noise_kind="pink", echoes=((0.002, 0.3), (0.009, 0.15)),
                          reverb_t60=0.25, reverb_level=0.2, tilt_hz=600, tilt_order=2, drift_ppm=20)),
    Scenario("living-room", "Furnished room, 1 m apart, normal background noise",
             ChannelModel(gain=0.15, snr_db=15, noise_kind="pink", reverb_t60=0.5, reverb_level=0.35,
                          tilt_hz=800, tilt_order=2, drift_ppm=50)),
    Scenario("phone-speaker", "Tiny phone speaker: no bass, overdriven at full volume",
             ChannelModel(gain=0.3, snr_db=20, noise_kind="pink", reverb_t60=0.3, tilt_hz=1200,
                          tilt_order=3, overdrive=3.0, drift_ppm=50)),
    Scenario("people-talking", "Conversation nearby (speech-like noise, 6 dB below the signal)",
             ChannelModel(gain=0.2, snr_db=6, noise_kind="babble", reverb_t60=0.4, tilt_hz=800,
                          tilt_order=2, drift_ppm=50)),
    Scenario("fan-whine", "Steady 1.5 kHz whine between the data tones, as loud as the signal",
             ChannelModel(gain=0.2, snr_db=20, noise_kind="pink", reverb_t60=0.3, interferer_hz=1500,
                          interferer_db=0.0, drift_ppm=50)),
    Scenario("cheap-clocks", "Badly mismatched sample clocks (200 ppm) in a living room",
             ChannelModel(gain=0.15, snr_db=15, noise_kind="pink", reverb_t60=0.5, reverb_level=0.35,
                          tilt_hz=800, tilt_order=2, drift_ppm=200)),
    # ---- stress: find the limits ----------------------------------------------
    Scenario("noisy-cafe", "Busy café: loud conversation (0 dB) and long reverb",
             ChannelModel(gain=0.1, snr_db=0, noise_kind="babble", reverb_t60=0.8, reverb_level=0.5,
                          tilt_hz=800, tilt_order=2, drift_ppm=50), core=False),
    Scenario("far-away", "3 m apart in a hard-walled room: weak signal, strong reverb",
             ChannelModel(gain=0.03, snr_db=3, noise_kind="pink", reverb_t60=1.0, reverb_level=0.7,
                          tilt_hz=800, tilt_order=2, drift_ppm=50), core=False),
    Scenario("whine-on-tone", "Steady whine exactly on the 2 kHz data tone, as loud as the signal",
             ChannelModel(gain=0.2, snr_db=20, noise_kind="pink", reverb_t60=0.3, interferer_hz=2000,
                          interferer_db=0.0, drift_ppm=50), core=False),
    # Timing is re-acquired per frame, so drift only accumulates within one frame:
    # a 16.6 s frame (64-byte payload with error-correction parity, 50 baud) tolerates
    # roughly +/-600 ppm (half a symbol of slip). Real
    # phone clocks are within ~50 ppm; 2000 ppm is deliberately past the limit.
    Scenario("extreme-drift", "Extreme clock mismatch (2000 ppm), far beyond real hardware",
             ChannelModel(gain=0.3, snr_db=20, drift_ppm=2000), core=False),
)

SCENARIO_BY_NAME = {s.name: s for s in SCENARIOS}


@dataclass
class TrialResult:
    exact: bool  # every byte delivered and SHA-256 matches (after any resend rounds)
    sent_frames: int
    good_frames: int  # frames decoded with a valid CRC
    crc_errors: int
    sync_failures: int
    missing: list[int]
    airtime: float  # seconds of audio the sender produced
    confidences: list[float]  # mean decision confidence of each decoded frame
    first_pass_exact: bool = False  # complete after the first round, without resends
    rounds: int = 1  # rounds used (1 = no resend needed)
    events: list[FrameEvent] = field(repr=False, default_factory=list)
    tx: np.ndarray | None = field(repr=False, default=None)
    rx: np.ndarray | None = field(repr=False, default=None)


@dataclass
class ScenarioResult:
    scenario: Scenario
    trials: list[TrialResult]

    @property
    def successes(self) -> int:
        return sum(t.exact for t in self.trials)

    @property
    def passed(self) -> bool:
        return self.successes == len(self.trials)

    @property
    def first_pass_successes(self) -> int:
        return sum(t.first_pass_exact for t in self.trials)

    @property
    def max_rounds_used(self) -> int:
        return max(t.rounds for t in self.trials)

    @property
    def packet_error_rate(self) -> float:
        """First-round frames lost or unrepairable / frames sent."""
        sent = sum(t.sent_frames for t in self.trials)
        return 1.0 - sum(t.good_frames for t in self.trials) / sent if sent else math.nan

    @property
    def mean_confidence(self) -> float:
        values = [c for t in self.trials for c in t.confidences]
        return float(np.mean(values)) if values else math.nan


def _decode(cfg: ModemConfig, rx: np.ndarray) -> list[FrameEvent]:
    decoder, events = StreamDecoder(cfg), []
    block = int(cfg.sample_rate * BLOCK_SECONDS)
    for i in range(0, len(rx), block):
        events += decoder.feed(rx[i : i + block])
    return events


def run_trial(
    cfg: ModemConfig,
    data: bytes,
    channel: ChannelModel,
    chunk: int = DEFAULT_CHUNK,
    keep_audio: bool = False,
    max_rounds: int = 1,
) -> TrialResult:
    """Send ``data`` through ``channel``; with ``max_rounds`` > 1, resend what is missing.

    Resend rounds model the app's NACK protocol: after each round the sender learns
    the missing packets and sends only those (plus END) through the same room with
    fresh noise. The short reply frame itself is assumed to get through.
    """
    packets = packetize(data, 0x5157, chunk)
    tx, _ = Modulator(cfg).transmission([p.encode() for p in packets])
    rx = channel.apply(tx, cfg.sample_rate)
    events = _decode(cfg, rx)
    reassembler = Reassembler()
    for ev in events:
        if ev.kind == EventKind.PACKET:
            reassembler.add(ev.packet)
    first_pass = reassembler.complete
    count = lambda kind: sum(e.kind == kind for e in events)  # noqa: E731
    stats = dict(
        sent_frames=len(packets),
        good_frames=count(EventKind.PACKET),
        crc_errors=count(EventKind.CRC_ERROR),
        sync_failures=count(EventKind.SYNC_FAILED) + count(EventKind.HEADER_ERROR),
        confidences=[e.confidence for e in events if e.kind == EventKind.PACKET],
    )

    rounds = 1
    while not reassembler.complete and rounds < max_rounds:
        missing = reassembler.missing if reassembler.total is not None else list(range(len(packets) - 1))
        again = [packets[s] for s in missing] + [packets[-1]]
        tx2, _ = Modulator(cfg).transmission([p.encode() for p in again])
        rx2 = replace(channel, seed=(channel.seed or 0) * 7919 + rounds).apply(tx2, cfg.sample_rate)
        for ev in _decode(cfg, rx2):
            if ev.kind == EventKind.PACKET:
                reassembler.add(ev.packet)
        rounds += 1

    exact = reassembler.complete and hashlib.sha256(reassembler.data()).digest() == hashlib.sha256(data).digest()
    return TrialResult(
        exact=exact,
        missing=reassembler.missing if reassembler.total is not None else list(range(len(packets) - 1)),
        airtime=len(tx) / cfg.sample_rate,
        first_pass_exact=first_pass,
        rounds=rounds,
        events=events,
        tx=tx if keep_audio else None,
        rx=rx if keep_audio else None,
        **stats,
    )


def run_scenario(
    cfg: ModemConfig,
    data: bytes,
    scenario: Scenario,
    trials: int = 5,
    chunk: int = DEFAULT_CHUNK,
    seed: int = 0,
    keep_first_audio: bool = False,
    max_rounds: int = 1,
) -> ScenarioResult:
    """Run ``trials`` independent trials (different random noise/reverb each time)."""
    results = []
    for i in range(trials):
        channel = replace(scenario.channel, seed=seed * 1000 + i)
        results.append(run_trial(cfg, data, channel, chunk, keep_audio=keep_first_audio and i == 0,
                                 max_rounds=max_rounds))
    return ScenarioResult(scenario, results)


def snr_sweep(
    cfg: ModemConfig,
    data: bytes,
    snrs: list[float],
    noise_kind: str = "white",
    trials: int = 5,
    chunk: int = DEFAULT_CHUNK,
    seed: int = 0,
    max_rounds: int = 1,
) -> list[tuple[float, ScenarioResult]]:
    """Success rate vs noise level, in an otherwise ordinary living room."""
    base = SCENARIO_BY_NAME["living-room"].channel
    out = []
    for snr in snrs:
        sc = Scenario(f"snr{snr:+.0f}", f"living room, {noise_kind} noise at {snr:+.0f} dB",
                      replace(base, snr_db=snr, noise_kind=noise_kind))
        out.append((snr, run_scenario(cfg, data, sc, trials, chunk, seed, max_rounds=max_rounds)))
    return out

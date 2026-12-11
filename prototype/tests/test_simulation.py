"""The simulator itself: channel options work and the core scenarios pass."""

from dataclasses import dataclass, replace

import numpy as np
import pytest

from sonicshare.channel import NOISE_KINDS, ChannelModel
from sonicshare.config import ModemConfig
from sonicshare.simulation import SCENARIO_BY_NAME, SCENARIOS, run_scenario, run_trial

DATA = b"simulator smoke test payload"


@pytest.mark.parametrize("kind", NOISE_KINDS)
def test_noise_kinds_have_requested_snr(kind):
    fs = 48_000
    tone = 0.5 * np.sin(2 * np.pi * 1000 * np.arange(fs) / fs)
    ch = ChannelModel(gain=1.0, delay=0, tail=0, echoes=(), tilt_hz=None, snr_db=10, noise_kind=kind)
    rx = ch.apply(tone, fs).astype(np.float64)
    noise_power = np.mean((rx - tone) ** 2)
    assert 10 * np.log10(np.mean(tone**2) / noise_power) == pytest.approx(10, abs=0.5)


def test_channel_is_reproducible_per_seed():
    x = np.sin(np.arange(10_000) / 7.0)
    a = ChannelModel(seed=3, reverb_t60=0.2).apply(x, 48_000)
    b = ChannelModel(seed=3, reverb_t60=0.2).apply(x, 48_000)
    c = ChannelModel(seed=4, reverb_t60=0.2).apply(x, 48_000)
    assert np.array_equal(a, b) and not np.array_equal(a, c)


@pytest.mark.parametrize("scenario", [s for s in SCENARIOS if s.core], ids=lambda s: s.name)
def test_core_scenarios_pass(scenario):
    result = run_scenario(ModemConfig(), DATA, scenario, trials=2)
    assert result.passed, f"{scenario.name}: {result.successes}/2"


def test_on_tone_interference_is_detected_not_silently_wrong():
    # The receiver may fail here, but it must never deliver wrong data.
    for seed in range(3):
        channel = replace(SCENARIO_BY_NAME["whine-on-tone"].channel, seed=seed)
        trial = run_trial(ModemConfig(), DATA, channel)
        assert trial.exact or trial.missing


@dataclass
class _LoseFirstRoundPacket(ChannelModel):
    """Clean room, except the first round's second packet is wiped out."""

    def apply(self, x, sample_rate):
        y = super().apply(x, sample_rate)
        if self.seed == 0:  # resend rounds use other seeds
            y = y.copy()
            y[int(18 * sample_rate): int(26 * sample_rate)] = 0.0
        return y


def test_resend_rounds_recover_a_lost_packet():
    cfg = ModemConfig()
    data = bytes(range(150))
    channel = _LoseFirstRoundPacket(gain=0.5, snr_db=None, echoes=(), tilt_hz=None, seed=0)
    one = run_trial(cfg, data, channel, chunk=64, max_rounds=1)
    assert not one.exact and one.missing == [1]
    more = run_trial(cfg, data, channel, chunk=64, max_rounds=3)
    assert more.exact and not more.first_pass_exact and more.rounds == 2

"""Command-line options shared by sender.py, receiver.py and simulate.py.

Sender and receiver must be started with the same modem options.
"""

from __future__ import annotations

import argparse

from .config import ConfigError, ModemConfig


def add_modem_args(parser: argparse.ArgumentParser) -> None:
    g = parser.add_argument_group("modem (must match on both ends)")
    g.add_argument("--tones", default="1000,2000",
                   help="comma-separated tone frequencies in Hz; 2 = BFSK, 4/16 = M-FSK (default: 1000,2000)")
    g.add_argument("--baud", type=float, default=50.0, help="symbols per second (default: 50)")
    g.add_argument("--sample-rate", type=int, default=None,
                   help="local audio sample rate (default: 48000, or the WAV file's rate)")
    g.add_argument("--volume", type=float, default=0.8, help="sender output amplitude 0..1 (default: 0.8)")


def modem_config(args: argparse.Namespace, sample_rate: int | None = None) -> ModemConfig:
    try:
        tones = tuple(float(t) for t in args.tones.split(","))
    except ValueError:
        raise SystemExit(f"invalid --tones value: {args.tones!r}")
    rate = sample_rate or args.sample_rate or 48_000
    try:
        return ModemConfig(
            sample_rate=rate, tones=tones, symbol_duration=1.0 / args.baud, amplitude=args.volume,
        )
    except ConfigError as exc:
        raise SystemExit(f"invalid modem settings: {exc}")

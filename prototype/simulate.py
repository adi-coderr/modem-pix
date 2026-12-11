#!/usr/bin/env python3
"""Run sender -> simulated room -> receiver in software and report the result.

A quick way to see how modem settings behave under noise, echo and clock drift
before trying them on real devices. Simulation results are NOT a measurement of
real-world performance.

Examples:
    python simulate.py --message "Hello" --snr 0 --reverb 0.5
    python simulate.py --sweep-snr            # packet success vs noise level
"""

from __future__ import annotations

import argparse
import sys

from sonicshare.channel import ChannelModel
from sonicshare.cli_common import add_modem_args, modem_config
from sonicshare.modem import Modulator
from sonicshare.receiver_engine import EventKind, StreamDecoder
from sonicshare.transport import Reassembler, packetize


def run_once(cfg, data: bytes, chunk: int, channel: ChannelModel) -> tuple[int, int, bool, float]:
    packets = packetize(data, 0x5157, chunk)
    wave, _ = Modulator(cfg).transmission([p.encode() for p in packets])
    rx = channel.apply(wave, cfg.sample_rate)
    decoder, reassembler = StreamDecoder(cfg), Reassembler()
    ok = 0
    for i in range(0, len(rx), cfg.sample_rate // 10):
        for ev in decoder.feed(rx[i : i + cfg.sample_rate // 10]):
            if ev.kind == EventKind.PACKET:
                ok += 1
                reassembler.add(ev.packet)
    exact = reassembler.complete and reassembler.data() == data
    return ok, len(packets), exact, len(wave) / cfg.sample_rate


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--message", "-m", default="The quick brown fox jumps over the lazy dog. 0123456789")
    p.add_argument("--chunk", type=int, default=64)
    p.add_argument("--snr", type=float, default=10.0, help="wideband SNR in dB")
    p.add_argument("--reverb", type=float, default=0.3, help="reverb T60 in seconds (0 = off)")
    p.add_argument("--drift", type=float, default=50.0, help="clock mismatch in ppm")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--sweep-snr", action="store_true", help="sweep SNR from +10 to -20 dB")
    add_modem_args(p)
    args = p.parse_args()
    cfg = modem_config(args)
    data = args.message.encode()

    snrs = range(10, -21, -3) if args.sweep_snr else [args.snr]
    print(f"{cfg.num_tones}-FSK {cfg.tones} Hz @ {cfg.baud:g} baud, {len(data)} bytes, "
          f"reverb T60 {args.reverb}s, drift {args.drift} ppm")
    for snr in snrs:
        ch = ChannelModel(snr_db=snr, reverb_t60=args.reverb, drift_ppm=args.drift, seed=args.seed)
        ok, total, exact, airtime = run_once(cfg, data, args.chunk, ch)
        print(f"  SNR {snr:+5.1f} dB: {ok}/{total} packets, data exact: {exact}, air time {airtime:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())

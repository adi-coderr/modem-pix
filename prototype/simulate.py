#!/usr/bin/env python3
"""SonicShare simulator: is the modem working?

Runs the real sender and receiver code with a simulated room between them,
across a set of scenarios, several times each with different random noise, and
prints a verdict. Simulation is a sanity check; it does NOT measure real-world
performance. Real devices come next.

Examples:
    python simulate.py                                   # full scenario suite + verdict
    python simulate.py --list                            # describe the scenarios
    python simulate.py -s living-room --plot --audio     # one scenario, with figure + WAVs
    python simulate.py --file photo_small.jpg -s quiet-room
    python simulate.py --sweep --noise babble --plot     # success rate vs noise level
    python simulate.py --baud 100                        # try other modem settings
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import time
from pathlib import Path

from sonicshare.audio_io import write_wav
from sonicshare.channel import NOISE_KINDS
from sonicshare.cli_common import add_modem_args, modem_config
from sonicshare.simulation import SCENARIO_BY_NAME, SCENARIOS, ScenarioResult, run_scenario, snr_sweep
from sonicshare.transport import DEFAULT_CHUNK

DEFAULT_MESSAGE = "The quick brown fox jumps over the lazy dog. 0123456789"
MAX_BYTES = 2048  # longer inputs mean many minutes of simulated audio and lots of memory


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = p.add_mutually_exclusive_group()
    src.add_argument("--message", "-m", help=f"text to send (default: {DEFAULT_MESSAGE!r})")
    src.add_argument("--file", "-f", type=Path, help=f"send this file's bytes (max {MAX_BYTES} B)")
    p.add_argument("--scenario", "-s", action="append", choices=list(SCENARIO_BY_NAME),
                   help="run only this scenario (repeatable); default: all")
    p.add_argument("--list", action="store_true", help="list scenarios and exit")
    p.add_argument("--trials", "-n", type=int, default=5, help="trials per scenario (default: 5)")
    p.add_argument("--seed", type=int, default=0, help="random seed (change to get different noise)")
    p.add_argument("--chunk", type=int, default=DEFAULT_CHUNK, help="payload bytes per packet")
    p.add_argument("--rounds", type=int, default=4,
                   help="max send rounds: 1 = one pass only; >1 resends missing packets like the app (default: 4)")
    p.add_argument("--sweep", action="store_true", help="success rate vs SNR instead of scenarios")
    p.add_argument("--noise", choices=NOISE_KINDS, default="white", help="noise type for --sweep")
    p.add_argument("--plot", action="store_true", help="save diagnostic figures (needs matplotlib)")
    p.add_argument("--audio", action="store_true", help="save sent/received WAVs to listen to")
    p.add_argument("--out", type=Path, default=Path("sim_output"), help="folder for figures/WAVs")
    add_modem_args(p)
    return p.parse_args()


def load_data(args: argparse.Namespace) -> bytes:
    if args.file:
        try:
            data = args.file.read_bytes()
        except OSError as exc:
            raise SystemExit(f"error: cannot read {args.file}: {exc}")
        if len(data) > MAX_BYTES:
            raise SystemExit(
                f"error: {args.file} is {len(data)} bytes; the simulator accepts up to {MAX_BYTES} "
                f"(at ~40 bit/s that is already ~7 minutes of audio per trial)"
            )
        return data
    return (args.message if args.message is not None else DEFAULT_MESSAGE).encode("utf-8")


def fmt_row(r: ScenarioResult) -> str:
    n = len(r.trials)
    mark = "PASS" if r.passed else ("FAIL" if r.scenario.core else "fail")
    conf = f"{r.mean_confidence:.2f}" if r.mean_confidence == r.mean_confidence else "  - "
    crc = sum(t.crc_errors for t in r.trials)
    sync = sum(t.sync_failures for t in r.trials)
    return (f"  {mark}  {r.scenario.name:<15} {r.successes:>2}/{n:<2}  {r.first_pass_successes:>2}/{n:<2}  "
            f"{r.max_rounds_used:>3}  {r.packet_error_rate:>6.1%}  {conf:>5}  {crc:>4} {sync:>5}   {r.scenario.description}")


def save_artifacts(args, cfg, result: ScenarioResult) -> None:
    trial = result.trials[0]
    args.out.mkdir(parents=True, exist_ok=True)
    name = result.scenario.name
    if args.audio:
        write_wav(args.out / f"{name}_sent.wav", trial.tx, cfg.sample_rate)
        write_wav(args.out / f"{name}_received.wav", trial.rx, cfg.sample_rate)
        print(f"        audio : {args.out / f'{name}_sent.wav'}, {args.out / f'{name}_received.wav'}")
    if args.plot:
        from sonicshare.sim_plots import plot_trial

        path = args.out / f"{name}.png"
        plot_trial(cfg, trial, path, f"{name}: {result.scenario.description}")
        print(f"        figure: {path}")


def run_suite(args, cfg, data: bytes) -> int:
    scenarios = [SCENARIO_BY_NAME[n] for n in args.scenario] if args.scenario else list(SCENARIOS)
    print("  result scenario       ok/n  1st/n  rnd  pkt err  conf   lost  sync   description")
    results: list[ScenarioResult] = []
    for sc in scenarios:
        r = run_scenario(cfg, data, sc, args.trials, args.chunk, args.seed,
                         keep_first_audio=args.plot or args.audio, max_rounds=args.rounds)
        results.append(r)
        print(fmt_row(r), flush=True)
        if args.plot or args.audio:
            save_artifacts(args, cfg, r)

    core = [r for r in results if r.scenario.core]
    stress = [r for r in results if not r.scenario.core]
    print()
    print(f"  ok/n     = trials where the data arrived byte-for-byte (SHA-256 verified), within {args.rounds} round(s)")
    print("  1st/n    = trials complete after the first round, before any resend;  rnd = most rounds used")
    print("  pkt err  = first-round frames lost or too damaged to repair / frames sent")
    print("  conf     = mean symbol confidence;  lost = frames beyond repair;  sync = frames not acquired")
    print()
    if not core:
        print(f"Stress scenarios passed: {sum(r.passed for r in stress)}/{len(stress)}")
        return 0
    failed = [r.scenario.name for r in core if not r.passed]
    if failed:
        print(f"VERDICT: NOT WORKING. Core scenario(s) failed: {', '.join(failed)}")
    else:
        print(f"VERDICT: WORKING in simulation. All {len(core)} core scenarios delivered the data "
              f"byte-for-byte in every trial.")
    if stress:
        print(f"Stress scenarios (limits, failures expected): {sum(r.passed for r in stress)}/{len(stress)} passed.")
    print("Simulation is not proof: confirm on real devices next (see README).")
    return 1 if failed else 0


def run_sweep(args, cfg, data: bytes) -> int:
    snrs = list(range(20, -25, -3))
    print(f"Success rate vs {args.noise} noise level (living-room acoustics), {args.trials} trials each:")
    points = snr_sweep(cfg, data, snrs, args.noise, args.trials, args.chunk, args.seed, args.rounds)
    for snr, r in points:
        bar = "#" * round(20 * r.successes / len(r.trials))
        print(f"  SNR {snr:+4d} dB  {bar:<20} {r.successes}/{len(r.trials)}  "
              f"pkt err {r.packet_error_rate:6.1%}")
    if args.plot:
        from sonicshare.sim_plots import plot_sweep

        args.out.mkdir(parents=True, exist_ok=True)
        path = args.out / f"sweep_{args.noise}.png"
        plot_sweep(points, path, f"exact delivery vs {args.noise} noise, {cfg.num_tones}-FSK @ {cfg.baud:g} baud")
        print(f"figure: {path}")
    return 0


def main() -> int:
    args = parse_args()
    if args.list:
        for sc in SCENARIOS:
            print(f"  {'core  ' if sc.core else 'stress'}  {sc.name:<15} {sc.description}")
        return 0
    if args.trials < 1:
        raise SystemExit("error: --trials must be >= 1")
    if args.rounds < 1:
        raise SystemExit("error: --rounds must be >= 1")
    cfg = modem_config(args)
    data = load_data(args)

    print("SonicShare simulator: software channel model, NOT a real-device measurement")
    print(f"Modem   : {cfg.num_tones}-FSK {', '.join(f'{t:g}' for t in cfg.tones)} Hz, {cfg.baud:g} baud")
    print(f"Payload : {len(data)} bytes, SHA-256 {hashlib.sha256(data).hexdigest()[:16]}…, "
          f"{-(-len(data) // args.chunk) or 1} packet(s) + END")
    print()
    start = time.monotonic()
    code = run_sweep(args, cfg, data) if args.sweep else run_suite(args, cfg, data)
    print(f"({time.monotonic() - start:.1f} s)")
    return code


if __name__ == "__main__":
    sys.exit(main())

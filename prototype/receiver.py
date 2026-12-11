#!/usr/bin/env python3
"""SonicShare receiver: listen on the microphone (or read a WAV) and decode packets.

Examples:
    python receiver.py                       # listen until the transfer completes
    python receiver.py --out received.bin    # also save the received bytes
    python receiver.py --wav hello.wav       # decode a recording instead of the mic
    python receiver.py --list-devices
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

from sonicshare.audio_io import AudioError, Microphone, list_devices, read_wav
from sonicshare.cli_common import add_modem_args, modem_config
from sonicshare.receiver_engine import EventKind, FrameEvent, StreamDecoder
from sonicshare.transport import AddResult, Reassembler


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--wav", type=Path, help="decode this WAV file instead of the microphone")
    p.add_argument("--out", "-o", type=Path, help="save the received bytes to this file")
    p.add_argument("--timeout", type=float, default=600.0, help="stop listening after N seconds (default: 600)")
    p.add_argument("--device", type=int, default=None, help="input device index")
    p.add_argument("--list-devices", action="store_true", help="list audio devices and exit")
    p.add_argument("--record", type=Path, help="also save the raw microphone audio to this WAV (debugging)")
    p.add_argument("--verbose", "-v", action="store_true", help="print every frame event")
    add_modem_args(p)
    return p.parse_args()


class Session:
    """Glue between frame events and the reassembler, with console reporting."""

    def __init__(self, verbose: bool):
        self.verbose = verbose
        self.reassembler = Reassembler()
        self.crc_errors = 0
        self.frames = 0

    def handle(self, ev: FrameEvent) -> None:
        stamp = f"[{ev.time:7.2f}s]"
        if ev.kind == EventKind.PREAMBLE:
            if self.verbose:
                print(f"\n{stamp} preamble detected (match {ev.chirp_score:.2f})")
            return
        if ev.kind != EventKind.PACKET:
            if ev.kind == EventKind.CRC_ERROR:
                self.crc_errors += 1
                self.frames += 1
            if ev.kind == EventKind.CRC_ERROR or self.verbose:
                print(f"\n{stamp} {ev.kind.value}: {ev.detail} "
                      f"(match {ev.chirp_score:.2f}, purity {ev.purity:.2f}, confidence {ev.confidence:.2f})")
            return
        self.frames += 1
        pkt = ev.packet
        result = self.reassembler.add(pkt)
        r = self.reassembler
        print(f"\n{stamp} {pkt.ptype.name:<4} seq {pkt.seq:>3}/{pkt.total:<3} {len(pkt.payload):>3} B  "
              f"-> {result.value:<12} (match {ev.chirp_score:.2f}, purity {ev.purity:.2f}, "
              f"confidence {ev.confidence:.2f})  received {r.received}/{r.total}")
        if result == AddResult.END and not r.complete:
            print(f"           end of transmission, missing packets: {r.missing}")

    @property
    def done(self) -> bool:
        return self.reassembler.complete


def finish(session: Session, out: Path | None) -> int:
    r = session.reassembler
    print()
    print(f"Frames decoded: {session.frames}, CRC errors: {session.crc_errors}, duplicates: {r.duplicates}")
    if not r.complete:
        if r.total is None:
            print("No SonicShare transmission received.")
        else:
            print(f"Transfer incomplete: {r.received}/{r.total} packets, missing {r.missing}")
        return 2
    data = r.data()
    print(f"Transfer complete: {len(data)} bytes")
    try:
        text = data.decode("utf-8")
        print(f"Message: {text}")
    except UnicodeDecodeError:
        print(f"Data (hex, first 64 bytes): {data[:64].hex(' ')}")
    if out:
        try:
            out.write_bytes(data)
            print(f"Saved to {out}")
        except OSError as exc:
            print(f"error: cannot write {out}: {exc}", file=sys.stderr)
            return 1
    return 0


def run_wav(args: argparse.Namespace, session: Session) -> int:
    try:
        samples, rate = read_wav(args.wav)
    except AudioError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    cfg = modem_config(args, sample_rate=rate)
    decoder = StreamDecoder(cfg)
    block = rate // 10
    for i in range(0, len(samples), block):  # same code path as live audio
        for ev in decoder.feed(samples[i : i + block]):
            session.handle(ev)
    return finish(session, args.out)


def run_live(args: argparse.Namespace, session: Session) -> int:
    cfg = modem_config(args)
    decoder = StreamDecoder(cfg)
    recorded: list[np.ndarray] = []
    print(f"Listening at {cfg.sample_rate} Hz for {cfg.num_tones}-FSK "
          f"{', '.join(f'{t:g}' for t in cfg.tones)} Hz, {cfg.baud:g} baud. Ctrl+C to stop.")
    start = time.monotonic()
    silent_samples, warned = 0, False
    try:
        with Microphone(cfg.sample_rate, args.device) as mic:
            while not session.done and time.monotonic() - start < args.timeout:
                block = mic.read(timeout=1.0)
                if block is None:
                    continue
                # A real microphone always has some noise. Exact zeros mean the OS is
                # blocking access (macOS does this silently when permission is denied).
                silent_samples = silent_samples + len(block) if not np.any(block) else 0
                if silent_samples > 2 * cfg.sample_rate and not warned:
                    warned = True
                    print("\nwarning: the microphone is returning pure digital silence. Check that this "
                          "app has microphone permission (macOS: System Settings > Privacy & Security > "
                          "Microphone) and that the right --device is selected.")
                if args.record:
                    recorded.append(block)
                for ev in decoder.feed(block):
                    session.handle(ev)
                level = 20 * np.log10(np.sqrt(np.mean(block**2)) + 1e-9)
                state = "RECEIVING" if decoder.busy else "listening"
                meter = "|" * int(np.clip((level + 80) / 2, 0, 40))
                r = session.reassembler
                print(f"\r{state:<9} level {level:6.1f} dBFS {meter:<40} packets {r.received}/{r.total or '?'}",
                      end="", flush=True)
            if mic.overflows:
                print(f"\nwarning: {mic.overflows} input overflows (audio dropped)")
    except AudioError as exc:
        print(f"\nerror: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        if args.record and recorded:
            from sonicshare.audio_io import write_wav
            write_wav(args.record, np.concatenate(recorded), cfg.sample_rate)
            print(f"\nRaw audio saved to {args.record}")
    return finish(session, args.out)


def main() -> int:
    args = parse_args()
    if args.list_devices:
        try:
            print(list_devices())
        except AudioError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0
    session = Session(args.verbose)
    return run_wav(args, session) if args.wav else run_live(args, session)


if __name__ == "__main__":
    sys.exit(main())

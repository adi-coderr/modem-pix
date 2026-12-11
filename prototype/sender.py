#!/usr/bin/env python3
"""SonicShare sender: encode a message (or any small file) as FSK audio and play it.

Examples:
    python sender.py --message "Hello over sound"
    python sender.py --file note.txt
    python sender.py --message "Hello" --wav hello.wav     # write a WAV instead of playing
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from sonicshare.audio_io import AudioError, Player, write_wav
from sonicshare.cli_common import add_modem_args, modem_config
from sonicshare.modem import Modulator
from sonicshare.transport import DEFAULT_CHUNK, packetize, transfer_id_for


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--message", "-m", help="text message to send (UTF-8)")
    src.add_argument("--file", "-f", type=Path, help="file whose bytes are sent")
    p.add_argument("--wav", type=Path, help="write the audio to this WAV file instead of playing it")
    p.add_argument("--chunk", type=int, default=DEFAULT_CHUNK, help=f"payload bytes per packet (default: {DEFAULT_CHUNK})")
    p.add_argument("--repeat", type=int, default=1, help="send the whole transfer N times (default: 1)")
    p.add_argument("--device", type=int, default=None, help="output device index (see receiver.py --list-devices)")
    add_modem_args(p)
    return p.parse_args()


def main() -> int:
    args = parse_args()
    if args.message is not None:
        data = args.message.encode("utf-8")
    else:
        try:
            data = args.file.read_bytes()
        except OSError as exc:
            print(f"error: cannot read {args.file}: {exc}", file=sys.stderr)
            return 1
    if args.repeat < 1:
        print("error: --repeat must be >= 1", file=sys.stderr)
        return 1

    cfg = modem_config(args)
    transfer_id = transfer_id_for(data)
    try:
        packets = packetize(data, transfer_id, args.chunk)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    frames = [pkt.encode() for pkt in packets] * args.repeat
    wave, frame_ends = Modulator(cfg).transmission(frames)
    duration = len(wave) / cfg.sample_rate

    print(f"Payload        : {len(data)} bytes, transfer id {transfer_id:#06x}")
    print(f"Packets        : {len(packets) - 1} data + 1 end, x{args.repeat} -> {len(frames)} frames")
    print(f"Modem          : {cfg.num_tones}-FSK {', '.join(f'{t:g}' for t in cfg.tones)} Hz, "
          f"{cfg.baud:g} baud, raw {cfg.raw_bit_rate:g} bit/s")
    print(f"Air time       : {duration:.1f} s  (effective {8 * len(data) * args.repeat / duration:.1f} bit/s)")

    if args.wav:
        write_wav(args.wav, wave, cfg.sample_rate)
        print(f"Wrote {args.wav}")
        return 0

    try:
        player = Player(wave, cfg.sample_rate, args.device)
        player.start()
    except AudioError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    start = time.monotonic()
    try:
        while player.active or time.monotonic() - start < 0.5:
            elapsed = time.monotonic() - start
            done = sum(1 for end in frame_ends if end / cfg.sample_rate <= elapsed)
            bar = "#" * int(30 * min(elapsed / duration, 1.0))
            print(f"\rTransmitting [{bar:<30}] frame {done}/{len(frames)}  {elapsed:5.1f}/{duration:.1f} s",
                  end="", flush=True)
            if elapsed > duration + 2:
                break
            time.sleep(0.1)
    except KeyboardInterrupt:
        player.stop()
        print("\nTransmission cancelled.")
        return 130
    print(f"\rTransmitting [{'#' * 30}] frame {len(frames)}/{len(frames)}  done.{' ' * 20}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

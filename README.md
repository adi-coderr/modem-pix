# SonicShare

Offline image transfer between two devices over **audible sound**: the sender's
speaker plays FSK tones, and the receiver's microphone records and decodes them. No
Wi-Fi, Bluetooth, internet or server is involved.

**Status: Phase 1 (audio transmission prototype, Python).** The modem, framing,
CRC and streaming receiver are implemented and tested in simulation. Testing between
two physical devices is the next step. The Android app is planned for Phase 4.

* Design, feasibility and plan: [docs/DESIGN.md](docs/DESIGN.md)
* Exact on-air protocol: [docs/PROTOCOL.md](docs/PROTOCOL.md)

## Folder structure

```
modem-pix/
├── README.md
├── docs/
│   ├── DESIGN.md            feasibility, limitations, architecture, plan
│   └── PROTOCOL.md          normative protocol spec (for the Android port)
└── prototype/               Python reference implementation
    ├── requirements.txt
    ├── sender.py            CLI: message/file → speaker (or WAV)
    ├── receiver.py          CLI: microphone (or WAV) → message/file
    ├── simulate.py          CLI: sender → simulated room → receiver
    ├── sonicshare/
    │   ├── config.py        modem parameters (tones, baud, preamble…)
    │   ├── sync.py          chirp preamble + matched-filter detector
    │   ├── modem.py         bit↔tone mapping, CPFSK modulator, tone detector, timing acquisition
    │   ├── receiver_engine.py  streaming state machine: detect → acquire → header → frame
    │   ├── crc.py           CRC-16/CCITT-FALSE
    │   ├── packet.py        packet format
    │   ├── transport.py     packetize / reassemble (duplicates, missing packets)
    │   ├── audio_io.py      speaker, microphone, WAV (only hardware-aware module)
    │   ├── channel.py       simulated acoustic channel for tests
    │   └── cli_common.py    shared CLI options
    └── tests/               pytest suite
```

## Setup

Python 3.10 or newer.

```bash
cd modem-pix
python3 -m venv .venv
source .venv/bin/activate
pip install -r prototype/requirements.txt
cd prototype
```

On Linux, `sounddevice` needs PortAudio (`sudo apt install libportaudio2`).
On macOS, the first microphone use triggers a permission prompt for your terminal app.
If you deny it, macOS silently delivers zeros; the receiver detects this and warns.

## Running Phase 1

Both sides must use the same modem options (`--tones`, `--baud`).

```bash
# Device B (receiver): start listening first
python receiver.py --out received.bin

# Device A (sender)
python sender.py --message "Hello over sound"
python sender.py --file small.bin        # any small file works
python sender.py --message "Hi" --repeat 2   # send twice; the receiver fills gaps
```

Useful options:

```bash
python receiver.py --list-devices            # pick --device for either side
python receiver.py -v --record mic.wav       # verbose events + save raw mic audio
python sender.py -m "Hi" --wav hi.wav        # write a WAV instead of playing
python receiver.py --wav hi.wav              # decode a WAV
python sender.py -m "Hi" --baud 100 --tones 1500,2500   # try other settings (both sides!)
python simulate.py --sweep-snr               # simulated robustness check
```

### Testing with two devices before the Android app exists

You don't need two computers, because the WAV path makes any phone a test device:

1. **Phone → laptop**: `python sender.py -m "test" --wav test.wav`, copy `test.wav` to
   a phone, run `python receiver.py` on the laptop, and play the file on the phone.
2. **Laptop → phone recorder**: run `python sender.py -m "test"` while a phone voice
   recorder runs. Transfer the recording, convert it to WAV if needed
   (`ffmpeg -i rec.m4a rec.wav`), then `python receiver.py --wav rec.wav -v`.
   Some recorder apps apply noise suppression that can damage the tones; if decoding
   fails, try a different recorder app or "raw"/"interview" mode.
3. **Two laptops**: run `receiver.py` on one and `sender.py` on the other.

Suggested first test matrix (record the results; don't assume them): distance 0.3 m /
1 m / 2 m; volume 50% / 100%; quiet room / talking nearby. For each run, note success
and the `match` / `purity` / `confidence` values the receiver prints.

### Automated tests

```bash
cd prototype
python -m pytest -q
```

These cover CRC (standard check value, single-bit-flip detection), packet encoding and
validation, transport (out-of-order delivery, duplicates, missing packets), symbol
mapping, chirp detection, gain equalisation, and end-to-end decoding through a simulated
channel. The simulated channel adds noise down to 0 dB SNR, reverb, echoes, 300 ppm
clock drift, a 44.1 → 48 kHz rate change, hum, deliberate frame corruption, and a
WAV-file round trip.

## Known limitations (Phase 1)

* **Not yet validated between two physical devices.** All passing results so far are
  from simulation and WAV round trips.
* **Slow**: about 40 bit/s effective with the default BFSK at 50 baud (1 KB ≈ 3.4 min).
  See [docs/DESIGN.md](docs/DESIGN.md) for faster configurations.
* One-way only: lost packets are reported but can't be requested; `--repeat` is the
  only recovery mechanism.
* No forward error correction: one bad bit loses a 64-byte packet.
* Images aren't handled specially yet (Phase 2 adds metadata, SHA-256 verification
  and image preview/save).

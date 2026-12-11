# SonicShare

Offline image transfer between two devices over **audible sound**: the sender's
speaker plays FSK tones, and the receiver's microphone records and decodes them. No
Wi-Fi, Bluetooth, internet or server is involved.

**Status: Phase 1 (audio transmission prototype, Python).** The modem, framing,
CRC and streaming receiver are implemented and tested in simulation. Testing between
two physical devices is the next step. The Android app is planned for Phase 4.

* Design, feasibility and plan: [docs/DESIGN.md](docs/DESIGN.md)
* Exact on-air protocol: [docs/PROTOCOL.md](docs/PROTOCOL.md)

## Quick start

```bash
./start.sh
```

That's all. It works from any folder. The first run creates a Python environment
and installs the libraries (about a minute), then the app opens in your browser.
Other commands:

```bash
./start.sh sim                 # simulator: is the modem working?
./start.sh send -m "Hello"     # command-line sender
./start.sh receive             # command-line receiver
./start.sh test                # run the tests
./start.sh help
```

Requires Python 3.10 or newer (macOS: `brew install python`).

## Folder structure

```
modem-pix/
├── README.md
├── docs/
│   ├── DESIGN.md            feasibility, limitations, architecture, plan
│   └── PROTOCOL.md          normative protocol spec (for the Android port)
└── prototype/               Python reference implementation
    ├── requirements.txt
    ├── app.py               UI: local web app (Send / Receive), python app.py
    ├── web/                 UI front end (HTML, CSS, JS; no build step)
    ├── sender.py            CLI: message/file → speaker (or WAV)
    ├── receiver.py          CLI: microphone (or WAV) → message/file
    ├── simulate.py          CLI: scenario simulator with a working / not-working verdict
    ├── sonicshare/
    │   ├── config.py        modem parameters (tones, baud, preamble…)
    │   ├── sync.py          chirp preamble + matched-filter detector
    │   ├── modem.py         bit↔tone mapping, CPFSK modulator, tone detector, timing acquisition
    │   ├── receiver_engine.py  streaming state machine: detect → acquire → header → frame
    │   ├── crc.py           CRC-16/CCITT-FALSE
    │   ├── packet.py        packet format
    │   ├── transport.py     packetize / reassemble (duplicates, missing packets)
    │   ├── audio_io.py      speaker, microphone, WAV (only hardware-aware module)
    │   ├── channel.py       simulated acoustic channel (noise, echo, reverb, speaker, drift)
    │   ├── services.py      background sender/receiver jobs behind the UI
    │   ├── simulation.py    simulator scenarios, trial runner, statistics
    │   ├── sim_plots.py     simulator figures (optional matplotlib)
    │   └── cli_common.py    shared CLI options
    └── tests/               pytest suite
```

## Manual setup (optional)

`./start.sh` does this for you. To do it by hand (Python 3.10 or newer):

```bash
cd modem-pix
python3 -m venv .venv
source .venv/bin/activate     # needed in every new terminal; gives you the `python` command
pip install -r prototype/requirements.txt
cd prototype                  # the python commands below run from here
```

On Linux, `sounddevice` needs PortAudio (`sudo apt install libportaudio2`).
On macOS, the first microphone use triggers a permission prompt for your terminal app.
If you deny it, macOS silently delivers zeros; the receiver detects this and warns.

## Running the app (UI)

```bash
./start.sh           # or, after manual setup: python app.py
```

It opens http://127.0.0.1:8765 in your browser.

* **Send**: pick an image and choose how big a copy to send (each choice shows its
  size and estimated time), then press *Start transmission*. Progress, the current
  packet and time remaining are shown, and you can cancel.
* **Receive**: press the microphone. **Your browser asks for microphone permission.**
  Click *Allow*. You'll see the input level, whether a signal is being decoded,
  packets received, corrupted and missing, signal quality, and an activity log.
  When everything arrives, the image is shown with its SHA-256 and a *Save image*
  button, and the browser releases the microphone.

  The page captures the mic with the browser's voice processing (echo cancellation,
  noise suppression, auto-gain) switched off, because it would damage the data tones.
  It streams the raw audio to the local `app.py`, which decodes it. If permission is
  denied, the page explains how to allow it. If macOS blocks the browser itself,
  enable your browser under System Settings → Privacy & Security → Microphone.
* **Settings** (top right): speed and tone pair. Both devices must match.

To try it on one Mac, open the page in two browser windows, one on *Receive*
(start it first) and one on *Send*. On another computer, run `app.py` there too.
The server only listens on `127.0.0.1`; audio is the only thing that leaves the
machine. Always open the app at `http://127.0.0.1:…` or `http://localhost:…`:
browsers only allow microphone access on those addresses or on HTTPS.

Options (e.g. `./start.sh --port 9000`): `--port 9000`, `--no-browser`, `--output-device N`
(speaker number from `python receiver.py --list-devices`; the microphone is picked in
the browser via the icon in the address bar).

## Running Phase 1 from the command line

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
python simulate.py                           # simulator: is it working? (see below)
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

### Simulator (no second device needed)

`simulate.py` runs the real sender and receiver code with a simulated room between
them. It covers 11 scenarios, each run several times with different random noise, and
ends with a verdict. **Core** scenarios are conditions the app must handle; all
must deliver the data byte-for-byte (SHA-256 checked) for the verdict to be
`WORKING`. **Stress** scenarios look for the breaking point, so failures there are
expected.

```bash
python simulate.py                                # full suite + verdict (exit code 1 if a core scenario fails)
python simulate.py --list                         # what each scenario simulates
python simulate.py -s living-room --plot --audio  # figure + sent/received WAVs in sim_output/
python simulate.py --file small.bin -s quiet-room # your own file (up to 2 KB)
python simulate.py --sweep --noise babble --plot  # success rate vs noise level
python simulate.py --baud 100 --tones 1500,2500   # compare modem settings
```

The `--plot` figure shows, on one time axis: the spectrogram of what the microphone
heard, the preamble detector's output with each frame's outcome, and per-symbol
decision confidence. Figures need `pip install matplotlib`. `--audio` lets you
*listen* to the simulated room.

Simulated channel impairments: white, pink or speech-like (babble) noise; echoes and
exponential reverb; loss of bass in a small speaker; speaker overdrive; a steady
interfering tone; 50 Hz hum; and sample-clock mismatch. These are simplified models,
so a `WORKING` verdict means the logic is sound, not that real phones will behave
the same way.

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

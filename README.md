# SonicShare

Offline image transfer between two devices over **audible sound**: the sender's
speaker plays FSK tones, and the receiver's microphone records and decodes them. No
Wi-Fi, Bluetooth, internet or server is involved.

**Status:** the modem runs in two places:
- the Python reference prototype;
- a browser web app that you can deploy to Vercel and open on any phone.

Both are tested in simulation and against each other. Testing between two physical
devices is the next step. The native Android app is planned for Phase 4.

* Design, feasibility and plan: [docs/DESIGN.md](docs/DESIGN.md)
* Exact on-air protocol: [docs/PROTOCOL.md](docs/PROTOCOL.md)

## Quick start

```bash
./start.sh
```

That's all. It works from any folder and opens the web app in your browser at
http://127.0.0.1:8765. It needs only Python 3.10 or newer (macOS: `brew install python`);
no libraries are installed for the web app. Other commands:

```bash
./start.sh sim                 # simulator: is the modem working?
./start.sh send -m "Hello"     # command-line sender
./start.sh receive             # command-line receiver
./start.sh test                # Python + JavaScript tests
./start.sh help
```

The first time you use `sim`, `send`, `receive` or `test`, the script creates a Python
environment in `.venv` and installs the libraries (about a minute).

## Deploy on Vercel

The web app is a static site in `public/`: plain HTML, CSS and JavaScript modules.
There is no build step and no backend. Encoding, playback, recording and decoding
all run in the browser, so an image only ever travels as sound.

**From the Vercel dashboard:**
1. Push this repository to GitHub.
2. In Vercel, choose *Add New → Project* and import the repository.
3. Keep the defaults and press *Deploy*. `vercel.json` already sets Framework preset
   *Other*, no build command, and output directory `public`.

**From the command line:**

```bash
npx vercel          # preview deployment (asks you to log in and link the project the first time)
npx vercel --prod   # production deployment
```

Then open the `https://….vercel.app` address on both phones. Notes:

* **HTTPS is required for the microphone.** Vercel serves HTTPS, so the
  *Receive* side works on phones. A plain `http://192.168.…` address does not.
* **Works offline after the first visit.** A service worker (`public/sw.js`) caches
  the app. You can also use *Add to Home Screen* to install it like an app.
  Phones can then be in airplane mode during a transfer.
* `vercel.json` also sends security headers:
  - a strict Content-Security-Policy that allows no third-party scripts and no
    network connections other than its own origin;
  - a `Permissions-Policy` that allows only the microphone.
* `.vercelignore` keeps the Python prototype, the tests and the docs out of the
  deployment.
* When you are online, the app always loads the latest files. The offline cache is
  only used without a connection. If you change the list of files in `public/`,
  update `ASSETS` and bump `CACHE` in `public/sw.js`.
* **Both phones must run the same version.** Protocol version 2 (error correction
  and replies) cannot talk to version 1. After deploying, reload the page on both
  phones while online.

## Folder structure

```
modem-pix/
├── README.md
├── vercel.json              Vercel config: serve public/, security headers
├── .vercelignore            keeps prototype/, tests and docs out of the deployment
├── start.sh                 one-command launcher
├── docs/
│   ├── DESIGN.md            feasibility, limitations, architecture, plan
│   └── PROTOCOL.md          normative protocol spec (for the Android port)
├── public/                  the web app: this folder is what Vercel serves
│   ├── index.html, app.css, app.js   UI (Send / Receive / Settings)
│   ├── mic-worklet.js       AudioWorklet that hands raw mic samples to the decoder
│   ├── sw.js                service worker (offline use)
│   ├── manifest.webmanifest, icons/, favicon.svg   installable app metadata
│   └── modem/               the modem in JavaScript (a port of prototype/sonicshare)
│       ├── config.js        modem parameters
│       ├── dsp.js           FFT, windows, band-pass filter
│       ├── packet.js        packet format + CRC-16
│       ├── transport.js     packetize / reassemble
│       ├── modem.js         chirp detector, modulator, demodulator
│       ├── receiver.js      streaming decoder state machine
│       └── audio.js         Web Audio: transmitter (speaker) and receiver (microphone)
├── tests-js/                Node tests for public/modem + WAV tools used by the conformance test
└── prototype/               Python reference implementation
    ├── requirements.txt
    ├── app.py               serves public/ locally (what ./start.sh runs)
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
    │   ├── simulation.py    simulator scenarios, trial runner, statistics
    │   ├── sim_plots.py     simulator figures (optional matplotlib)
    │   └── cli_common.py    shared CLI options
    └── tests/               pytest suite (includes Python ↔ JavaScript conformance tests)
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

Open your Vercel address, or run it locally:

```bash
./start.sh           # or: python3 prototype/app.py
```

`./start.sh` opens http://127.0.0.1:8765 in your browser.

* **Send**: pick an image and choose how big a copy to send (each choice shows its
  size and estimated time), then press *Start transmission*. **Allow the microphone
  on the sending phone too**: after sending, it listens for the receiver's reply.
  Progress, the current packet and time remaining are shown, and you can cancel.
* **Receive**: press the microphone. **Your browser asks for microphone permission.**
  Click *Allow*. You'll see the input level, whether a signal is being decoded,
  packets received, bytes repaired by error correction, packets too damaged to
  repair, signal quality, and an activity log. When everything arrives, the image
  is shown with its SHA-256 and a *Save image* button.

  **How a transfer completes.** Each packet carries error-correction bytes, so
  moderate noise is repaired on the spot. After each round, the receiver answers
  over sound: "all received", or a list of missing packets. The sender then resends
  only those packets, until the receiver confirms. The sender says *The receiver
  confirmed it has everything* at the end. Sending the same image again later also
  fills only the gaps.

  If a transfer keeps failing, tap *Download what the microphone heard* on the
  receiving phone. It saves the last 6 minutes as a WAV file, which shows what went
  wrong. Decode it with `python receiver.py --wav file.wav -v`. In Fast mode add
  `--tones 1000,1333.33,1666.67,2000`; for Fastest, add `--tones` with the 16 values
  900, 1050, … 3150.

  The page records the mic with the browser's voice processing (echo cancellation,
  noise suppression, auto-gain) switched off, because it would damage the data tones.
  It decodes the audio in the page itself.
  - If you deny permission, the page explains how to allow it.
  - If the operating system blocks the browser, allow it in the system settings:
    on macOS under System Settings → Privacy & Security → Microphone; on Android
    under Settings → Apps → your browser → Permissions.
  - The page keeps the screen awake while sending or listening. Keep it in the
    foreground: phones pause audio in background tabs.
* **Settings** (top right): both devices must match.
  - *Reliable* (2 tones, 50 bit/s on air) is the default.
  - *Fast* (4 tones, 100 bit/s) is twice as fast and fine in a normal room.
  - *Fastest* (16 tones, 200 bit/s) needs a quiet room with the phones close together.
  - The frequency band moves the tones away from a hum or whine.

To try it on one computer, open the page in two browser windows: put one on
*Receive* and start it first, then use the other to *Send*. Between two phones,
open the Vercel address on both.

The local server listens only on `127.0.0.1` and serves files only. Browsers allow
the microphone only on `localhost`/`127.0.0.1` or HTTPS, so to use your phone
before deploying you need an HTTPS address (Vercel). A LAN IP will not work.

Local options (e.g. `./start.sh --port 9000`): `--port 9000`, `--no-browser`.
Choose the speaker and microphone in your system's sound settings. In the browser
you can also change the mic with the icon in the address bar.

## Running Phase 1 from the command line

Both sides must use the same modem options (`--tones`, `--baud`).

```bash
# Device B (receiver): start listening first
python receiver.py --out received.bin

# Device A (sender)
python sender.py --message "Hello over sound"
python sender.py --file small.bin        # any small file works
python sender.py --message "Hi" --repeat 2   # send twice; the receiver fills gaps (the CLI is one-way)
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

Like the app, each trial resends missing packets in up to 4 rounds (`--rounds 1` for a
single pass). The `1st/n` column shows how often no resend was needed and `rnd` the
most rounds used. The reply frames themselves are assumed to arrive.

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
./start.sh test                      # everything below
cd prototype && python -m pytest -q  # Python only
node --test tests-js/                # JavaScript modem only (Node 20+)
```

The conformance tests (`prototype/tests/test_js_conformance.py`, which need `node`)
check that the browser modem and the Python reference are interchangeable:
- The JavaScript sender produces the same waveform as Python's, to within 1e-4,
  at 44.1 and 48 kHz.
- Each side decodes the other's audio after it has passed through the simulated
  noisy, reverberant, drifting room.

These cover CRC (standard check value, single-bit-flip detection), packet encoding and
validation, transport (out-of-order delivery, duplicates, missing packets), symbol
mapping, chirp detection, gain equalisation, and end-to-end decoding through a simulated
channel. The simulated channel adds noise down to 0 dB SNR, reverb, echoes, 300 ppm
clock drift, a 44.1 → 48 kHz rate change, hum, deliberate frame corruption, and a
WAV-file round trip.

## Known limitations

* **Not yet validated between two physical devices.** All passing results so far are
  from simulation, WAV round trips, and browser tests in which the two sides are
  connected through a simulated room (Web Audio), not real speakers and microphones.
* **Slow**: about 34 bit/s effective in Reliable mode (1 KB ≈ 4.1 min for the first
  round), about 66 bit/s in Fast mode (1 KB ≈ 2.1 min). Small copies are sent as
  WebP when that is smaller than JPEG (it was 30–44% smaller in testing). Error correction costs about
  35% extra air time; in simulation it removed most lost packets (see
  [docs/DESIGN.md](docs/DESIGN.md#why-error-correction-and-replies-simulation-evidence)).
* Resending needs both phones to hear each other. If the sender can't use its
  microphone, it sends once (one-way mode), and you can press *Send* again to fill gaps.
* The web app shows the SHA-256 of what arrived, but the protocol doesn't carry the
  sender's hash yet. Integrity relies on the per-packet CRC and the packet count.
  Phase 2 adds image metadata and an end-to-end SHA-256 check.
* Phones differ: some browsers apply audio processing even when asked not to, and
  OS-level "voice isolation" modes can damage the tones. Real-device results are
  still to be measured.

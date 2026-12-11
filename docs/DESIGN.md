# SonicShare design notes

## 1. Feasibility

Sending an image phone-to-phone over audible sound is feasible. It is also slow, and
**throughput is the constraint that shapes every other decision**.

Air time of the first round for 128-byte packets, including the Reed-Solomon parity
(protocol v2, about 35% more bytes on air than v1), computed with the app's own
`estimateAirtime`. These are calculations, not field measurements; resend rounds add
to them:

| App speed mode                              | 1 KB    | 10 KB    | effective rate |
|---------------------------------------------|---------|----------|----------------|
| Reliable: 2 tones (1/2 kHz), 50 baud         | 4.1 min | 39.8 min | ~34 bit/s      |
| Fast: 4 tones (1–2 kHz), 50 baud             | 2.1 min | 20.6 min | ~66 bit/s      |
| Fastest: 16 tones (0.9–3.15 kHz), 50 baud    | 1.3 min | 12.1 min | ~113 bit/s     |

A typical phone photo (2–5 MB) is out of reach at these rates. To be practical, the
app must send **small images**: thumbnails, or images re-encoded to roughly 2–15 KB.
The tension with the "byte-for-byte identical" requirement is handled like this:

* The protocol always carries the exact bytes it is given; the receiver verifies them
  with per-packet CRC-16 and a whole-file SHA-256 (Phase 2).
* The app offers two options: send the original file unchanged (exact, slow), or
  shrink it first (much faster, and the receiver gets the shrunken file's exact bytes).
  Shrunken copies are encoded as both WebP and JPEG and the smaller is sent. On a
  test image in Chrome, at the same quality setting (0.7), WebP was 30–44% smaller
  (64 px: 742 vs 1064 B; 128 px: 952 vs 1484 B; 256 px: ~1.4 KB vs 2541 B) with no
  visible loss.

### Packet size

Every frame pays a fixed cost: lead-in, chirp, training tones, sync word and the
16-byte header codeword, about 3.5 s at 50 baud. Larger packets spread that cost.
For 1 KB in Reliable mode: 64 B → 4.6 min, **128 B → 4.1 min**, 200 B → 3.9 min. In
the simulator (4 trials, single round), 128 B passed every scenario that 64 B passed,
including 200 ppm clock mismatch. 200 B also passed the normal rooms, but lost a frame
in the noisy café, and a lost 200 B frame costs about 43 s to resend. Longer frames
also leave less margin for clock drift. The default is therefore 128 B.

## 2. Technical limitations and how the design responds

| Problem | Effect | Mitigation in this design |
|---|---|---|
| Multipath / room reverb | Echo of the previous symbol overlaps the next (ISI) | Detector skips the first 20% of each symbol; silence after the chirp; per-packet gaps; symbol length configurable |
| Speaker/mic frequency response (phone speakers are weak below ~500 Hz and uneven above) | One tone arrives much quieter than the other | Training tones measure per-tone gain on every frame; tones are configurable |
| Clock mismatch between phones (tens of ppm) | Symbol timing drifts over long transmissions | Every packet has its own chirp preamble and timing search; packets stay short (≤ ~29 s at 50 baud, which tolerates about ±350 ppm) |
| Different sample rates (44.1 vs 48 kHz) | None, if timing is defined in seconds | Protocol is specified in seconds and Hz; each side uses its own rate |
| Background noise, speech (300–3400 Hz overlaps the tones) | Bit errors, false detections | Band-pass filter, chirp matched filter (~24 dB processing gain), energy-normalised detection threshold, Reed-Solomon repair of bad bytes, CRC-16 per packet |
| Android audio processing (AGC, noise suppression, echo cancellation) | Can suppress or distort steady tones | Record with `AudioSource.UNPROCESSED` where supported, else `VOICE_RECOGNITION` (Phase 4) |
| Lost packets | One unrepairable packet used to ruin the whole transfer | Receiver replies over sound (ACK / NACK with the missing list); the sender resends only those packets (section 4) |
| Loudness | Audible and annoying; volume limits range | Volume configurable; moving to higher bands (e.g. 4–8 kHz) is a config change |

## 3. Recommended protocol

**Non-coherent M-FSK with a chirp preamble, gain-learning training tones, a sync
word, and a CRC per packet.** Start with BFSK (1 kHz / 2 kHz, 50 baud) as specified.

Why FSK rather than PSK/QAM/OFDM: non-coherent FSK needs no carrier-phase or
channel-phase tracking. That makes it tolerant of the phase distortion and fading
of a speaker → room → mic path, and easy to port and debug. The code is generic M-FSK,
so moving to 4- or 16-FSK is a configuration change once real-device tests show how
much frequency room the hardware gives. Every frame carries Reed-Solomon parity
(protocol v2). Beyond ~150 bit/s the next step is multi-carrier (several FSK
channels in parallel).

Why a chirp preamble: a linear sweep correlates sharply with itself (sub-millisecond
timing), gives strong processing gain, and doesn't look like speech or a steady tone.
Normalising the correlation by local energy makes the detection threshold
independent of volume and distance.

Frame on air (details in [PROTOCOL.md](PROTOCOL.md)):

```
| chirp 120 ms | gap 30 ms | training: each tone x4 | sync word 0x2DD4 | header 8 B + 8 parity | payload ≤200 B + CRC-16 + ~25% parity |
```

## 4. How sender and receiver communicate

1. **Sender**: bytes → packets (header + payload + CRC) → one frame per packet → audio.
   It plays the whole transmission continuously, with 250 ms of silence between frames.
2. **Receiver**: audio blocks → band-pass filter → buffer. In SEARCHING state the
   chirp matched filter scans the buffer. When it finds a chirp:
   * **Acquire**: try timing offsets of ±¼ symbol around the expected first training
     symbol. Keep the offset where the known training+sync tones are purest, and
     require the sync word (≤1 bit error). Training tones give per-tone gains.
   * **Header**: decode the 16-byte header codeword, repair it, learn the payload length.
   * **Frame**: decode the body codeword, repair up to ~1 bad byte in 8 (twice that
     when the weakest symbols are marked as erasures), check the CRC → a PACKET
     event or a CRC_ERROR event.
     On any failure, resume searching just after the chirp, so a corrupted
     length field can't make the receiver skip the next frame.
3. **Reassembler**: stores packets by sequence number, ignores duplicates, and reports
   missing ones once the END packet arrives. It finishes when every DATA packet is present.
4. **Replies**: after each END the receiver answers over sound, ACK or NACK with the
   missing list, and the sender resends only those packets, round after round
   (timings in [PROTOCOL.md](PROTOCOL.md#retransmission)).

### Why error correction and replies (simulation evidence)

The simulator (`prototype/simulate.py`, 4 trials per cell, 1000 random bytes) gave these
first-round packet loss rates. Simulation, not field measurements:

| Setting | Noisy café, before → after RS | 3 m away, before → after RS | People talking, before → after RS |
|---|---|---|---|
| 2 tones, 50 baud (Reliable) | 44% → 0% | 0% → 0% | 0% → 0% |
| 4 tones 1000–2500 Hz, 50 baud | 62% → 1% | 47% → 0% | 0% → 0% |
| 4 tones 1000–2000 Hz, 50 baud (Fast) | n/a → 24% | n/a → 24% | n/a → 0% |
| 2 tones, 100 baud | 97% → 79% | 78% → 35% | 26% → 0% |
| 16 tones, 50 baud (Fastest) | 100% → 66% | 91% → 22% | 31% → 0% |

Without error correction, any single wrong bit loses a whole packet. With it, the
default mode lost no packets in these scenarios. More tones at 50 baud held up much
better than a faster symbol rate, so the app's speed options add tones and keep
50 baud. Whatever remains (bursts, the 24% above) is recovered by the replies; the
simulator models resend rounds (`--rounds`, default 4).

## 5. Web app (browser modem, deployable on Vercel)

`public/` is the second implementation of the protocol: a JavaScript port of
`prototype/sonicshare`, with no dependencies and no build step. It runs entirely in the
browser. The server, Vercel or the local `prototype/app.py`, only hands out static files.

* **Sending**: `modem/audio.js` (Transmitter) builds each frame with the same CPFSK
  modulator. It schedules about 3 s of audio ahead on the `AudioContext` clock,
  so a slow main thread can't cause gaps. Audio starts inside the button's click
  handler, because browsers only allow sound after a user gesture.
* **Receiving**: `getUserMedia` with `echoCancellation`, `noiseSuppression` and
  `autoGainControl` set to false. These are the browser equivalent of Android's
  `UNPROCESSED` source; measured in Chrome, auto-gain alone changed the input level
  from 0.46 to 0.99. An AudioWorklet (`mic-worklet.js`) passes raw blocks to the
  page, where `modem/receiver.js` runs the same state machine as
  `receiver_engine.py`.
* **Offline and privacy**: a service worker caches the app after the first visit.
  The Content-Security-Policy in `vercel.json` blocks any network connection
  outside the app's own origin, so image data cannot be uploaded even by mistake.
* **Conformance**:
  - The JavaScript modulator matches Python's to within 1e-4 at 44.1 and 48 kHz.
  - Each implementation decodes the other's audio after the simulated channel.
  - See `prototype/tests/test_js_conformance.py` and `tests-js/`.
* **Limits**:
  - The browser decides the sample rate (usually 48 kHz). The modem derives
    everything from the rate it gets.
  - Mobile browsers pause audio in background tabs, so the page must stay in the
    foreground; it holds a screen wake lock while active.
  - Whether a given phone's browser really turns its voice processing off must be
    measured on the device.

## 6. Android architecture (Phase 4 recommendation)

* **Kotlin + Jetpack Compose** for the app. **AudioTrack** (PCM float, 48 kHz) to play,
  **AudioRecord** (`UNPROCESSED` / `VOICE_RECOGNITION`, 48 kHz, mono) to record.
* **Port the core to Kotlin; don't embed Python.** Embedding Python (e.g. Chaquopy + NumPy)
  adds tens of MB and an extra runtime on the real-time audio path. The DSP here is
  small: a chirp correlator (one FFT), a single-bin DFT per tone, a CRC, and a state machine.
* **The Python prototype is the reference implementation.** Golden WAV files plus
  expected bytes become cross-language conformance tests: Kotlin must decode
  Python-generated WAVs, and Python must decode Kotlin-generated ones. The JavaScript
  port already follows this pattern.
* The web app (section 5) may already be enough for phone-to-phone use. Phase 4 is
  worth it if real-device tests show browsers can't record unprocessed audio
  reliably, or if a background or locked-screen transfer is needed.

## 7. Implementation plan

| Phase | Scope | Exit criterion |
|---|---|---|
| 1 ✅ code, ⏳ device test | Modem, framing, CRC, streaming receiver, sender.py / receiver.py, simulation, tests | Short message decoded correctly between two physical devices |
| 2 | START/metadata packet (size, filename, SHA-256), image read/save, optional shrink | Received image's SHA-256 equals the original's, over the air |
| 3 ✅ code, ⏳ device test | Reed-Solomon FEC, ACK/NACK replies and resend rounds (done); tuning from real recordings (the app can save what its mic heard) | Measured packet error rate and success rate at several distances and noise levels |
| 4 | Kotlin core port + conformance tests, Compose UI (sender/receiver modes), permissions | Phone → phone transfer of a small image |
| 5 | Measurement campaign (distance, volume, noise, devices), tuning, optional faster modes | Documented, measured results |

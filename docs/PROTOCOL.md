# SonicShare acoustic protocol, version 1

This is the normative description. The Python prototype (`prototype/sonicshare`) is the
reference implementation; any other implementation (e.g. Android/Kotlin) must
interoperate with it.

## Physical layer

All timing is defined in seconds. Each device uses its own sample rate (44.1 or 48 kHz).

| Parameter | Default | Notes |
|---|---|---|
| Tones | 1000, 2000 Hz | `M` = 2, 4 or 16 tones; `k = log2(M)` bits per symbol |
| Symbol duration `T` | 20 ms (50 baud) | |
| Modulation | Continuous-phase FSK | No phase jumps between symbols; 3 ms raised-cosine fade at burst edges |
| Amplitude | 0.8 full scale | |

### Frame

```
chirp      linear sweep 800 → 3200 Hz, 120 ms, Tukey(α=0.1) taper
gap        30 ms silence
training   tone indices 0,1,…,M-1 repeated 4 times (M×4 symbols)
sync       16-bit word 0x2DD4, MSB first (16/k symbols)
packet     header + payload + CRC (see below), MSB first
```

Symbol `i` of the tone section (training, sync and packet together) starts at sample
`round(i × T × fs)` after the end of the gap. Frames are separated by ≥ 250 ms of silence.

### Bits to tones

Bits are grouped MSB first into k-bit values `v`. The tone index `t` sent for `v` is
chosen so that `gray(t) = t XOR (t >> 1) = v`; the receiver maps detected tone `t`
back to `v = gray(t)`. That way neighbouring tones always differ in exactly one bit.
For BFSK this is the identity: bit 0 → tones[0], bit 1 → tones[1].

### Receiver requirements (informative)

* Matched-filter chirp detection, normalised by local energy (threshold 0.30).
* Per-symbol detection over 20%–95% of the symbol, Hann window, energy per tone.
* Per-tone gain from the training symbols; decision = argmax(energy / gain).
* Sync word must match with ≤ 1 bit error.

## Packet (link layer)

Big-endian. One packet per frame.

| Offset | Size | Field |
|---|---|---|
| 0 | 1 | `version << 4 \| type`; version = 1 |
| 1 | 2 | transfer id (random per transfer) |
| 3 | 2 | sequence number |
| 5 | 2 | total number of DATA packets |
| 7 | 1 | payload length `n` (0–255) |
| 8 | n | payload |
| 8+n | 2 | CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflection, xorout 0) over bytes 0…7+n. Check value of "123456789" = 0x29B1 |

Packet types:

| Type | Name | Meaning |
|---|---|---|
| 1 | DATA | `seq` in 0…total-1, payload = bytes `seq×chunk … ` of the transfer |
| 2 | END | end of transmission; `seq = total`, empty payload |
| 3 | *reserved* | START / metadata (Phase 2) |
| 4 | *reserved* | NACK / retransmission request (two-way mode) |

Receivers must drop packets that fail the CRC, ignore duplicates (same transfer id and
seq), and track missing sequence numbers. A transfer is complete when DATA packets
0…total-1 are all present.

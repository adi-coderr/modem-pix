# SonicShare acoustic protocol, version 2

This is the normative description. The Python prototype (`prototype/sonicshare`) is the
reference implementation; the browser app (`public/modem`) and any other
implementation (e.g. Android/Kotlin) must interoperate with it.

Version 2 adds Reed-Solomon error correction to every frame, and replies from the
receiver (ACK/NACK) so that only missing packets are resent. Version 1 and version 2
devices cannot understand each other: update both.

## Physical layer

All timing is defined in seconds. Each device uses its own sample rate (44.1 or 48 kHz).

| Parameter | Default | Notes |
|---|---|---|
| Tones | 1000, 2000 Hz | `M` = 2, 4 or 16 tones; `k = log2(M)` bits per symbol. The app's speed modes: Reliable = 2 tones (lo, hi), Fast = 4 tones evenly from lo to hi, Fastest = 16 tones 900 + 150·i Hz |
| Symbol duration `T` | 20 ms (50 baud) | |
| Modulation | Continuous-phase FSK | No phase jumps between symbols; 3 ms raised-cosine fade at burst edges |
| Amplitude | 0.8 full scale | |

### Frame

```
chirp      linear sweep 800 → 3200 Hz, 120 ms, Tukey(α=0.1) taper
gap        30 ms silence
training   tone indices 0,1,…,M-1 repeated 4 times (M×4 symbols)
sync       16-bit word 0x2DD4, MSB first (16/k symbols)
packet     header codeword, then body codeword (see below), MSB first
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
| 0 | 1 | `version << 4 \| type`; version = 2 |
| 1 | 2 | transfer id: CRC-16 (below) of the complete file, so sending the same file again continues the same transfer |
| 3 | 2 | sequence number |
| 5 | 2 | total number of DATA packets |
| 7 | 1 | payload length `n` (0–200) |
| 8 | n | payload |
| 8+n | 2 | CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflection, xorout 0) over bytes 0…7+n. Check value of "123456789" = 0x29B1 |

Packet types:

| Type | Name | Meaning |
|---|---|---|
| 1 | DATA | `seq` in 0…total-1, payload = bytes `seq×chunk … ` of the transfer |
| 2 | END | end of transmission; `seq = total`, empty payload |
| 3 | *reserved* | START / metadata (Phase 2) |
| 4 | NACK | receiver → sender: packets still missing; `seq = 0`, payload = missing report (below) |
| 5 | ACK | receiver → sender: every DATA packet is present; `seq = 0`, empty payload |

Receivers must drop packets that fail the CRC, ignore duplicates (same transfer id and
seq), and track missing sequence numbers. A transfer is complete when DATA packets
0…total-1 are all present. A DATA or END packet with a different transfer id starts a
new transfer (an unfinished one is dropped). Receivers ignore ACK/NACK, and senders
ignore DATA/END, so each side can safely hear its own echo.

### Error correction (on air)

The packet is sent as two systematic Reed-Solomon codewords over GF(256): primitive
polynomial 0x11D, generator α = 2, first consecutive root α⁰, generator polynomial
g(x) = (x − α⁰)(x − α¹)…(x − α^(nsym−1)). Parity bytes follow the message bytes.

```
header codeword   bytes 0…7 of the packet + 8 parity bytes                 (16 bytes)
body codeword     payload + CRC (n + 2 bytes) + P(n) parity bytes,  P(n) = max(8, 2·⌈(n + 2) / 8⌉)
```

A 128-byte payload (the app's default packet size) is therefore 16 + 130 + 34 = 180 bytes on air. Reference vector: the
8 parity bytes of the message "123456789" are `0e 38 e1 20 7f 6e c8 1f`.

Receivers decode the header codeword first (it gives `n`, hence the body length),
then the body codeword, then check the CRC; the CRC rejects the rare wrong
correction. Recommended decoding (informative): errors-only first; if that fails,
retry with the 2, 4, … `nsym` least confident bytes marked as erasures, where a
byte's confidence is that of its weakest symbol. Up to `nsym/2` wrong bytes, or
`nsym` erased bytes, per codeword can be repaired.

### Missing-packet report (NACK payload)

First byte = format, then:

| Format | Rest of payload |
|---|---|
| 0 | bitmap, `⌈total / 8⌉` bytes, packet `s` is bit `0x80 >> (s mod 8)` of byte `s div 8`; 1 = missing |
| 1 | list of missing sequence numbers, 2 bytes each, big-endian |

Senders must accept both formats; receivers send whichever is shorter.

## Retransmission

1. The sender plays every DATA packet, then END. It then **listens** for up to 9 s
   (longer while a frame is being received).
2. When the receiver decodes an END, it waits **2.5 s** (time for the sender to switch
   from speaker to microphone) and replies with ACK if it has everything, or NACK with
   the missing list. While it plays its reply, it does not decode its own microphone.
3. On NACK the sender plays only the listed DATA packets, then END, and listens
   again. On ACK it is done.
4. If the sender hears nothing, it plays END alone (asking again) up to two times,
   then stops and tells the user. If the receiver completed but missed the END, it
   sends ACK on its own once the sender has been quiet for 4 s.
5. After an ACK the receiver keeps listening for 20 s and answers a repeated END with
   another ACK, in case the sender missed the first one.

The sender gives up after 12 rounds. Because the transfer id is derived from the file,
sending the same file again later fills only the receiver's gaps. A sender without
microphone access simply sends once (one-way mode); the receiver's replies are then
unheard and harmless.

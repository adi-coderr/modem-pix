"""SonicShare: acoustic data transfer over audible M-FSK.

Layering (bottom to top):

    config.py          Modem parameters shared by sender and receiver.
    sync.py            Chirp preamble generation and matched-filter detection.
    modem.py           Symbol mapping, CPFSK modulation, per-symbol tone detection.
    receiver_engine.py Streaming state machine: detect -> align -> decode frame.
    crc.py, packet.py  Link-layer framing and integrity checks.
    transport.py       Splitting a byte stream into packets and reassembling it.
    audio_io.py        Speaker / microphone / WAV I/O (the only hardware-aware module).
    channel.py         Simulated acoustic channel, used by tests and simulate.py.
"""

__version__ = "0.1.0"

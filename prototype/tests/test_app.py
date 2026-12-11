"""UI backend: services with fake audio devices, and the HTTP API."""

import http.client
import json
import threading
import time

import numpy as np
import pytest

import app as webapp
from sonicshare.channel import ChannelModel
from sonicshare.config import ModemConfig
from sonicshare.modem import Modulator
from sonicshare.services import PushMicrophone, ReceiverService, SenderService, estimate_airtime, sniff_mime
from sonicshare.transport import packetize


class FakePlayer:
    """Records what would have been played; 'plays' instantly."""
    played: list = []

    def __init__(self, samples, rate, device=None):
        self.samples = samples

    def start(self):
        FakePlayer.played.append(self.samples)

    def stop(self):
        pass

    @property
    def active(self):
        return False


def fake_mic_from(audio, block=4800):
    class FakeMic:
        def __init__(self, rate, device=None):
            self.pos = 0

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def read(self, timeout=1.0):
            if self.pos >= len(audio):
                time.sleep(0.01)
                return None
            out = audio[self.pos : self.pos + block]
            self.pos += block
            return out

    return FakeMic


def wait_for(predicate, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(60))


def test_sniff_mime():
    assert sniff_mime(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert sniff_mime(PNG) == "image/png"
    assert sniff_mime(b"hello") == "text/plain"
    assert sniff_mime(b"\xff\xfe\x00\x81") == "application/octet-stream"


def test_estimate_matches_generated_audio():
    cfg = ModemConfig()
    for n in (1, 64, 100, 300):
        frames = [p.encode() for p in packetize(bytes(n), 1, 64)]
        audio, _ = Modulator(cfg).transmission(frames, lead_in=0)
        # transmission() uses no per-frame lead-in; the service adds 0.1 s per frame
        expected = len(audio) / cfg.sample_rate + 0.10 * len(frames)
        assert estimate_airtime(cfg, n) == pytest.approx(expected, abs=0.01)


def test_sender_service_plays_every_frame():
    FakePlayer.played = []
    svc = SenderService(player_factory=FakePlayer)
    svc.start(ModemConfig(), PNG)
    assert wait_for(lambda: svc.status()["state"] == "done")
    st = svc.status()
    assert st["frames_sent"] == st["frames_total"] == 3  # 68 B = 2 data packets + END
    assert len(FakePlayer.played) == 3
    with pytest.raises(RuntimeError):
        svc._thread = threading.Thread(target=time.sleep, args=(0.5,))
        svc._thread.start()
        svc.start(ModemConfig(), PNG)  # busy


def test_receiver_service_reconstructs_image():
    cfg = ModemConfig()
    frames = [p.encode() for p in packetize(PNG, 7, 64)]
    audio = ChannelModel(snr_db=15, reverb_t60=0.3).apply(Modulator(cfg).transmission(frames)[0], cfg.sample_rate)
    svc = ReceiverService(mic_factory=fake_mic_from(audio))
    svc.start(cfg)
    assert wait_for(lambda: svc.status()["state"] == "complete")
    st = svc.status()
    assert svc.data() == PNG
    assert st["result"]["mime"] == "image/png" and st["received"] == st["total"] == 2
    assert any(e["kind"] == "done" for e in st["events"])


def test_receiver_warns_on_silent_microphone():
    cfg = ModemConfig()
    svc = ReceiverService(mic_factory=fake_mic_from(np.zeros(cfg.sample_rate * 3, dtype=np.float32)))
    svc.start(cfg)
    assert wait_for(lambda: svc.status()["warning"] is not None, timeout=5)
    svc.stop()
    assert wait_for(lambda: svc.status()["state"] == "stopped", timeout=5)


# ------------------------------------------------------------------ HTTP API


@pytest.fixture
def server():
    state = webapp.AppState()
    state.sender = SenderService(player_factory=FakePlayer)
    srv = webapp.make_server(0, state)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], state
    srv.shutdown()
    srv.server_close()


def request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request(method, path, body=body, headers=headers or {})
    res = conn.getresponse()
    data = res.read()
    conn.close()
    return res.status, data


def test_http_serves_ui_and_status(server):
    port, _ = server
    status, body = request(port, "GET", "/")
    assert status == 200 and b"SonicShare" in body
    status, body = request(port, "GET", "/api/status")
    assert status == 200 and json.loads(body)["receiver"]["state"] == "idle"
    status, body = request(port, "GET", "/api/estimate?bytes=100,2000")
    seconds = json.loads(body)["seconds"]
    assert status == 200 and seconds[0] < seconds[1]
    assert request(port, "GET", "/../app.py")[0] == 404


def test_http_rejects_cross_site_and_foreign_host(server):
    port, _ = server
    assert request(port, "POST", "/api/send", PNG)[0] == 403  # no X-SonicShare header
    assert request(port, "GET", "/api/status", headers={"Host": "evil.example:8765"})[0] == 403


def test_http_send_and_settings(server):
    port, state = server
    h = {"X-SonicShare": "1"}
    status, body = request(port, "POST", "/api/send", PNG, h)
    assert status == 200 and json.loads(body)["state"] == "transmitting"
    assert wait_for(lambda: state.sender.status()["state"] == "done")
    status, _ = request(port, "POST", "/api/settings", json.dumps({"baud": "100", "tones": "2000,3000"}), h)
    assert status == 200 and state.config().tones == (2000.0, 3000.0)
    assert request(port, "POST", "/api/settings", json.dumps({"baud": "7", "tones": "x"}), h)[0] == 400
    big = bytes(webapp.MAX_SEND_BYTES + 1)
    assert request(port, "POST", "/api/send", big, h)[0] == 413


# ------------------------------------------------------- browser microphone path


def simulated_audio(data, seed=0):
    cfg = ModemConfig()
    frames = [p.encode() for p in packetize(data, 9, 64)]
    tx = Modulator(cfg).transmission(frames)[0]
    return ChannelModel(snr_db=15, reverb_t60=0.3, seed=seed).apply(tx, cfg.sample_rate)


def test_receiver_with_pushed_audio():
    cfg = ModemConfig()
    mic = PushMicrophone()
    svc = ReceiverService()
    svc.start(cfg, mic, source="browser", idle_timeout=5)
    assert svc.status()["source"] == "browser"
    audio = simulated_audio(PNG)
    for i in range(0, len(audio), 4800):
        mic.push(audio[i : i + 4800])
    assert wait_for(lambda: svc.status()["state"] == "complete")
    assert svc.data() == PNG


def test_receiver_gives_up_when_pushed_audio_stops():
    svc = ReceiverService()
    svc.start(ModemConfig(), PushMicrophone(), idle_timeout=0.5)
    assert wait_for(lambda: svc.status()["state"] == "error", timeout=5)
    assert "No audio" in svc.status()["error"]


def test_start_replaces_running_session():
    svc = ReceiverService()
    svc.start(ModemConfig(), PushMicrophone())
    with pytest.raises(RuntimeError):
        svc.start(ModemConfig(), PushMicrophone())
    svc.start(ModemConfig(), PushMicrophone(), replace=True)
    assert svc.status()["state"] == "listening"
    svc.stop()


def test_http_browser_audio_flow(server):
    port, state = server
    h = {"X-SonicShare": "1"}
    # Audio before listening is refused.
    assert request(port, "POST", "/api/receive/audio", bytes(16), h)[0] == 409
    assert request(port, "POST", "/api/receive/start?rate=1000", None, h)[0] == 400
    status, body = request(port, "POST", "/api/receive/start?rate=48000", None, h)
    assert status == 200 and json.loads(body)["source"] == "browser"
    assert request(port, "POST", "/api/receive/audio", bytes(3), h)[0] == 400  # not float32
    audio = simulated_audio(PNG, seed=4).astype("<f4")
    for i in range(0, len(audio), 4800):
        code = request(port, "POST", "/api/receive/audio", audio[i : i + 4800].tobytes(), h)[0]
        if code == 409:  # transfer finished, session closed: the page stops streaming here
            break
        assert code == 204
    assert wait_for(lambda: state.receiver.status()["state"] == "complete")
    status, data = request(port, "GET", "/api/receive/data")
    assert status == 200 and data == PNG
    # A reloaded page can start a new session even if the old one never stopped.
    assert request(port, "POST", "/api/receive/start?rate=44100", None, h)[0] == 200
    assert request(port, "POST", "/api/receive/start?rate=44100", None, h)[0] == 200
    request(port, "POST", "/api/receive/stop", None, h)
    assert request(port, "POST", "/api/receive/audio", bytes(16), h)[0] == 409

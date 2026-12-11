#!/usr/bin/env python3
"""SonicShare app: a browser UI for sending and receiving images over sound.

Starts a small local web server (Python standard library only) and opens the UI
in your browser. The sender plays through this computer's speaker. The receiver
uses the microphone *through the browser*, which asks for permission; the page
streams the raw samples to this server, which decodes them. Nothing leaves this
computer except sound: the server only listens on 127.0.0.1.

    python app.py                 # open http://127.0.0.1:8765
    python app.py --port 9000 --no-browser
    python app.py --output-device 3
"""

from __future__ import annotations

import argparse
import json
import sys

import numpy as np
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from sonicshare.config import ConfigError, ModemConfig
from sonicshare.services import PushMicrophone, ReceiverService, SenderService, estimate_airtime, sniff_mime
from sonicshare.transport import DEFAULT_CHUNK

WEB_DIR = Path(__file__).resolve().parent / "web"
STATIC = {  # whitelist: URL path -> (file, content type)
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/mic-worklet.js": ("mic-worklet.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
MAX_SEND_BYTES = 64 * 1024  # ~3.6 h at the default speed; the UI warns long before this

SPEEDS = {"50": 0.020, "100": 0.010}  # baud -> symbol duration
TONE_PLANS = {
    "1000,2000": (1000.0, 2000.0),
    "1500,2500": (1500.0, 2500.0),
    "2000,3000": (2000.0, 3000.0),
}


BROWSER_SILENCE_MESSAGE = (
    "The microphone is sending pure silence. Check that the right microphone is selected "
    "(click the microphone icon in the address bar) and that it is not muted."
)
BROWSER_IDLE_TIMEOUT = 4.0  # seconds without audio from the page before giving up


class AppState:
    def __init__(self, output_device: int | None = None):
        self.sender = SenderService(device=output_device)
        self.receiver = ReceiverService()
        self.browser_mic: PushMicrophone | None = None  # audio source of the current session
        self.settings = {"baud": "50", "tones": "1000,2000"}
        self.lock = threading.Lock()

    def config(self) -> ModemConfig:
        with self.lock:
            s = dict(self.settings)
        tones = TONE_PLANS[s["tones"]]
        lo, hi = min(tones), max(tones)
        # Keep the chirp inside a band that comfortably covers the tones.
        return ModemConfig(
            tones=tones, symbol_duration=SPEEDS[s["baud"]],
            chirp_f_start=max(600.0, lo - 200), chirp_f_end=hi + 1200,
        )


class Handler(BaseHTTPRequestHandler):
    app: AppState  # set on the class by main()
    server_version = "SonicShare"

    # ------------------------------------------------------------ helpers

    def log_message(self, fmt, *args):  # quieter console: only errors
        if args and str(args[1]).startswith(("4", "5")):
            super().log_message(fmt, *args)

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, status: int = 200) -> None:
        self._send(status, json.dumps(obj).encode(), "application/json")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    def _host_ok(self) -> bool:
        # Defends against DNS-rebinding: only answer requests addressed to localhost.
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in ("127.0.0.1", "localhost", "[::1]")

    # ------------------------------------------------------------ routes

    def do_GET(self) -> None:
        if not self._host_ok():
            return self._error(HTTPStatus.FORBIDDEN, "bad host")
        url = urlparse(self.path)
        if url.path in STATIC:
            name, ctype = STATIC[url.path]
            try:
                return self._send(200, (WEB_DIR / name).read_bytes(), ctype)
            except OSError:
                return self._error(HTTPStatus.NOT_FOUND, "missing UI file")
        if url.path == "/api/status":
            app = self.app
            with app.lock:
                settings = dict(app.settings)
            return self._json({"settings": settings, "sender": app.sender.status(),
                               "receiver": app.receiver.status()})
        if url.path == "/api/estimate":
            q = parse_qs(url.query)
            try:
                sizes = [int(v) for v in q.get("bytes", ["0"])[0].split(",")]
            except ValueError:
                return self._error(HTTPStatus.BAD_REQUEST, "bytes must be integers")
            cfg = self.app.config()
            return self._json({"seconds": [estimate_airtime(cfg, max(n, 0)) for n in sizes],
                               "bit_rate": cfg.raw_bit_rate})
        if url.path == "/api/receive/data":
            data = self.app.receiver.data()
            if data is None:
                return self._error(HTTPStatus.NOT_FOUND, "nothing received yet")
            return self._send(200, data, sniff_mime(data))
        return self._error(HTTPStatus.NOT_FOUND, "not found")

    def do_POST(self) -> None:
        if not self._host_ok() or self.headers.get("X-SonicShare") != "1":
            # The custom header forces a CORS preflight, which we never approve,
            # so other websites cannot make this computer start transmitting.
            return self._error(HTTPStatus.FORBIDDEN, "forbidden")
        url = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_SEND_BYTES:
            return self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                               f"file is {length} bytes; the limit is {MAX_SEND_BYTES} bytes")
        body = self.rfile.read(length) if length else b""
        app = self.app
        try:
            if url.path == "/api/send":
                if not body:
                    return self._error(HTTPStatus.BAD_REQUEST, "no data")
                return self._json(app.sender.start(app.config(), body, DEFAULT_CHUNK))
            if url.path == "/api/send/cancel":
                app.sender.cancel()
                return self._json(app.sender.status())
            if url.path == "/api/receive/start":
                # The page has microphone permission and is about to stream audio.
                try:
                    rate = int(parse_qs(url.query).get("rate", ["48000"])[0])
                except ValueError:
                    return self._error(HTTPStatus.BAD_REQUEST, "rate must be an integer")
                if not 8000 <= rate <= 192_000:
                    return self._error(HTTPStatus.BAD_REQUEST, "unsupported sample rate")
                cfg = app.config().with_sample_rate(rate)  # ConfigError if the tones don't fit
                mic = PushMicrophone()
                status = app.receiver.start(
                    cfg, mic, source="browser", silence_message=BROWSER_SILENCE_MESSAGE,
                    idle_timeout=BROWSER_IDLE_TIMEOUT, replace=True,
                )
                app.browser_mic = mic
                return self._json(status)
            if url.path == "/api/receive/audio":
                # One block of float32 little-endian mono samples from the page.
                mic = app.browser_mic
                if mic is None or not app.receiver.busy:
                    return self._error(HTTPStatus.CONFLICT, "not listening")
                if len(body) % 4:
                    return self._error(HTTPStatus.BAD_REQUEST, "audio must be float32 samples")
                mic.push(np.frombuffer(body, dtype="<f4").copy())
                return self._send(HTTPStatus.NO_CONTENT, b"", "text/plain")
            if url.path == "/api/receive/stop":
                app.receiver.stop()
                app.browser_mic = None
                return self._json(app.receiver.status())
            if url.path == "/api/settings":
                if app.sender.busy or app.receiver.busy:
                    return self._error(HTTPStatus.CONFLICT, "stop sending/listening before changing settings")
                new = json.loads(body or b"{}")
                if new.get("baud") not in SPEEDS or new.get("tones") not in TONE_PLANS:
                    return self._error(HTTPStatus.BAD_REQUEST, "unknown speed or tone plan")
                with app.lock:
                    app.settings = {"baud": new["baud"], "tones": new["tones"]}
                return self._json(app.settings)
        except RuntimeError as exc:  # already busy
            return self._error(HTTPStatus.CONFLICT, str(exc))
        except (ValueError, ConfigError) as exc:
            return self._error(HTTPStatus.BAD_REQUEST, str(exc))
        return self._error(HTTPStatus.NOT_FOUND, "not found")


def make_server(port: int, app: AppState) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    return server


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true", help="don't open the browser automatically")
    p.add_argument("--output-device", type=int, default=None,
                   help="speaker index (receiver.py --list-devices); the microphone is chosen in the browser")
    args = p.parse_args()

    try:
        server = make_server(args.port, AppState(args.output_device))
    except OSError as exc:
        print(f"error: cannot start on port {args.port}: {exc} (try --port 9000)", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{args.port}/"
    print(f"SonicShare is running at {url}")
    print("Open it in two browser windows to send and receive on this computer. Ctrl+C to quit.")
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

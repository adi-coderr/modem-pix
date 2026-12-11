#!/usr/bin/env python3
"""Serve the SonicShare web app (../public) locally, the same way Vercel does.

The app is fully client-side: encoding, playback, recording and decoding all
run in the browser. This server only hands out the static files, so you can use
the app without deploying it. It listens on 127.0.0.1 only; browsers treat
localhost as a secure origin, so the microphone and offline mode work here.

    python app.py                 # http://127.0.0.1:8765
    python app.py --port 9000 --no-browser
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import webbrowser
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PUBLIC_DIR = Path(__file__).resolve().parents[1] / "public"
VERCEL_JSON = Path(__file__).resolve().parents[1] / "vercel.json"


def vercel_headers() -> dict[str, str]:
    """The headers vercel.json applies to every path, so local == deployed."""
    try:
        config = json.loads(VERCEL_JSON.read_text())
    except (OSError, ValueError):
        return {}
    for rule in config.get("headers", []):
        if rule.get("source") == "/(.*)":
            return {h["key"]: h["value"] for h in rule["headers"]}
    return {}


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".js": "text/javascript; charset=utf-8",
        ".webmanifest": "application/manifest+json",
        ".svg": "image/svg+xml",
    }
    extra_headers: dict[str, str] = {}

    def end_headers(self) -> None:
        for key, value in self.extra_headers.items():
            self.send_header(key, value)
        self.send_header("Cache-Control", "no-cache")  # always pick up edits while developing
        super().end_headers()

    def log_message(self, fmt, *args):  # only report errors
        if args and str(args[1]).startswith(("4", "5")):
            super().log_message(fmt, *args)


def make_server(port: int, directory: Path = PUBLIC_DIR) -> ThreadingHTTPServer:
    handler = partial(type("BoundHandler", (Handler,), {"extra_headers": vercel_headers()}), directory=str(directory))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    return server


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true", help="don't open the browser automatically")
    args = p.parse_args()
    if not (PUBLIC_DIR / "index.html").is_file():
        print(f"error: web app not found in {PUBLIC_DIR}", file=sys.stderr)
        return 1
    try:
        server = make_server(args.port)
    except OSError as exc:
        print(f"error: cannot start on port {args.port}: {exc} (try --port 9000)", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{args.port}/"
    print(f"SonicShare is running at {url}  (Ctrl+C to quit)", flush=True)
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

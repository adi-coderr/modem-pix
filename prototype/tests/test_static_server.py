"""Local server for the web app: serves public/ with the same headers as Vercel."""

import http.client
import json
import threading
from pathlib import Path

import pytest

import app as webapp

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def port():
    srv = webapp.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def get(port, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", path)
    res = conn.getresponse()
    body = res.read()
    conn.close()
    return res, body


def test_serves_app_with_correct_types(port):
    res, body = get(port, "/")
    assert res.status == 200 and b"SonicShare" in body
    for path in ("/app.js", "/modem/receiver.js", "/mic-worklet.js", "/sw.js"):
        res, _ = get(port, path)
        assert res.status == 200 and res.getheader("Content-Type").startswith("text/javascript"), path
    assert get(port, "/manifest.webmanifest")[0].getheader("Content-Type") == "application/manifest+json"


def test_applies_vercel_security_headers(port):
    res, _ = get(port, "/")
    assert "microphone=(self)" in res.getheader("Permissions-Policy")
    assert "default-src 'self'" in res.getheader("Content-Security-Policy")


def test_no_access_outside_public(port):
    assert get(port, "/../prototype/app.py")[0].status == 404
    assert get(port, "/%2e%2e/vercel.json")[0].status == 404


def test_every_file_the_service_worker_caches_exists():
    sw = (ROOT / "public" / "sw.js").read_text()
    listed = sw[sw.index("[") : sw.index("];") + 1]
    for asset in json.loads(listed.replace("'", '"').replace(",\n]", "]")):
        target = ROOT / "public" / (asset[2:] or "index.html")
        assert target.is_file(), f"sw.js caches missing file {asset}"


def test_every_module_is_cached_offline():
    sw = (ROOT / "public" / "sw.js").read_text()
    for js in (ROOT / "public" / "modem").glob("*.js"):
        assert f"./modem/{js.name}" in sw, f"{js.name} is not in the service worker cache list"

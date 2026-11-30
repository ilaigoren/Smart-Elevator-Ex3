"""ESP32 firmware emulator for hardware-in-the-loop (HIL) testing without a board.

It loads the *actual* MicroPython firmware module
(``esp32/micropython/esp32_allocator.py`` + its ``dd_core.py``) under CPython
and serves its ``handle_http`` over a real TCP socket, so the PC bridge,
the JSON protocol and the firmware request handling are all exercised.

Usage::

    python tools/esp32_emulator.py --port 8080 [--latency-ms 15]
    python -m src.main run --mode ESP32 --esp32-host 127.0.0.1 --esp32-port 8080
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

FIRMWARE_DIR = Path(__file__).resolve().parents[1] / "esp32" / "micropython"


def load_firmware():
    """Import esp32_allocator.py exactly as MicroPython would (dd_core beside it)."""
    if str(FIRMWARE_DIR) not in sys.path:
        sys.path.insert(0, str(FIRMWARE_DIR))
    spec = importlib.util.spec_from_file_location("esp32_allocator_fw", FIRMWARE_DIR / "esp32_allocator.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def make_handler(fw, latency_ms: float):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _serve(self, method: str) -> None:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = self.rfile.read(length) if length else b""
            if latency_ms:
                time.sleep(latency_ms / 2000.0)      # half on the way in ...
            status, obj = fw.handle_http(method, self.path, body)
            raw = fw.http_response(status, obj)
            if latency_ms:
                time.sleep(latency_ms / 2000.0)      # ... half on the way out
            self.wfile.write(raw)
            self.close_connection = True

        def do_GET(self) -> None:  # noqa: N802
            self._serve("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._serve("POST")

        def log_message(self, *args) -> None:  # silence
            pass

    return Handler


def start_emulator(host: str = "127.0.0.1", port: int = 0, latency_ms: float = 0.0):
    """Start in a daemon thread. Returns ``(server, port)``; call ``server.shutdown()``."""
    fw = load_firmware()
    srv = ThreadingHTTPServer((host, port), make_handler(fw, latency_ms))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--latency-ms", type=float, default=0.0, help="added round-trip delay to mimic WiFi")
    a = ap.parse_args(argv)
    srv, port = start_emulator(a.host, a.port, a.latency_ms)
    print(f"ESP32 emulator serving firmware on http://{a.host}:{port}  (Ctrl+C to stop)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()

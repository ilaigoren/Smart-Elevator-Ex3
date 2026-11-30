"""ESP32 Destination-Dispatch allocator firmware (MicroPython).

Runs the *same* ``dd_core.py`` as the PC simulator and exposes it over

* WiFi  - minimal HTTP/1.1 REST server: ``GET /health``, ``POST /allocate``
* BLE   - Nordic-UART-style GATT service, newline-terminated JSON frames

Both transports are served from one cooperative loop (``select.poll`` with a
short timeout), so heavy work never runs inside a BLE interrupt.

The protocol-level functions (``handle_http``, ``handle_line``) have no
hardware imports, which lets ``tools/esp32_emulator.py`` run this very file
under CPython for hardware-in-the-loop tests without a board.
"""
import json
import time

try:
    _ticks_us = time.ticks_us
    _ticks_diff = time.ticks_diff
except AttributeError:  # CPython (emulator / tests)
    def _ticks_us():
        return int(time.perf_counter() * 1000000)
    def _ticks_diff(a, b):
        return a - b

import dd_core

VERSION = "1.0.0"
STATS = {"requests": 0, "errors": 0, "last_compute_us": 0, "max_compute_us": 0}


# ---------------------------------------------------------------------------
# Transport-independent protocol
# ---------------------------------------------------------------------------
def allocate_json(body):
    """bytes/str JSON payload -> response dict (raises on bad input)."""
    payload = json.loads(body)
    t0 = _ticks_us()
    resp = dd_core.handle_allocate(payload)
    dt = _ticks_diff(_ticks_us(), t0)
    STATS["requests"] += 1
    STATS["last_compute_us"] = dt
    if dt > STATS["max_compute_us"]:
        STATS["max_compute_us"] = dt
    resp["compute_us"] = dt
    return resp


def health():
    return {"status": "ok", "algo": "DD", "version": VERSION, "stats": STATS}


def handle_http(method, path, body):
    """Return ``(status_code, response_dict)``."""
    if method == "GET" and path in ("/", "/health"):
        return 200, health()
    if method == "POST" and path == "/allocate":
        try:
            return 200, allocate_json(body)
        except Exception as exc:  # malformed JSON or missing keys
            STATS["errors"] += 1
            return 400, {"error": str(exc)}
    return 404, {"error": "not found"}


def handle_line(line):
    """BLE frame (one JSON request without the newline) -> response bytes."""
    try:
        resp = allocate_json(line)
    except Exception as exc:
        STATS["errors"] += 1
        resp = {"error": str(exc)}
    return json.dumps(resp).encode() + b"\n"


_REASONS = {200: "OK", 400: "Bad Request", 404: "Not Found", 500: "Internal Server Error"}


def http_response(status, obj):
    body = json.dumps(obj).encode()
    head = "HTTP/1.1 %d %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % (
        status, _REASONS.get(status, "OK"), len(body))
    return head.encode() + body


def serve_http_connection(conn):
    """Read one HTTP request from a connected socket and answer it."""
    conn.settimeout(5)
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(512)
        if not chunk:
            return
        data += chunk
        if len(data) > 16384:
            conn.sendall(http_response(400, {"error": "headers too large"}))
            return
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    parts = lines[0].split(" ")
    method, path = parts[0], parts[1] if len(parts) > 1 else "/"
    length = 0
    for h in lines[1:]:
        if h.lower().startswith("content-length:"):
            length = int(h.split(":", 1)[1].strip())
    while len(body) < length:
        chunk = conn.recv(min(2048, length - len(body)))
        if not chunk:
            break
        body += chunk
    status, obj = handle_http(method, path, body)
    conn.sendall(http_response(status, obj))


# ---------------------------------------------------------------------------
# Hardware: WiFi, LED, BLE (imported lazily - MicroPython only)
# ---------------------------------------------------------------------------
def connect_wifi(cfg):
    import network
    sta = network.WLAN(network.STA_IF)
    sta.active(True)
    if cfg.WIFI_SSID and cfg.WIFI_SSID != "YOUR_WIFI_SSID":
        print("WiFi: connecting to", cfg.WIFI_SSID)
        sta.connect(cfg.WIFI_SSID, cfg.WIFI_PASSWORD)
        t0 = time.time()
        while not sta.isconnected() and time.time() - t0 < cfg.WIFI_CONNECT_TIMEOUT_S:
            time.sleep(0.25)
        if sta.isconnected():
            try:
                sta.config(pm=0xa11140)  # disable power save -> lower latency
            except Exception:
                pass
            ip = sta.ifconfig()[0]
            print("WiFi: station IP", ip)
            return ip
    sta.active(False)
    ap = network.WLAN(network.AP_IF)
    ap.active(True)
    ap.config(essid=cfg.AP_SSID, password=cfg.AP_PASSWORD, authmode=3)
    ip = ap.ifconfig()[0]
    print("WiFi: access point", cfg.AP_SSID, "IP", ip)
    return ip


class Led:
    def __init__(self, pin):
        self.pin = None
        if pin is not None:
            from machine import Pin
            self.pin = Pin(pin, Pin.OUT)

    def set(self, on):
        if self.pin is not None:
            self.pin.value(1 if on else 0)


def run():
    import socket
    import select
    import config as cfg

    led = Led(cfg.STATUS_LED_PIN)
    led.set(True)
    poller = select.poll()
    srv = None
    if cfg.ENABLE_HTTP:
        ip = connect_wifi(cfg)
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", cfg.HTTP_PORT))
        srv.listen(4)
        poller.register(srv, select.POLLIN)
        print("HTTP: listening on http://%s:%d" % (ip, cfg.HTTP_PORT))

    ble = None
    if cfg.ENABLE_BLE:
        from ble_server import BleUartServer
        ble = BleUartServer(cfg.BLE_NAME, handle_line)
        print("BLE: advertising as", cfg.BLE_NAME)

    led.set(False)
    while True:
        if srv is not None:
            if poller.poll(20):          # only the listening socket is registered
                conn, _ = srv.accept()
                led.set(True)
                try:
                    serve_http_connection(conn)
                except Exception as exc:
                    print("HTTP error:", exc)
                finally:
                    conn.close()
                    led.set(False)
        else:
            time.sleep_ms(20)
        if ble is not None and ble.poll():
            led.set(True)
            led.set(False)

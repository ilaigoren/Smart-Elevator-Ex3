"""Hardware Communication Bridge (PC side).

The simulator never talks to an allocator directly; it talks to a
:class:`HardwareBridge`.  This makes the allocation location a configuration
detail (``allocation_mode`` = ``LOCAL`` | ``ESP32``):

* :class:`LocalBridge`      - in-process call to an :class:`Allocator` on
                              exact simulator snapshots (reference for HIL).
* :class:`Esp32HttpBridge`  - HTTP ``POST /allocate`` to the ESP32 over WiFi.
* :class:`Esp32BleBridge`   - Nordic-UART-style GATT exchange over BLE
                              (requires the optional ``bleak`` package).

Wire protocol (identical for HTTP and BLE)::

    request  {"req": {"id", "src", "dst"},
              "elevators": [<Elevator.snapshot()>...]}     # each with "phys"
    response {"request_id": ..., "elevator_id": int, "costs": [float...], "algo": "DD"}

The firmware has no notion of per-car floor sets, so the bridge sends only
the cars that stop at both ``src`` and ``dst`` (contract rule 8 holds for
whatever the board answers).  ``elevator_id`` is the car index.

BLE framing: UTF-8 JSON terminated by ``\\n``, split into chunks no larger
than the negotiated ATT payload.

If the board does not answer within ``timeout_sec`` and
``fallback_to_local`` is enabled, the bridge allocates locally and marks the
result ``FALLBACK`` so the run still completes and the HIL report shows it.
"""
from __future__ import annotations

import asyncio
import http.client
import json
import threading
import time
from abc import ABC, abstractmethod
from typing import Optional, Sequence

from .allocator import Allocator
from .models import AllocationResult, CallRequest

# Nordic UART Service UUIDs (understood by nRF Connect & friends)
BLE_SERVICE_UUID = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
BLE_RX_UUID = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"   # PC -> ESP32 (write)
BLE_TX_UUID = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"   # ESP32 -> PC (notify)


class BridgeError(RuntimeError):
    pass


def build_payload(request: CallRequest, states: Sequence[dict]) -> dict:
    return {"req": request.to_wire(), "elevators": list(states)}


def eligible_states(request: CallRequest, states: Sequence[dict], config) -> list[dict]:
    cars = config.building.elevators
    return [s for s in states if cars[int(s["id"])].serves(request.src, request.dst)]


def healthy_states(states: Sequence[dict]) -> list[dict]:
    """Wire-format states the board may choose from.

    Cars with an active door-obstruction alarm are withheld (the firmware has
    no notion of faults) unless every car is faulted.  The local-only
    ``obstructed`` key is stripped so the wire format stays unchanged.
    """
    ok = [s for s in states if not s.get("obstructed")] or list(states)
    return [{k: v for k, v in s.items() if k != "obstructed"} for s in ok]


def parse_response(raw: bytes | str, states: Sequence[dict]) -> tuple[int, list[float]]:
    data = json.loads(raw)
    eid = int(data["elevator_id"])
    if eid not in {int(s["id"]) for s in states}:
        raise BridgeError(f"ESP32 returned unknown elevator id {eid}")
    return eid, [float(c) for c in data.get("costs", [])]


class HardwareBridge(ABC):
    """Abstract allocation endpoint."""

    name = "ABSTRACT"

    @abstractmethod
    def allocate(self, request: CallRequest, states: Sequence[dict]) -> AllocationResult: ...

    def close(self) -> None:  # pragma: no cover - default no-op
        pass

    def __enter__(self) -> "HardwareBridge":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class LocalBridge(HardwareBridge):
    name = "LOCAL"

    def __init__(self, allocator: Allocator) -> None:
        self.allocator = allocator

    def allocate(self, request: CallRequest, states: Sequence[dict]) -> AllocationResult:
        t0 = time.perf_counter()
        eid = self.allocator.select(request, states)
        return AllocationResult(eid, (time.perf_counter() - t0) * 1000.0, "LOCAL", list(self.allocator.last_costs))


class _RemoteBridge(HardwareBridge):
    """Common fallback handling for remote transports."""

    source = "ESP32"

    #: circuit breaker: after this many consecutive failures, skip the board ...
    BREAKER_THRESHOLD = 3
    #: ... for this many requests before probing it again
    BREAKER_COOLDOWN = 25

    def __init__(self, config, fallback: Optional[Allocator], timeout_sec: float) -> None:
        self.config = config
        self.fallback = fallback
        self.timeout_sec = timeout_sec
        self.errors: list[str] = []
        self._consecutive_failures = 0
        self._skip = 0

    @abstractmethod
    def _exchange(self, payload: bytes) -> bytes: ...

    def _fallback(self, request: CallRequest, states: Sequence[dict], t0: float) -> AllocationResult:
        assert self.fallback is not None
        eid = self.fallback.select(request, states)
        return AllocationResult(eid, (time.perf_counter() - t0) * 1000.0, "FALLBACK", list(self.fallback.last_costs))

    def allocate(self, request: CallRequest, states: Sequence[dict]) -> AllocationResult:
        t0 = time.perf_counter()
        if self._skip > 0 and self.fallback is not None:   # board considered offline
            self._skip -= 1
            return self._fallback(request, states, t0)
        wire_states = healthy_states(eligible_states(request, states, self.config))
        if not wire_states:
            raise BridgeError(f"request {request.request_id}: no elevator stops at both floors")
        payload = json.dumps(build_payload(request, wire_states), separators=(",", ":")).encode()
        try:
            raw = self._exchange(payload)
            eid, costs = parse_response(raw, wire_states)
            self._consecutive_failures = 0
            return AllocationResult(eid, (time.perf_counter() - t0) * 1000.0, self.source, costs)
        except Exception as exc:  # network errors, timeouts, bad JSON
            self.errors.append(f"req {request.request_id}: {type(exc).__name__}: {exc}")
            if self.fallback is None:
                raise BridgeError(str(exc)) from exc
            self._consecutive_failures += 1
            if self._consecutive_failures >= self.BREAKER_THRESHOLD:
                self._skip = self.BREAKER_COOLDOWN
                self._consecutive_failures = 0
            return self._fallback(request, states, t0)


class Esp32HttpBridge(_RemoteBridge):
    """HTTP/1.1 client for the ESP32 REST endpoint ``POST /allocate``."""

    name = "ESP32-HTTP"
    source = "ESP32-HTTP"

    def __init__(self, host: str, port: int, config, fallback: Optional[Allocator] = None,
                 timeout_sec: float = 1.5) -> None:
        super().__init__(config, fallback, timeout_sec)
        self.host, self.port = host, port

    def health(self) -> dict:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout_sec)
        try:
            conn.request("GET", "/health")
            resp = conn.getresponse()
            return json.loads(resp.read())
        finally:
            conn.close()

    def _exchange(self, payload: bytes) -> bytes:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout_sec)
        try:
            conn.request("POST", "/allocate", body=payload,
                         headers={"Content-Type": "application/json", "Connection": "close"})
            resp = conn.getresponse()
            body = resp.read()
            if resp.status != 200:
                raise BridgeError(f"HTTP {resp.status}: {body[:200]!r}")
            return body
        finally:
            conn.close()


class Esp32BleBridge(_RemoteBridge):
    """BLE GATT client (Nordic UART layout) built on ``bleak``.

    ``bleak`` is asyncio-based; this class runs its own event loop on a
    background thread so the synchronous simulator can call ``allocate``.
    """

    name = "ESP32-BLE"
    source = "ESP32-BLE"

    def __init__(self, device_name: str, config, fallback: Optional[Allocator] = None,
                 timeout_sec: float = 3.0, address: Optional[str] = None) -> None:
        super().__init__(config, fallback, timeout_sec)
        try:
            import bleak  # noqa: F401
        except ImportError as exc:  # pragma: no cover - depends on host
            raise BridgeError("BLE transport needs 'pip install bleak'") from exc
        self.device_name = device_name
        self.address = address
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        self._client = None
        self._rx_buf = bytearray()
        self._line: Optional[asyncio.Future] = None
        self._run(self._connect(), timeout=15.0)

    def _run(self, coro, timeout: float):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    async def _connect(self) -> None:  # pragma: no cover - needs hardware
        from bleak import BleakClient, BleakScanner
        address = self.address
        if address is None:
            dev = await BleakScanner.find_device_by_name(self.device_name, timeout=10.0)
            if dev is None:
                raise BridgeError(f"BLE device '{self.device_name}' not found")
            address = dev.address
        self._client = BleakClient(address)
        await self._client.connect()
        await self._client.start_notify(BLE_TX_UUID, self._on_notify)

    def _on_notify(self, _handle, data: bytearray) -> None:  # pragma: no cover
        self._rx_buf.extend(data)
        if b"\n" in self._rx_buf and self._line is not None and not self._line.done():
            line, _, rest = bytes(self._rx_buf).partition(b"\n")
            self._rx_buf = bytearray(rest)
            self._line.set_result(line)

    async def _send(self, payload: bytes) -> bytes:  # pragma: no cover - needs hardware
        assert self._client is not None
        self._line = self._loop.create_future()
        chunk = max(20, getattr(self._client, "mtu_size", 23) - 3)
        frame = payload + b"\n"
        for i in range(0, len(frame), chunk):
            await self._client.write_gatt_char(BLE_RX_UUID, frame[i:i + chunk], response=True)
        return await asyncio.wait_for(self._line, self.timeout_sec)

    def _exchange(self, payload: bytes) -> bytes:  # pragma: no cover - needs hardware
        return self._run(self._send(payload), timeout=self.timeout_sec + 1.0)

    def close(self) -> None:  # pragma: no cover - needs hardware
        if self._client is not None:
            try:
                self._run(self._client.disconnect(), timeout=5.0)
            except Exception:
                pass
        self._loop.call_soon_threadsafe(self._loop.stop)


def make_bridge(cfg, allocator: Allocator) -> HardwareBridge:
    """ESP32 hardware-in-the-loop bridge for ``allocation_mode == "ESP32"``."""
    if cfg.simulation.algorithm != "DD":
        raise BridgeError("ESP32 mode runs the Destination Dispatch firmware; set algorithm to 'DD'")
    h = cfg.esp32
    fallback = allocator if h.fallback_to_local else None
    if h.transport == "HTTP":
        return Esp32HttpBridge(h.host, h.port, cfg.contract, fallback, h.timeout_sec)
    return Esp32BleBridge(h.ble_device_name, cfg.contract, fallback, h.timeout_sec)

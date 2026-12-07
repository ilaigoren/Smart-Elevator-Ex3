"""Live ESP32 monitor & I/O inspector (backend of the dashboard's "ESP32 Live" view).

The browser never talks to the board directly (no CORS, no reflashing): the
dashboard server proxies every exchange and reports exactly what crossed the
wire.

* ``GET  /api/hw/info``                     defaults, floors, car names
* ``GET  /api/hw/health?host=..&port=..``   proxied ``GET /health`` + round trip
* ``POST /api/hw/allocate``                 one call sent to the board's
  ``POST /allocate``; the PC reference decision is computed on the *same*
  payload, so ``match`` is a direct firmware-vs-reference parity check
* ``GET  /api/hw/log?since=<seq>``          transactions newer than ``seq``
* ``POST /api/hw/clear``                    empty the log

``allocate`` body: ``{"host", "port", "src", "dst", "preset"}`` where
``preset`` picks the elevator snapshot sent to the board:

``live``  the dashboard's running simulation, as it is right now
``busy``  a private, continuously advancing DD simulation with lunch traffic
          (realistic loaded cars even while the live run is paused)
``idle``  every car parked at its initial floor

``"random": true`` instead of ``src``/``dst`` draws a servable pair.  The
inspector never changes the live simulation.
"""
from __future__ import annotations

import http.client
import json
import random
import re
import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Optional

from ..core.allocator import DestinationDispatchAllocator
from ..core.esp32_bridge import build_payload, eligible_states, healthy_states
from ..core.models import CallRequest
from ..generator.request_generator import RequestGenerator
from ..simulator.engine import Simulator, reference_bridge

if TYPE_CHECKING:  # pragma: no cover
    from .dashboard import LiveSession

#: board address the view starts with unless ``--esp32-host`` is given
DEFAULT_HW_HOST = "192.168.1.191"
PRESETS = ("live", "busy", "idle")
_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?$")
RX_LIMIT = 64 * 1024          # bytes of raw board response kept per transaction
COST_TOL = 1e-6               # |board cost - reference cost| still counted as equal


def check_endpoint(host, port) -> tuple[str, int]:
    host = str(host or "").strip()
    if not _HOST_RE.match(host):
        raise ValueError(f"invalid ESP32 host '{host}'")
    try:
        port = 80 if port in (None, "") else int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid port '{port}'") from exc
    if not 1 <= port <= 65535:
        raise ValueError(f"invalid port {port}")
    return host, port


class _BusyBuilding:
    """A private DD simulation that keeps running lunch traffic, so the
    ``busy`` preset always has moving, loaded cars with queued calls."""

    def __init__(self, cfg, seed: int = 7) -> None:
        self.cfg = cfg.with_overrides(simulation={"algorithm": "DD", "allocation_mode": "LOCAL"})
        self.seed = seed
        self.rng = random.Random(seed)
        self.lock = threading.Lock()
        self.sim: Optional[Simulator] = None

    def _restart(self) -> None:
        self.seed += 1
        reqs = RequestGenerator(self.cfg.contract, "lunch", seed=self.seed, rate_per_min=24,
                                duration_sec=600).generate()
        self.sim = Simulator(self.cfg, reqs, bridge=reference_bridge(self.cfg))
        for _ in range(int(60 / self.sim.dt)):        # warm up: cars already busy
            self.sim.step()

    def snapshot(self) -> tuple[float, list[dict]]:
        with self.lock:
            if self.sim is None or self.sim.now > 560:
                self._restart()
            for _ in range(int(self.rng.uniform(3, 12) / self.sim.dt)):
                self.sim.step()
            return self.sim.now, self.sim.building.snapshots()


class HardwareInspector:
    def __init__(self, session: "LiveSession", host: str = DEFAULT_HW_HOST, port: int = 80,
                 timeout_sec: float = 2.5, max_log: int = 500) -> None:
        self.session = session
        self.default_host, self.default_port = host, port
        self.timeout = timeout_sec
        self.lock = threading.Lock()
        self.log: deque[dict] = deque(maxlen=max_log)
        self.seq = 0
        self.epoch = int(time.time() * 1000)     # changes on clear: lets other tabs resync
        self.rng = random.Random()
        self._busy: Optional[_BusyBuilding] = None

    # ------------------------------------------------------------- helpers
    @property
    def contract(self):
        return self.session.base_cfg.contract

    def _names(self) -> list[str]:
        return [e.id for e in self.contract.building.elevators]

    def info(self) -> dict:
        b = self.contract.building
        return {"host": self.default_host, "port": self.default_port, "presets": list(PRESETS),
                "floors": list(b.floors), "lobby": b.lobby_floor, "cars": self._names(),
                "timeout_sec": self.timeout}

    def _states(self, preset: str) -> tuple[float, list[dict]]:
        if preset == "live":
            with self.session.lock:
                return self.session.sim.now, self.session.sim.building.snapshots()
        if preset == "busy":
            if self._busy is None:
                self._busy = _BusyBuilding(self.session.base_cfg)
            return self._busy.snapshot()
        if preset == "idle":
            cfg = self.session.base_cfg
            return 0.0, Simulator(cfg, [], bridge=reference_bridge(cfg)).building.snapshots()
        raise ValueError(f"unknown preset '{preset}', choose from {list(PRESETS)}")

    def _random_pair(self) -> tuple[int, int]:
        floors = list(self.contract.building.floors)
        for _ in range(500):
            src, dst = self.rng.sample(floors, 2)
            if self.contract.serving(src, dst):
                return src, dst
        raise ValueError("no servable floor pair found")

    # --------------------------------------------------------------- board
    def health(self, host=None, port=None) -> dict:
        host, port = check_endpoint(host or self.default_host, self.default_port if port in (None, "") else port)
        out = {"host": host, "port": port, "url": f"http://{host}:{port}/health", "method": "GET",
               "online": False, "status": None, "ms": None, "rx_payload": None, "rx_json": None,
               "error": None, "checked_at": time.time()}
        conn = http.client.HTTPConnection(host, port, timeout=min(self.timeout, 2.0))
        t0 = time.perf_counter()
        try:
            conn.request("GET", "/health", headers={"Connection": "close"})
            resp = conn.getresponse()
            raw = resp.read(RX_LIMIT)
            out["ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            out["status"] = resp.status
            out["rx_payload"] = raw.decode("utf-8", "replace")
            out["rx_json"] = json.loads(raw)
            out["online"] = resp.status == 200 and out["rx_json"].get("status") == "ok"
        except Exception as exc:  # unreachable, timeout, not JSON
            out["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            conn.close()
        return out

    def allocate(self, body: dict) -> dict:
        port = body.get("port")
        host, port = check_endpoint(body.get("host") or self.default_host,
                                    self.default_port if port in (None, "") else port)
        preset = str(body.get("preset", "live"))
        if body.get("random"):
            src, dst = self._random_pair()
        else:
            src, dst = int(body["src"]), int(body["dst"])
            if src == dst:
                raise ValueError("source and destination floor must differ")
            if not self.contract.serving(src, dst):
                raise ValueError(f"no elevator stops at both {src} and {dst}")
        sim_t, states = self._states(preset)
        with self.lock:
            self.seq += 1
            seq = self.seq
        req = CallRequest(f"HW{seq}", round(sim_t, 3), src, dst)
        wire = healthy_states(eligible_states(req, states, self.contract))
        payload = build_payload(req, wire)
        tx = json.dumps(payload, separators=(",", ":")).encode()

        ref = DestinationDispatchAllocator(self.contract)
        t0 = time.perf_counter()
        ref_id = ref.select(req, wire)
        ref_ms = (time.perf_counter() - t0) * 1000.0

        names = self._names()
        rec = {"seq": seq, "epoch": self.epoch, "request_id": req.request_id, "at": time.time(),
               "src": src, "dst": dst, "preset": preset, "sim_time": round(sim_t, 2),
               "host": host, "port": port, "url": f"http://{host}:{port}/allocate", "method": "POST",
               "tx_payload": payload, "tx_bytes": len(tx),
               "status": None, "ms": None, "rx_payload": None, "rx_json": None, "rx_bytes": 0,
               "esp_id": None, "esp_name": None, "esp_costs": None,
               "ref_id": ref_id, "ref_name": names[ref_id], "ref_costs": [round(c, 6) for c in ref.last_costs],
               "ref_ms": round(ref_ms, 3), "match": None, "costs_match": None, "max_cost_diff": None,
               "error": None}
        conn = http.client.HTTPConnection(host, port, timeout=self.timeout)
        t0 = time.perf_counter()
        try:
            conn.request("POST", "/allocate", body=tx,
                         headers={"Content-Type": "application/json", "Connection": "close"})
            resp = conn.getresponse()
            raw = resp.read(RX_LIMIT)
            rec["ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            rec["status"], rec["rx_bytes"] = resp.status, len(raw)
            rec["rx_payload"] = raw.decode("utf-8", "replace")
            data = json.loads(raw)
            rec["rx_json"] = data
            if resp.status != 200:
                raise ValueError(f"HTTP {resp.status}")
            eid = int(data["elevator_id"])
            if eid not in {int(s["id"]) for s in wire}:
                raise ValueError(f"board chose elevator {eid}, which was not in the payload")
            rec["esp_id"], rec["esp_name"] = eid, names[eid]
            rec["match"] = eid == ref_id
            costs = data.get("costs")
            if isinstance(costs, list) and len(costs) == len(ref.last_costs):
                rec["esp_costs"] = costs
                diff = max((abs(float(a) - float(b)) for a, b in zip(costs, ref.last_costs)), default=0.0)
                rec["max_cost_diff"] = diff
                rec["costs_match"] = diff <= COST_TOL * max(1.0, max(map(abs, ref.last_costs), default=1.0))
        except Exception as exc:  # unreachable, timeout, bad JSON, bad answer
            rec["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            conn.close()
        with self.lock:
            if rec["epoch"] == self.epoch:
                self.log.append(rec)
        return rec

    # ----------------------------------------------------------------- log
    def entries(self, since: int = 0, epoch: Optional[int] = None) -> dict:
        with self.lock:
            if epoch is not None and epoch != self.epoch:
                since = 0                              # log was cleared: resend everything
            return {"epoch": self.epoch, "last": self.seq,
                    "entries": [r for r in self.log if r["seq"] > since]}

    def clear(self) -> dict:
        with self.lock:
            self.log.clear()
            self.epoch = max(self.epoch + 1, int(time.time() * 1000))
            return {"epoch": self.epoch, "last": self.seq, "entries": []}

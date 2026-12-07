"""Real-time web dashboard (zero dependencies: stdlib HTTP server + HTML/JS canvas).

Run::

    python -m src.gui.dashboard                 # http://127.0.0.1:8765
    python -m src.gui.dashboard --open --port 9000
    python -m src.gui.dashboard --mode ESP32 --esp32-host 127.0.0.1 --esp32-port 8080   # HIL

The simulation runs in a background thread at an adjustable speed-up.  The
browser polls ``GET /api/state`` ~10x per second and sends commands with
``POST /api/control`` (run/pause/step/reset/obstruct), ``POST /api/call``
(manual destination calls) and ``POST /api/compare`` (FCFS vs SCAN vs DD on the
loaded traffic).  ``GET /api/export/output.csv`` downloads the contract
``output.csv`` of the live run (ASSIGN/PICKUP/DROPOFF rows).
``GET /api/race?profile=up_peak&rate=12&duration=300&seed=42`` runs the
three-way lock-step race (FCFS / SCAN / DD on one request list) and returns
the time-stepped frames replayed by the 3D race view.
``/api/hw/*`` backs the "ESP32 Live" monitor & I/O inspector (see
:mod:`src.gui.hardware`): a proxy to the board plus the PC reference decision.
"""
from __future__ import annotations

import argparse
import http.client
import json
import statistics
import threading
import time
import urllib.parse
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from ..core.config import ALGORITHMS, TRAFFIC_PROFILES, TRANSPORTS, SimConfig
from ..core.esp32_bridge import BridgeError
from ..generator.request_generator import RequestGenerator
from ..simulator.engine import Simulator, compare_algorithms
from ..simulator.race import run_race
from .hardware import DEFAULT_HW_HOST, HardwareInspector

STATIC_DIR = Path(__file__).parent / "static"


class Esp32Monitor:
    """Background link probe for ESP32 mode.

    For the HTTP transport it times ``GET /health`` round trips (works with a
    physical board and with ``tools/esp32_emulator.py``).  BLE has no side
    channel, so its status is derived from the latency of real allocations.
    """

    def __init__(self, session: "LiveSession", interval_sec: float = 1.0, history: int = 40) -> None:
        self.session = session
        self.interval = interval_sec
        self.lock = threading.Lock()
        self.history: deque[float] = deque(maxlen=history)
        self.connected: Optional[bool] = None
        self.rtt_ms: Optional[float] = None
        self.last_error: Optional[str] = None
        self.board: dict = {}
        self.checked_at: Optional[float] = None
        self._alive = True
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._alive = False

    def reset(self) -> None:
        with self.lock:
            self.history.clear()
            self.connected = self.rtt_ms = self.last_error = self.checked_at = None
            self.board = {}

    def _loop(self) -> None:
        while self._alive:
            if self.session.mode == "ESP32" and self.session.esp32.transport == "HTTP":
                self.probe()
            time.sleep(self.interval)

    def probe(self) -> None:
        h = self.session.esp32
        t0 = time.perf_counter()
        conn = http.client.HTTPConnection(h.host, h.port, timeout=min(h.timeout_sec, 2.0))
        try:
            conn.request("GET", "/health")
            resp = conn.getresponse()
            body = json.loads(resp.read())
            rtt = (time.perf_counter() - t0) * 1000.0
            with self.lock:
                self.connected = resp.status == 200 and body.get("status") == "ok"
                self.rtt_ms = round(rtt, 3)
                self.history.append(self.rtt_ms)
                self.board = {k: body.get(k) for k in ("algo", "version", "stats")}
                self.last_error = None
        except Exception as exc:  # unreachable, timeout, bad JSON
            with self.lock:
                self.connected = False
                self.rtt_ms = None
                self.last_error = f"{type(exc).__name__}: {exc}"
        finally:
            conn.close()
            with self.lock:
                self.checked_at = time.time()

    def status(self, sim: Simulator) -> dict:
        h = self.session.esp32
        allocs = list(sim.metrics.allocations.values())
        remote = [a.latency_ms for a in allocs if a.source.startswith("ESP32")]
        last = allocs[-1] if allocs else None
        with self.lock:
            out = {
                "enabled": self.session.mode == "ESP32",
                "transport": h.transport,
                "endpoint": f"{h.host}:{h.port}" if h.transport == "HTTP" else h.ble_device_name,
                "connected": self.connected,
                "rtt_ms": self.rtt_ms,
                "rtt_history": list(self.history),
                "last_error": self.last_error,
                "board": self.board,
                "checked_at": self.checked_at,
            }
        out.update({
            "allocations": len(allocs),
            "remote_allocations": len(remote),
            "fallbacks": sum(1 for a in allocs if a.source == "FALLBACK"),
            "last_source": last.source if last else None,
            "last_alloc_ms": round(last.latency_ms, 3) if last else None,
            "alloc_avg_ms": round(statistics.fmean(remote), 3) if remote else None,
        })
        if h.transport == "BLE" and last is not None:   # no health side channel over BLE
            out["connected"] = last.source == "ESP32-BLE"
            out["rtt_ms"] = out["last_alloc_ms"]
            out["rtt_history"] = [round(x, 3) for x in remote[-40:]]
        return out


class LiveSession:
    """Thread-safe wrapper that drives a :class:`Simulator` in wall-clock time."""

    def __init__(self, cfg: SimConfig, fps: float = 30.0) -> None:
        self.base_cfg = cfg
        self.algorithm = cfg.simulation.algorithm
        self.mode = cfg.simulation.allocation_mode
        self.esp32 = cfg.esp32
        self.profile = cfg.profile
        self.rate = cfg.rate
        self.generate_traffic = True
        self.speed = 5.0
        self.running = False
        self.fps = fps
        self.lock = threading.RLock()
        self._compare_lock = threading.Lock()
        self.last_compare: Optional[dict] = None
        if self.mode == "ESP32":
            self.algorithm = "DD"
        self.sim: Simulator = self._new_sim()
        self.monitor = Esp32Monitor(self)
        self._alive = True
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _cfg(self) -> SimConfig:
        return self.base_cfg.with_overrides(
            simulation={"algorithm": self.algorithm, "allocation_mode": self.mode},
            traffic={"profile": self.profile, "arrival_rate_per_min": self.rate})

    def _generate(self, cfg: SimConfig, profile: Optional[str] = None, seed: Optional[int] = None,
                  rate: Optional[float] = None, duration: Optional[float] = None):
        return RequestGenerator(cfg.contract, profile or self.profile, seed=seed, rate_per_min=rate or self.rate,
                                duration_sec=duration or cfg.simulation.duration_sec,
                                lunch_share=cfg.traffic.lunch_lobby_share).generate()

    def _new_sim(self) -> Simulator:
        cfg = self._cfg()
        reqs = self._generate(cfg) if self.generate_traffic else []
        return Simulator(cfg, reqs)

    # ----------------------------------------------------------- lifecycle
    def start(self) -> None:
        self._thread.start()
        self.monitor.start()

    def stop(self) -> None:
        self._alive = False
        self.monitor.stop()

    def _loop(self) -> None:
        last = time.perf_counter()
        while self._alive:
            time.sleep(1.0 / self.fps)
            now = time.perf_counter()
            elapsed, last = now - last, now
            with self.lock:
                if not self.running:
                    continue
                n = max(1, int(round(elapsed * self.speed / self.sim.dt)))
                for _ in range(n):
                    if self.sim.finished() and self.generate_traffic:
                        self.running = False
                        break
                    self.sim.step()

    # ------------------------------------------------------------ commands
    def control(self, cmd: dict) -> dict:
        with self.lock:
            action = cmd.get("action")
            if "speed" in cmd:
                self.speed = max(0.25, min(200.0, float(cmd["speed"])))
            if action == "start":
                self.running = True
            elif action == "pause":
                self.running = False
            elif action == "step":
                self.running = False
                for _ in range(int(round(1.0 / self.sim.dt))):
                    self.sim.step()
            elif action == "obstruct":
                self.sim.set_door_obstruction(int(cmd["car"]), bool(cmd.get("on", True)))
            elif action == "reset":
                self._reset(cmd)
            return self.state()

    def _reset(self, cmd: dict) -> None:
        old = (self.algorithm, self.mode, self.profile, self.rate, self.generate_traffic, self.esp32)
        if cmd.get("algorithm") in ALGORITHMS:
            self.algorithm = cmd["algorithm"]
        if cmd.get("mode") in ("LOCAL", "ESP32"):
            self.mode = cmd["mode"]
        if cmd.get("profile") in TRAFFIC_PROFILES:
            self.profile = cmd["profile"]
        if cmd.get("rate"):
            self.rate = max(0.1, float(cmd["rate"]))
        if "traffic" in cmd:
            self.generate_traffic = bool(cmd["traffic"])
        esp = {}
        if cmd.get("esp32_host"):
            esp["host"] = str(cmd["esp32_host"])
        if cmd.get("esp32_port"):
            esp["port"] = int(cmd["esp32_port"])
        if cmd.get("transport") in TRANSPORTS:
            esp["transport"] = cmd["transport"]
        if esp:
            self.base_cfg = self.base_cfg.with_overrides(esp32=esp)
            self.esp32 = self.base_cfg.esp32
        if self.mode == "ESP32":
            self.algorithm = "DD"          # the firmware runs Destination Dispatch
        try:
            new = self._new_sim()          # build first: a failed BLE connect keeps the old run
        except BridgeError as exc:
            self.algorithm, self.mode, self.profile, self.rate, self.generate_traffic, self.esp32 = old
            raise ValueError(f"ESP32 bridge: {exc}") from exc
        self.running = False
        self.sim.close()
        self.sim = new
        self.monitor.reset()

    def call(self, src: int, dst: int) -> dict:
        with self.lock:
            r = self.sim.inject(src, dst)
            return {"request_id": r.request_id, "time": r.time_s}

    def compare(self) -> dict:
        """FCFS vs SCAN vs DD on the traffic currently loaded in the live run
        (falls back to freshly generated traffic when the run has no calls)."""
        with self.lock:
            cfg = self._cfg()
            reqs = self.sim.requests
        source = "session"
        if not reqs:
            reqs = self._generate(cfg)
            source = "generated"
        if not self._compare_lock.acquire(blocking=False):
            raise ValueError("a comparison is already running")
        try:
            t0 = time.perf_counter()
            out = compare_algorithms(cfg, reqs)
            out["elapsed_sec"] = round(time.perf_counter() - t0, 2)
        finally:
            self._compare_lock.release()
        manual = source == "session" and not self.generate_traffic
        out.update({"profile": "manual" if manual else self.profile, "rate": self.rate, "source": source, "cars": cfg.building.num_elevators})
        self.last_compare = out
        return out

    #: bounds for /api/race query parameters
    RACE_DURATION = (30.0, 900.0)
    RACE_RATE = (0.5, 60.0)

    def race(self, profile: Optional[str] = None, rate: Optional[float] = None,
             duration: Optional[float] = None, seed: Optional[int] = None,
             frame_dt: float = 0.5) -> dict:
        """Three-way race on one request list.

        ``profile`` defaults to the live run's profile; ``"session"`` races the
        exact calls loaded in the live run (including manual calls).
        """
        with self.lock:
            cfg = self._cfg()
            live_reqs = self.sim.requests
            profile = profile or (self.profile if self.generate_traffic else "session")
            rate = rate or self.rate
        duration = min(max(float(duration or 300.0), self.RACE_DURATION[0]), self.RACE_DURATION[1])
        rate = min(max(float(rate), self.RACE_RATE[0]), self.RACE_RATE[1])
        frame_dt = min(max(float(frame_dt), 0.25), 2.0)
        if profile == "session":
            reqs = [r for r in live_reqs if r.time_s <= duration]
            if not reqs:
                raise ValueError("the live run has no calls to race; pick a traffic profile")
        elif profile in TRAFFIC_PROFILES:
            seed = cfg.seed if seed is None else int(seed)
            reqs = self._generate(cfg, profile, seed, rate, duration)
        else:
            raise ValueError(f"unknown profile '{profile}'")
        t0 = time.perf_counter()
        out = run_race(cfg, reqs, frame_dt=frame_dt, duration_sec=duration)
        out.update({"profile": profile, "rate": rate, "seed": seed,
                    "elapsed_sec": round(time.perf_counter() - t0, 2)})
        return out

    def output_csv(self) -> str:
        with self.lock:
            return self.sim.metrics.output_csv()

    def state(self) -> dict:
        with self.lock:
            v = self.sim.view()
            v["session"] = {"running": self.running, "speed": self.speed, "profile": self.profile,
                            "rate": self.rate, "traffic": self.generate_traffic,
                            "finished": self.sim.finished() and self.generate_traffic,
                            "duration": self.sim.cfg.simulation.duration_sec}
            v["events"] = [
                {"t": round(e.timestamp, 1), "car": e.elevator_id, "floor": e.floor, "action": e.action.value,
                 "rid": e.request_id, "wait": e.wait_time, "total": e.total_time}
                for e in self.sim.metrics.stop_events[-14:]
            ][::-1]
            v["esp32"] = self.monitor.status(self.sim)
            return v


def make_handler(session: LiveSession, hw: HardwareInspector):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, raw: bytes, ctype: str, status: int = 200, extra: Optional[dict] = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _json(self, obj: dict, status: int = 200) -> None:
            self._send(json.dumps(obj).encode(), "application/json", status)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length", 0) or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def _query(self) -> dict:
            return {k: v[-1] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                self._send((STATIC_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/state":
                self._json(session.state())
            elif path in ("/api/export/output.csv", "/api/export/unified.csv"):
                self._send(session.output_csv().encode("utf-8"), "text/csv; charset=utf-8",
                           extra={"Content-Disposition": 'attachment; filename="output.csv"'})
            elif path == "/api/compare":
                self._json(session.last_compare or {"error": "no comparison run yet"},
                           200 if session.last_compare else 404)
            elif path == "/api/hw/info":
                self._json(hw.info())
            elif path == "/api/hw/health":
                try:
                    self._json(hw.health(self._query().get("host"), self._query().get("port")))
                except ValueError as exc:
                    self._json({"error": str(exc)}, 400)
            elif path == "/api/hw/log":
                q = self._query()
                try:
                    self._json(hw.entries(int(q.get("since") or 0), int(q["epoch"]) if q.get("epoch") else None))
                except ValueError as exc:
                    self._json({"error": str(exc)}, 400)
            elif path == "/api/race":
                q = {k: v[-1] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
                try:
                    self._send(json.dumps(session.race(
                        q.get("profile"), float(q["rate"]) if q.get("rate") else None,
                        float(q["duration"]) if q.get("duration") else None,
                        int(q["seed"]) if q.get("seed") else None,
                        float(q.get("frame_dt", 0.5))), separators=(",", ":")).encode(), "application/json")
                except ValueError as exc:
                    self._json({"error": str(exc)}, 400)
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self) -> None:  # noqa: N802
            try:
                body = self._body()
                if self.path == "/api/control":
                    self._json(session.control(body))
                elif self.path == "/api/call":
                    self._json(session.call(int(body["src"]), int(body.get("dst", body.get("target")))))
                elif self.path == "/api/compare":
                    self._json(session.compare())
                elif self.path == "/api/hw/allocate":
                    self._json(hw.allocate(body))
                elif self.path == "/api/hw/clear":
                    self._json(hw.clear())
                else:
                    self._json({"error": "not found"}, 404)
            except (ValueError, KeyError, TypeError) as exc:  # ContractError is a ValueError
                self._json({"error": str(exc)}, 400)

        def log_message(self, *args) -> None:
            pass

    return Handler


def serve(cfg: SimConfig, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False,
          autostart: bool = False, hw_host: str = DEFAULT_HW_HOST,
          hw_port: int = 80) -> tuple[ThreadingHTTPServer, LiveSession]:
    session = LiveSession(cfg)
    session.running = autostart
    session.start()
    session.hw = HardwareInspector(session, hw_host, hw_port)
    srv = ThreadingHTTPServer((host, port), make_handler(session, session.hw))
    srv.daemon_threads = True
    if open_browser:
        webbrowser.open(f"http://{host}:{srv.server_address[1]}")
    return srv, session


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="Smart elevator live dashboard")
    ap.add_argument("--config", default="data/sim_config.json")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--open", action="store_true", help="open the browser")
    ap.add_argument("--autostart", action="store_true")
    ap.add_argument("--mode", choices=("LOCAL", "ESP32"), help="LOCAL or ESP32 (hardware-in-the-loop)")
    ap.add_argument("--transport", choices=TRANSPORTS)
    ap.add_argument("--esp32-host")
    ap.add_argument("--esp32-port", type=int)
    a = ap.parse_args(argv)
    cfg = SimConfig.load(a.config)
    sim, esp = {}, {}
    if a.mode:
        sim["allocation_mode"] = a.mode
        if a.mode == "ESP32":
            sim["algorithm"] = "DD"
    if a.transport:
        esp["transport"] = a.transport
    if a.esp32_host:
        esp["host"] = a.esp32_host
    if a.esp32_port:
        esp["port"] = a.esp32_port
    cfg = cfg.with_overrides(simulation=sim, esp32=esp)
    srv, session = serve(cfg, a.host, a.port, a.open, a.autostart,
                         hw_host=a.esp32_host or DEFAULT_HW_HOST, hw_port=a.esp32_port or 80)
    print(f"Dashboard: http://{a.host}:{srv.server_address[1]}  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        session.stop()
        srv.server_close()


if __name__ == "__main__":
    main()

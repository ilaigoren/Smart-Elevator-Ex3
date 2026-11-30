"""Real-time web dashboard (zero dependencies: stdlib HTTP server + HTML/JS canvas).

Run::

    python -m src.gui.dashboard                 # http://127.0.0.1:8765
    python -m src.gui.dashboard --open --port 9000

The simulation runs in a background thread at an adjustable speed-up.  The
browser polls ``GET /api/state`` ~10x per second and sends commands with
``POST /api/control`` and ``POST /api/call`` (manual destination calls).
"""
from __future__ import annotations

import argparse
import json
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from ..core.config import ALGORITHMS, TRAFFIC_PROFILES, SimConfig
from ..generator.request_generator import RequestGenerator
from ..simulator.engine import Simulator

STATIC_DIR = Path(__file__).parent / "static"


class LiveSession:
    """Thread-safe wrapper that drives a :class:`Simulator` in wall-clock time."""

    def __init__(self, cfg: SimConfig, fps: float = 30.0) -> None:
        self.base_cfg = cfg
        self.algorithm = cfg.simulation.algorithm
        self.profile = cfg.traffic.profile
        self.rate = cfg.traffic.arrival_rate_per_min
        self.generate_traffic = True
        self.speed = 5.0
        self.running = False
        self.fps = fps
        self.lock = threading.RLock()
        self.sim: Simulator = self._new_sim()
        self._alive = True
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _new_sim(self) -> Simulator:
        cfg = self.base_cfg.with_overrides(simulation={"algorithm": self.algorithm},
                                           traffic={"profile": self.profile, "arrival_rate_per_min": self.rate})
        reqs = RequestGenerator(cfg).generate() if self.generate_traffic else []
        return Simulator(cfg, reqs)

    # ----------------------------------------------------------- lifecycle
    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._alive = False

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
            elif action == "reset":
                if cmd.get("algorithm") in ALGORITHMS:
                    self.algorithm = cmd["algorithm"]
                if cmd.get("profile") in TRAFFIC_PROFILES:
                    self.profile = cmd["profile"]
                if cmd.get("rate"):
                    self.rate = max(0.1, float(cmd["rate"]))
                if "traffic" in cmd:
                    self.generate_traffic = bool(cmd["traffic"])
                self.running = False
                if self.sim.bridge is not None:
                    self.sim.bridge.close()
                self.sim = self._new_sim()
            return self.state()

    def call(self, src: int, target: int) -> dict:
        with self.lock:
            r = self.sim.inject(src, target)
            return {"request_id": r.request_id, "time": r.time}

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
            return v


def make_handler(session: LiveSession):
    class Handler(BaseHTTPRequestHandler):
        def _json(self, obj: dict, status: int = 200) -> None:
            raw = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length", 0) or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self) -> None:  # noqa: N802
            if self.path in ("/", "/index.html"):
                raw = (STATIC_DIR / "index.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            elif self.path == "/api/state":
                self._json(session.state())
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self) -> None:  # noqa: N802
            try:
                body = self._body()
                if self.path == "/api/control":
                    self._json(session.control(body))
                elif self.path == "/api/call":
                    self._json(session.call(int(body["src"]), int(body["target"])))
                else:
                    self._json({"error": "not found"}, 404)
            except (ValueError, KeyError) as exc:
                self._json({"error": str(exc)}, 400)

        def log_message(self, *args) -> None:
            pass

    return Handler


def serve(cfg: SimConfig, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False,
          autostart: bool = False) -> tuple[ThreadingHTTPServer, LiveSession]:
    session = LiveSession(cfg)
    session.running = autostart
    session.start()
    srv = ThreadingHTTPServer((host, port), make_handler(session))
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
    a = ap.parse_args(argv)
    srv, session = serve(SimConfig.load(a.config), a.host, a.port, a.open, a.autostart)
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

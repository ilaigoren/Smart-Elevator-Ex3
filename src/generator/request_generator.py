"""Time-based request format + realistic traffic generator.

Request file format
-------------------
CSV (header required)::

    time,src,target
    0.0,0,12
    3.7,0,5

JSON::

    [{"time": 0.0, "src": 0, "target": 12}, ...]

``time`` is seconds from simulation start (float, non-decreasing in
generated files, any order accepted when reading); ``src``/``target`` are
integer floors within ``[min_floor, max_floor]`` with ``src != target``.
Request ids are assigned by row order (0, 1, 2, ...).

Traffic profiles (Poisson arrivals, rate = ``arrival_rate_per_min``)
---------------------------------------------------------------------
* ``uniform``   - origin and destination uniformly random.
* ``up_peak``   - morning rush: 85 % lobby -> upper floors, 10 % inter-floor,
                  5 % upper -> lobby.
* ``down_peak`` - evening rush: mirror image of up-peak.
* ``lunch``     - ``lunch_lobby_share`` of trips touch the lobby (half going
                  down to it, half coming back up), the rest are inter-floor.

Usage::

    python -m src.generator.request_generator --config data/sim_config.json \
        --profile lunch --out data/requests.csv
    python -m src.generator.request_generator --all     # every profile
"""
from __future__ import annotations

import argparse
import csv
import json
import random
from pathlib import Path
from typing import Iterable, Optional

from ..core.config import TRAFFIC_PROFILES, SimConfig
from ..core.models import CallRequest


class RequestGenerator:
    def __init__(self, cfg: SimConfig, profile: Optional[str] = None, seed: Optional[int] = None,
                 rate_per_min: Optional[float] = None, duration_sec: Optional[float] = None) -> None:
        self.cfg = cfg
        self.profile = profile or cfg.traffic.profile
        if self.profile not in TRAFFIC_PROFILES:
            raise ValueError(f"unknown profile '{self.profile}', choose from {TRAFFIC_PROFILES}")
        self.rate_per_min = rate_per_min or cfg.traffic.arrival_rate_per_min
        self.duration = duration_sec or cfg.simulation.duration_sec
        self.rng = random.Random(cfg.simulation.random_seed if seed is None else seed)
        b = cfg.building
        self.lobby = b.lobby_floor
        self.floors = list(range(b.min_floor, b.max_floor + 1))
        self.upper = [f for f in self.floors if f != self.lobby]

    # ----------------------------------------------------------- sampling
    def _random_pair(self) -> tuple[int, int]:
        src = self.rng.choice(self.floors)
        target = self.rng.choice([f for f in self.floors if f != src])
        return src, target

    def _interfloor(self) -> tuple[int, int]:
        if len(self.upper) < 2:
            return self._random_pair()
        src = self.rng.choice(self.upper)
        return src, self.rng.choice([f for f in self.upper if f != src])

    def _od_pair(self) -> tuple[int, int]:
        u = self.rng.random()
        if self.profile == "uniform":
            return self._random_pair()
        if self.profile == "up_peak":
            if u < 0.85:
                return self.lobby, self.rng.choice(self.upper)
            if u < 0.95:
                return self._interfloor()
            return self.rng.choice(self.upper), self.lobby
        if self.profile == "down_peak":
            if u < 0.85:
                return self.rng.choice(self.upper), self.lobby
            if u < 0.95:
                return self._interfloor()
            return self.lobby, self.rng.choice(self.upper)
        # lunch
        share = self.cfg.traffic.lunch_lobby_share
        if u < share / 2:
            return self.rng.choice(self.upper), self.lobby
        if u < share:
            return self.lobby, self.rng.choice(self.upper)
        return self._interfloor()

    def generate(self) -> list[CallRequest]:
        lam = self.rate_per_min / 60.0
        t = 0.0
        out: list[CallRequest] = []
        while True:
            t += self.rng.expovariate(lam)
            if t >= self.duration:
                break
            src, target = self._od_pair()
            out.append(CallRequest(len(out), round(t, 2), src, target))
        return out


# ------------------------------------------------------------------ file io
def write_requests(requests: Iterable[CallRequest], path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    reqs = list(requests)
    if path.suffix.lower() == ".json":
        path.write_text(json.dumps([{"time": r.time, "src": r.src, "target": r.target} for r in reqs], indent=1),
                        encoding="utf-8")
    else:
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["time", "src", "target"])
            for r in reqs:
                w.writerow([f"{r.time:.2f}", r.src, r.target])
    return path


def read_requests(path: str | Path) -> list[CallRequest]:
    path = Path(path)
    if path.suffix.lower() == ".json":
        rows = json.loads(path.read_text(encoding="utf-8"))
    else:
        with path.open(newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            missing = {"time", "src", "target"} - set(reader.fieldnames or [])
            if missing:
                raise ValueError(f"{path}: missing column(s) {sorted(missing)}")
            rows = list(reader)
    return [CallRequest(i, float(r["time"]), int(r["src"]), int(r["target"])) for i, r in enumerate(rows)]


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="Generate destination-dispatch traffic")
    ap.add_argument("--config", default="data/sim_config.json")
    ap.add_argument("--profile", choices=TRAFFIC_PROFILES)
    ap.add_argument("--rate", type=float, help="arrivals per minute (overrides config)")
    ap.add_argument("--duration", type=float, help="seconds (overrides config)")
    ap.add_argument("--seed", type=int)
    ap.add_argument("--out", help="output .csv or .json (default from config)")
    ap.add_argument("--all", action="store_true", help="write data/requests_<profile>.csv for every profile")
    a = ap.parse_args(argv)
    cfg = SimConfig.load(a.config)
    profiles = TRAFFIC_PROFILES if a.all else [a.profile or cfg.traffic.profile]
    for prof in profiles:
        gen = RequestGenerator(cfg, prof, a.seed, a.rate, a.duration)
        reqs = gen.generate()
        out = (f"data/requests_{prof}.csv" if a.all else (a.out or cfg.output.requests_csv))
        write_requests(reqs, out)
        print(f"{prof:10s} -> {out}  ({len(reqs)} requests)")


if __name__ == "__main__":
    main()

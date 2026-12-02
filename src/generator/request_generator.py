"""Standalone request generator -> contract ``requests.csv`` (Section 11).

Reads any contract ``SimulationConfig`` and writes UTF-8 CSV with the exact
header ``request_id,time_s,src,dst``, rows sorted by ``time_s`` (unique
times, so the ``request_id`` tie-break never matters), ids ``R1, R2, ...``.
It depends only on the shared contract/config code.

Every generated request is valid (rule 6): ``src != dst`` and at least one
elevator stops at both floors - candidates that fail are redrawn.

Hints used from the config
--------------------------
* ``seed``                         - the random stream (same seed, same file);
* ``building.metadata.lobby_floor`` - origin/destination of lobby trips;
* ``building.metadata.building_type`` - default traffic profile
  (office -> up_peak, residential -> down_peak, mixed -> lunch,
  hotel/hospital -> uniform);
* ``building.metadata.occupants``  - default arrival rate (1 % per minute).

Traffic profiles (Poisson arrivals)
-----------------------------------
* ``uniform``   - origin and destination uniformly random.
* ``up_peak``   - morning rush: 85 % lobby -> other floors, 10 % inter-floor,
                  5 % back to the lobby.
* ``down_peak`` - evening rush: mirror image of up-peak.
* ``lunch``     - ``lunch_share`` of trips touch the lobby (half each way),
                  the rest are inter-floor.

Usage::

    python -m src.generator.request_generator --config data/example.config.json \\
        --output requests.csv [--profile lunch] [--count 200 | --duration 1800] [--rate 12]
"""
from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path
from typing import Optional, Union

from ..core.config import (TRAFFIC_PROFILES, SimulationConfig, default_profile, default_rate)
from ..core.contract import ContractError, read_requests_csv, safe_console, write_requests_csv
from ..core.models import CallRequest

#: draws per request before giving up on finding a served origin/destination pair
MAX_REDRAWS = 1000


class RequestGenerator:
    def __init__(self, config: SimulationConfig, profile: Optional[str] = None, seed: Optional[int] = None,
                 rate_per_min: Optional[float] = None, duration_sec: Optional[float] = 1800.0,
                 count: Optional[int] = None, lunch_share: float = 0.5) -> None:
        if not isinstance(config, SimulationConfig):        # accept the runtime wrapper too
            config = config.contract
        self.config = config
        b = config.building
        self.profile = profile or default_profile(b)
        if self.profile not in TRAFFIC_PROFILES:
            raise ValueError(f"unknown profile '{self.profile}', choose from {TRAFFIC_PROFILES}")
        self.rate_per_min = rate_per_min or default_rate(b)
        if self.rate_per_min <= 0:
            raise ValueError("rate must be > 0")
        self.count = count
        self.duration = None if count is not None else duration_sec
        if self.count is None and not self.duration:
            raise ValueError("give a positive duration or a request count")
        self.lunch_share = lunch_share
        self.seed = config.seed if seed is None else seed
        self.rng = random.Random(self.seed)
        self.floors = b.served_floors()
        if len(self.floors) < 2:
            raise ContractError("the building needs at least two served floors to generate requests")
        lobby = b.lobby_floor
        self.lobby = lobby if lobby in self.floors else self.floors[0]
        self.others = [f for f in self.floors if f != self.lobby]

    # ----------------------------------------------------------- sampling
    def _random_pair(self) -> tuple[int, int]:
        src = self.rng.choice(self.floors)
        return src, self.rng.choice([f for f in self.floors if f != src])

    def _interfloor(self) -> tuple[int, int]:
        if len(self.others) < 2:
            return self._random_pair()
        src = self.rng.choice(self.others)
        return src, self.rng.choice([f for f in self.others if f != src])

    def _od_pair(self) -> tuple[int, int]:
        u = self.rng.random()
        if self.profile == "uniform":
            return self._random_pair()
        if self.profile == "up_peak":
            if u < 0.85:
                return self.lobby, self.rng.choice(self.others)
            if u < 0.95:
                return self._interfloor()
            return self.rng.choice(self.others), self.lobby
        if self.profile == "down_peak":
            if u < 0.85:
                return self.rng.choice(self.others), self.lobby
            if u < 0.95:
                return self._interfloor()
            return self.lobby, self.rng.choice(self.others)
        if u < self.lunch_share / 2:
            return self.rng.choice(self.others), self.lobby
        if u < self.lunch_share:
            return self.lobby, self.rng.choice(self.others)
        return self._interfloor()

    def _valid_pair(self) -> tuple[int, int]:
        for _ in range(MAX_REDRAWS):
            src, dst = self._od_pair()
            if src != dst and self.config.serving(src, dst):
                return src, dst
        raise ContractError("could not draw a request served by any elevator; check the elevator floors")

    def generate(self) -> list[CallRequest]:
        lam = self.rate_per_min / 60.0
        t = 0.0
        last = -1.0
        out: list[CallRequest] = []
        while self.count is None or len(out) < self.count:
            t += self.rng.expovariate(lam)
            if self.duration is not None and t >= self.duration:
                break
            ts = max(round(t, 2), round(last + 0.01, 2))      # unique, ascending times
            last = ts
            src, dst = self._valid_pair()
            out.append(CallRequest(f"R{len(out) + 1}", ts, src, dst))
        return out


# ------------------------------------------------------------------ file io
def write_requests(requests, path: Union[str, Path]) -> Path:
    return write_requests_csv([r.to_contract() for r in requests], path)


def read_requests(path: Union[str, Path], config: Optional[SimulationConfig] = None) -> list[CallRequest]:
    """Read a contract ``requests.csv``; with ``config``, also enforce rule 6."""
    rows = read_requests_csv(path)
    if config is not None:
        for r in rows:
            config.check_request(r)
    return [CallRequest.from_contract(r) for r in rows]


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m src.generator.request_generator",
                                 description="Generate a contract requests.csv from a SimulationConfig")
    ap.add_argument("--config", required=True, help="contract SimulationConfig JSON")
    ap.add_argument("--output", "--out", dest="output", required=True, help="requests.csv to write")
    ap.add_argument("--profile", choices=TRAFFIC_PROFILES, help="default: from metadata.building_type")
    ap.add_argument("--count", type=int, help="number of requests (instead of --duration)")
    ap.add_argument("--duration", type=float, default=1800.0, help="arrival window in seconds")
    ap.add_argument("--rate", type=float, help="arrivals per minute (default: from metadata.occupants)")
    ap.add_argument("--seed", type=int, help="override the config seed")
    ap.add_argument("--lunch-share", type=float, default=0.5)
    a = ap.parse_args(argv)
    safe_console()
    try:
        cfg = SimulationConfig.load(a.config)
        if a.count is not None and a.count < 1:
            raise ValueError("--count must be >= 1")
        gen = RequestGenerator(cfg, a.profile, a.seed, a.rate, a.duration, a.count, a.lunch_share)
        reqs = gen.generate()
        path = write_requests(reqs, a.output)
    except (ContractError, ValueError) as exc:
        print(f"generator: {exc}", file=sys.stderr)
        return 2
    print(f"{gen.profile} @ {gen.rate_per_min}/min, seed {gen.seed}: {len(reqs)} requests -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Building simulation engine (the "simulator" of ``CONTRACT.md``).

Input:  a contract ``SimulationConfig`` + a contract ``requests.csv``.
Output: a contract ``output.csv`` (3 rows per request).

The simulator owns the clock and the physics.  It allocates each call the
instant it arrives (online, no future knowledge) through one of:

* ``LOCAL``    - the standalone algorithm in-process, via contract messages;
* ``EXTERNAL`` - any JSON Lines allocator process, via contract messages;
* ``ESP32``    - the Destination Dispatch firmware (hardware in the loop).

Time advances in fixed ticks (for the GUI), but calls are dispatched at
their exact ``time_s`` and the car kinematics are integrated analytically,
so the output does not depend on the tick size.

Run as a module: ``python -m src.simulator.engine`` (same CLI as ``src.main``).
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, Sequence

from ..algorithm import AllocatorService
from ..core import dd_core
from ..core.allocator import make_allocator
from ..core.building import Building
from ..core.config import ALGORITHMS, SimConfig
from ..core.esp32_bridge import HardwareBridge, LocalBridge, make_bridge
from ..core.metrics import MetricsLogger
from ..core.models import CallRequest, Passenger
from ..core.routing import CollectivePolicy, SequentialPolicy
from .allocation import ContractBridge, InProcessClient, SubprocessClient


@dataclass
class SimulationResult:
    summary: dict
    metrics: MetricsLogger
    building: Building
    end_time: float

    def write_outputs(self, output) -> dict[str, Path]:
        """Write ``output.csv`` and the KPI summary named in an :class:`OutputSpec`."""
        return {"output": self.metrics.write_output(output.output_csv),
                "summary": self.metrics.write_summary(self.summary, output.summary_json)}


def make_endpoint(cfg: SimConfig) -> HardwareBridge:
    """Allocation endpoint for ``cfg.simulation.allocation_mode``."""
    s = cfg.simulation
    if s.allocation_mode == "LOCAL":
        return ContractBridge(InProcessClient(AllocatorService(cfg.contract, s.algorithm)), cfg.contract)
    if s.allocation_mode == "EXTERNAL":
        return ContractBridge(SubprocessClient(s.allocator_cmd, cfg.contract), cfg.contract)
    return make_bridge(cfg, make_allocator("DD", cfg.contract))


def reference_bridge(cfg: SimConfig, algorithm: str = "DD") -> LocalBridge:
    """In-process strategy on the simulator's *exact* car snapshots (the
    reference the ESP32 firmware is checked against)."""
    return LocalBridge(make_allocator(algorithm, cfg.contract))


class Simulator:
    def __init__(self, cfg: SimConfig, requests: Iterable[CallRequest] = (),
                 bridge: Optional[HardwareBridge] = None) -> None:
        self.cfg = cfg
        self.contract = cfg.contract
        s = cfg.simulation
        self.algorithm = "EXTERNAL" if s.allocation_mode == "EXTERNAL" else s.algorithm
        # car routing is simulator-side: FCFS cars serve strictly in order
        policy = SequentialPolicy if s.algorithm == "FCFS" else CollectivePolicy
        self.building = Building(cfg.building, policy)
        self.metrics = MetricsLogger()
        self.now = 0.0
        self.dt = s.time_step_sec
        self._pending: list[CallRequest] = []
        self._ids: set[str] = set()
        for r in requests:
            self._validate(r)
            self._pending.append(r)
        self._pending.sort(key=lambda r: r.time_s)
        self._cursor = 0
        self._manual = 0
        #: one standard-normal draw per request, in dispatch order (seeded)
        self._board_rng = random.Random(cfg.seed)
        self.bridge = bridge if bridge is not None else make_endpoint(cfg)
        self.mode = getattr(self.bridge, "name", s.allocation_mode)
        self._contract_states = getattr(self.bridge, "contract_states", False)

    # --------------------------------------------------------------- calls
    def _validate(self, r: CallRequest) -> None:
        self.contract.check_request(r.to_contract())                   # rule 6
        if r.request_id in self._ids:
            raise ValueError(f"duplicate request_id '{r.request_id}'")
        self._ids.add(r.request_id)

    def inject(self, src: int, dst: int) -> CallRequest:
        """Add a call 'now' (used by the interactive GUI)."""
        self._manual += 1
        rid = f"M{self._manual}"
        while rid in self._ids:
            self._manual += 1
            rid = f"M{self._manual}"
        r = CallRequest(rid, round(self.now, 3), int(src), int(dst))
        self._validate(r)
        self._pending.insert(self._cursor, r)
        return r

    @property
    def requests(self) -> list[CallRequest]:
        """Every call known to the run (scheduled + manually injected), by time."""
        return list(self._pending)

    def set_door_obstruction(self, elevator_id: int, obstructed: bool) -> None:
        """Fault injection: raise/clear the door-obstruction alarm of one car."""
        if not (0 <= elevator_id < len(self.building)):
            raise ValueError(f"no elevator {elevator_id}")
        self.building.elevator(elevator_id).set_door_obstructed(obstructed)

    def _dispatch(self, r: CallRequest, t: float) -> None:
        p = Passenger(r)
        self.metrics.on_request(p)
        snapshots = self.building.snapshots()
        states = self.building.contract_states(t) if self._contract_states else snapshots
        result = self.bridge.allocate(r, states)
        car = self.building.elevator(result.elevator_id)
        p.assign_time = t
        if isinstance(car.policy, CollectivePolicy):
            pred = dd_core.simulate(snapshots[result.elevator_id], None, [r.src, r.dst])
            if pred["new_arrival"] >= 0:
                p.predicted_arrival = t + pred["new_arrival"]
        car.assign(p)                                                  # rejects rule-8 violations
        p.boarding_s = car.spec.boarding_time_s.draw(self._board_rng.gauss(0.0, 1.0))
        self.metrics.on_allocation(r.request_id, result)

    # --------------------------------------------------------------- clock
    @property
    def arrivals_done(self) -> bool:
        return self._cursor >= len(self._pending)

    @property
    def horizon(self) -> float:
        d = self.cfg.simulation.duration_sec
        last = self._pending[-1].time_s if self._pending else 0.0
        return last if d is None else d

    def step(self) -> None:
        """Advance one tick; calls due inside it are dispatched at their exact time."""
        end = self.now + self.dt
        t = self.now
        while self._cursor < len(self._pending) and self._pending[self._cursor].time_s < end - 1e-12:
            r = self._pending[self._cursor]
            rt = max(r.time_s, t)
            if rt > t:
                self.building.step(t, rt - t, self.metrics.on_stop_event)
                t = rt
            self._dispatch(r, t)
            self._cursor += 1
        if end > t:
            self.building.step(t, end - t, self.metrics.on_stop_event)
        self.now = round(end, 9)

    def finished(self) -> bool:
        s = self.cfg.simulation
        h = self.horizon
        if self.now < h:
            return False
        if not s.drain:
            return True
        if self.now >= h + s.max_drain_sec:
            return True
        return self.arrivals_done and self.building.is_quiescent()

    def run(self) -> SimulationResult:
        while not self.finished():
            self.step()
        return self.result()

    def close(self) -> None:
        self.bridge.close()

    def result(self) -> SimulationResult:
        summary = self.metrics.summary(self.building.elevators, self.algorithm, self.mode)
        summary["end_time"] = round(self.now, 3)
        errs = [abs(p.dropoff_time - p.predicted_arrival) for p in self.metrics.completed
                if p.predicted_arrival is not None]
        summary["eta_mae"] = round(sum(errs) / len(errs), 3) if errs else None
        summary["obstructed_time"] = round(sum(e.obstructed_time for e in self.building), 3)
        return SimulationResult(summary, self.metrics, self.building, self.now)

    def view(self) -> dict:
        """State for the GUI."""
        waiting_by_floor: dict[int, list[list[int]]] = {}
        for e in self.building:
            for p in e.waiting:
                waiting_by_floor.setdefault(p.request.src, []).append([p.request.dst, e.elevator_id])
        b = self.cfg.building
        return {
            "time": round(self.now, 2),
            "algorithm": self.algorithm,
            "mode": self.mode,
            "building": b.name,
            "floors": [b.min_floor, b.max_floor],
            "building_floors": list(b.floors),
            "lobby": b.lobby_floor,
            "elevators": [e.view() for e in self.building],
            "waiting": {str(k): v for k, v in waiting_by_floor.items()},
            "metrics": self.metrics.summary(self.building.elevators, self.algorithm, self.mode),
            "upcoming": len(self._pending) - self._cursor,
        }


#: KPIs reported by :func:`compare_algorithms` and the improvement table
COMPARE_KPIS = ("avg_wait", "avg_total", "total_stops")


def _improvement(dd: float, base: float) -> Optional[float]:
    """Percent reduction of DD relative to ``base`` (positive = DD better)."""
    if not base:
        return None
    return round(100.0 * (base - dd) / base, 1)


def compare_algorithms(cfg: SimConfig, requests: Sequence[CallRequest],
                       algorithms: Sequence[str] = ALGORITHMS) -> dict:
    """Run the *same* request list through each algorithm (LOCAL, contract
    messages) and return the summaries plus DD's % improvement."""
    reqs = list(requests)
    rows = []
    for algo in algorithms:
        c = cfg.with_overrides(simulation={"algorithm": algo, "allocation_mode": "LOCAL"})
        rows.append(Simulator(c, reqs).run().summary)
    by_algo = {r["algorithm"]: r for r in rows}
    improvement: dict[str, dict[str, Optional[float]]] = {}
    if "DD" in by_algo:
        for base in (a for a in algorithms if a != "DD"):
            improvement[base] = {k: _improvement(by_algo["DD"].get(k) or 0.0, by_algo[base].get(k) or 0.0)
                                 for k in COMPARE_KPIS}
    return {"requests": len(reqs), "results": rows, "dd_improvement_pct": improvement}


if __name__ == "__main__":
    import sys

    from ..main import main

    sys.exit(main())

"""Time-stepped building simulation engine."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, Sequence

from ..core import dd_core
from ..core.allocator import Allocator, make_allocator
from ..core.building import Building
from ..core.config import ALGORITHMS, SimConfig
from ..core.esp32_bridge import HardwareBridge, make_bridge
from ..core.metrics import MetricsLogger
from ..core.models import CallRequest, Passenger
from ..core.routing import CollectivePolicy


@dataclass
class SimulationResult:
    summary: dict
    metrics: MetricsLogger
    building: Building
    end_time: float

    def write_outputs(self, output) -> dict[str, Path]:
        """Write every output file named in ``cfg.output`` (or the given OutputSpec):
        stop log, enriched request list, KPI summary and the unified CSV."""
        o = output  # OutputSpec
        m = self.metrics
        return {
            "stop_log": m.write_stop_log(o.stop_log_csv),
            "assignments": m.write_assignments(o.assignments_csv),
            "summary": m.write_summary(self.summary, o.summary_json),
            "unified": m.write_unified(o.unified_csv),
        }


class Simulator:
    """Owns the clock, dispatches calls through a :class:`HardwareBridge`
    the moment they arrive (online - no future knowledge) and advances the
    physics of every car with a fixed time step."""

    def __init__(self, cfg: SimConfig, requests: Iterable[CallRequest] = (),
                 bridge: Optional[HardwareBridge] = None, allocator: Optional[Allocator] = None) -> None:
        self.cfg = cfg
        b = cfg.building
        self.allocator = allocator or make_allocator(cfg.simulation.algorithm, cfg.elevator.to_params(),
                                                     b.min_floor, b.max_floor)
        self.bridge = bridge or make_bridge(cfg, self.allocator)
        self.building = Building(b, cfg.elevator, self.allocator.routing_policy)
        self.metrics = MetricsLogger()
        self.now = 0.0
        self.dt = cfg.simulation.time_step_sec
        self._pending: list[CallRequest] = sorted(requests, key=lambda r: (r.time, r.request_id))
        self._cursor = 0
        self._next_id = max((r.request_id for r in self._pending), default=-1) + 1
        for r in self._pending:
            self._validate(r)

    # --------------------------------------------------------------- calls
    def _validate(self, r: CallRequest) -> None:
        if not (self.building.contains(r.src) and self.building.contains(r.target)):
            raise ValueError(f"request {r.request_id} has floors outside the building")

    def inject(self, src: int, target: int) -> CallRequest:
        """Add a call 'now' (used by the interactive GUI)."""
        r = CallRequest(self._next_id, round(self.now, 3), int(src), int(target))
        self._validate(r)
        self._next_id += 1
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

    def _dispatch(self, r: CallRequest) -> None:
        p = Passenger(r)
        self.metrics.on_request(p)
        states = self.building.snapshots()
        result = self.bridge.allocate(r, states)
        car = self.building.elevator(result.elevator_id)
        p.assign_time = self.now
        if isinstance(car.policy, CollectivePolicy):
            pred = dd_core.simulate(states[result.elevator_id], self.cfg.elevator.to_params(), [r.src, r.target])
            if pred["new_arrival"] >= 0:
                p.predicted_arrival = self.now + pred["new_arrival"]
        car.assign(p)
        self.metrics.on_allocation(r.request_id, result)

    # --------------------------------------------------------------- clock
    @property
    def arrivals_done(self) -> bool:
        return self._cursor >= len(self._pending)

    def step(self) -> None:
        """Advance one time step: dispatch due calls, then move every car."""
        while self._cursor < len(self._pending) and self._pending[self._cursor].time <= self.now + 1e-9:
            self._dispatch(self._pending[self._cursor])
            self._cursor += 1
        self.building.step(self.now, self.dt, self.metrics.on_stop_event)
        self.now = round(self.now + self.dt, 9)

    def finished(self) -> bool:
        s = self.cfg.simulation
        if self.now < s.duration_sec:
            return False
        if not s.drain:
            return True
        if self.now >= s.duration_sec + s.max_drain_sec:
            return True
        return self.arrivals_done and self.building.is_quiescent()

    def run(self) -> SimulationResult:
        while not self.finished():
            self.step()
        return self.result()

    def result(self) -> SimulationResult:
        summary = self.metrics.summary(self.building.elevators, self.allocator.name,
                                       self.cfg.simulation.allocation_mode)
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
                waiting_by_floor.setdefault(p.request.src, []).append([p.request.target, e.elevator_id])
        return {
            "time": round(self.now, 2),
            "algorithm": self.allocator.name,
            "mode": self.cfg.simulation.allocation_mode,
            "floors": [self.cfg.building.min_floor, self.cfg.building.max_floor],
            "elevators": [e.view() for e in self.building],
            "waiting": {str(k): v for k, v in waiting_by_floor.items()},
            "metrics": self.metrics.summary(self.building.elevators, self.allocator.name,
                                            self.cfg.simulation.allocation_mode),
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
    """Run the *same* request list through each algorithm (LOCAL allocation)
    and return the summaries plus DD's % improvement over each baseline."""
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

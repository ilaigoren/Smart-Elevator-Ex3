"""Allocation strategies (Strategy pattern).

Each strategy scores *wire-format* car snapshots (the ``dd_core`` / ESP32
format, see :mod:`src.core.dd_core`).  Snapshots come either from the
simulator (exact) or from the standalone algorithm's internal model built
from contract ``ElevatorState`` messages (:mod:`src.algorithm`).

Every strategy considers **only** cars whose contract ``floors`` contain both
``src`` and ``dst`` (``CONTRACT.md`` rules 6 and 8); the others get
:data:`dd_core.BIG` and can never be chosen.

* :class:`DestinationDispatchAllocator` - minimum marginal cost insertion.
* :class:`ScanAllocator`  - baseline: nearest car by SCAN sweep distance.
* :class:`FCFSAllocator`  - baseline: shortest queue (cars then serve it
  strictly in order, see :class:`~src.core.routing.SequentialPolicy`).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Sequence

from . import dd_core
from .config import ElevatorConfig, SimulationConfig
from .models import CallRequest

#: cost added for a car whose door-obstruction alarm is active.  Large enough
#: that a faulted car is only chosen when *every* candidate is faulted.
OBSTRUCTED_PENALTY = 1.0e6
INFEASIBLE = dd_core.BIG


class NoServingElevator(ValueError):
    """No elevator stops at both floors of a request (contract rule 6)."""


class Allocator(ABC):
    """Chooses an elevator for each incoming destination call.

    ``states[i]["id"]`` is the index of the car in ``config.building.elevators``.
    """

    name: str = "ABSTRACT"

    def __init__(self, config: SimulationConfig) -> None:
        self.config = config
        self.cars: tuple[ElevatorConfig, ...] = config.building.elevators
        self.last_costs: list[float] = []

    def car(self, state: dict) -> ElevatorConfig:
        return self.cars[int(state["id"])]

    def candidates(self, request: CallRequest, states: Sequence[dict]) -> list[int]:
        """Positions in ``states`` of cars that stop at both ``src`` and ``dst``."""
        return [i for i, s in enumerate(states) if self.car(s).serves(request.src, request.dst)]

    @abstractmethod
    def cost(self, request: CallRequest, state: dict) -> float:
        """Cost of giving ``request`` to one (eligible) car; lower is better."""

    def select(self, request: CallRequest, states: Sequence[dict]) -> int:
        """Return the ``id`` of the chosen car (ties -> lowest index)."""
        if not states:
            raise ValueError("no elevators available")
        eligible = set(self.candidates(request, states))
        if not eligible:
            raise NoServingElevator(f"request {request.request_id}: no elevator stops at both "
                                    f"{request.src} and {request.dst}")
        costs = []
        for i, s in enumerate(states):
            if i not in eligible:
                costs.append(INFEASIBLE)
                continue
            c = self.cost(request, s)
            costs.append(c + OBSTRUCTED_PENALTY if s.get("obstructed") else c)
        self.last_costs = costs
        best = min(eligible)
        for i in sorted(eligible):
            if costs[i] < costs[best] - 1e-9:
                best = i
        return int(states[best]["id"])


class DestinationDispatchAllocator(Allocator):
    """Minimum marginal cost: insert the call into every eligible car's
    predicted route and pick the car whose *total* passenger time grows the
    least (Section 12: the metric to minimise is ``DROPOFF - ASSIGN``)."""

    name = "DD"

    def cost(self, request: CallRequest, state: dict) -> float:
        return dd_core.marginal_cost(self._with_phys(state), request.src, request.dst, None)[0]

    def predict(self, request: CallRequest, state: dict) -> dict:
        """Predicted pickup/drop-off (seconds from now) if ``state``'s car takes the call."""
        return dd_core.simulate(self._with_phys(state), None, [request.src, request.dst])

    def _with_phys(self, state: dict) -> dict:
        if "phys" in state:
            return state
        return dict(state, phys=self.car(state).physics())


class ScanAllocator(Allocator):
    """Classic nearest-car rule with SCAN sweep distance, measured within
    the car's own floor range.  It ignores load, existing stops and
    destinations - which is exactly what DD improves on."""

    name = "SCAN"

    @staticmethod
    def sweep_distance(pos: float, d: int, src: int, pdir: int, lo: int, hi: int) -> float:
        if d == 0:
            return abs(src - pos)
        if d > 0:
            if pdir > 0 and src >= pos:
                return src - pos
            if pdir < 0:
                return (hi - pos) + (hi - src)
            return (hi - pos) + (hi - lo) + (src - lo)
        if pdir < 0 and src <= pos:
            return pos - src
        if pdir > 0:
            return (pos - lo) + (src - lo)
        return (pos - lo) + (hi - lo) + (hi - src)

    def cost(self, request: CallRequest, state: dict) -> float:
        car = self.car(state)
        d = state["dir"] if (state["riders"] or state["waiting"]) else 0
        return self.sweep_distance(float(state["pos"]), int(d), request.src, int(request.direction),
                                   car.min_floor, car.max_floor)


class FCFSAllocator(Allocator):
    """First-come-first-served: the eligible car with the fewest outstanding
    requests takes the call."""

    name = "FCFS"

    def cost(self, request: CallRequest, state: dict) -> float:
        return float(len(state["riders"]) + len(state["waiting"]))


ALLOCATORS: dict[str, type[Allocator]] = {
    "DD": DestinationDispatchAllocator,
    "SCAN": ScanAllocator,
    "FCFS": FCFSAllocator,
}


def make_allocator(name: str, config: SimulationConfig) -> Allocator:
    try:
        cls = ALLOCATORS[name.upper()]
    except KeyError as exc:
        raise ValueError(f"unknown algorithm '{name}', choose from {list(ALLOCATORS)}") from exc
    return cls(config)

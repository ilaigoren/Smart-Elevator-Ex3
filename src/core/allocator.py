"""Allocation strategies (Strategy pattern).

Every allocator receives the *wire-format* snapshots produced by
:meth:`Elevator.snapshot` - the same JSON the ESP32 receives - so a strategy
can run locally or remotely without any change to the simulator.

* :class:`DestinationDispatchAllocator` - minimum marginal cost insertion.
* :class:`ScanAllocator`  - baseline: nearest car by SCAN sweep distance.
* :class:`FCFSAllocator`  - baseline: shortest queue, strictly sequential service.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Sequence

from . import dd_core
from .models import CallRequest
from .routing import CollectivePolicy, RoutingPolicy, SequentialPolicy

#: cost added for a car whose door-obstruction alarm is active.  Large enough
#: that a faulted car is only chosen when *every* car is faulted, finite so the
#: ranking among faulted cars still follows the real cost.
OBSTRUCTED_PENALTY = 1.0e6


def apply_fault_penalty(costs: list[float], states: Sequence[dict]) -> list[float]:
    return [c + OBSTRUCTED_PENALTY if s.get("obstructed") else c for c, s in zip(costs, states)]


class Allocator(ABC):
    """Chooses an elevator for each incoming destination call."""

    name: str = "ABSTRACT"
    #: routing policy class the cars must use with this allocator
    routing_policy: type[RoutingPolicy] = CollectivePolicy

    def __init__(self, params: dict[str, float], min_floor: int, max_floor: int) -> None:
        self.params = dict(params)
        self.min_floor = min_floor
        self.max_floor = max_floor
        self.last_costs: list[float] = []

    @abstractmethod
    def costs(self, request: CallRequest, states: Sequence[dict]) -> list[float]:
        """Cost of giving ``request`` to each car (lower is better)."""

    def select(self, request: CallRequest, states: Sequence[dict]) -> int:
        """Return the id of the chosen car (ties -> lowest id)."""
        if not states:
            raise ValueError("no elevators available")
        costs = apply_fault_penalty(self.costs(request, states), states)
        self.last_costs = costs
        best = 0
        for i in range(1, len(costs)):
            if costs[i] < costs[best] - 1e-9:
                best = i
        return int(states[best]["id"])


class DestinationDispatchAllocator(Allocator):
    """Minimum marginal cost: insert the call into every car's predicted route
    and pick the car whose *total* passenger time grows the least.

    A car reporting a door obstruction receives :data:`OBSTRUCTED_PENALTY`
    (applied in :meth:`Allocator.select`, so the baselines honour it too) and
    therefore gets no new calls until the alarm is cleared."""

    name = "DD"
    routing_policy = CollectivePolicy

    def costs(self, request: CallRequest, states: Sequence[dict]) -> list[float]:
        return [dd_core.marginal_cost(s, request.src, request.target, self.params)[0] for s in states]

    def predict(self, request: CallRequest, state: dict) -> dict:
        """Predicted pickup/arrival (seconds from now) if ``state``'s car takes the call."""
        return dd_core.simulate(state, self.params, [request.src, request.target])


class ScanAllocator(Allocator):
    """Classic nearest-car rule with SCAN sweep distance.

    The cost is the number of floors the car must sweep (continuing in its
    current direction to the building end before reversing) to reach the
    caller *moving in the caller's direction*.  It ignores load, existing
    stops and destinations - which is exactly what DD improves on.
    """

    name = "SCAN"
    routing_policy = CollectivePolicy

    def sweep_distance(self, pos: float, d: int, src: int, pdir: int) -> float:
        lo, hi = self.min_floor, self.max_floor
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

    def costs(self, request: CallRequest, states: Sequence[dict]) -> list[float]:
        pdir = int(request.direction)
        out = []
        for s in states:
            d = s["dir"] if (s["riders"] or s["waiting"]) else 0
            out.append(self.sweep_distance(float(s["pos"]), int(d), request.src, pdir))
        return out


class FCFSAllocator(Allocator):
    """First-come-first-served: the car with the fewest outstanding requests
    takes the call, and every car serves its queue strictly in order, one
    passenger at a time (no grouping)."""

    name = "FCFS"
    routing_policy = SequentialPolicy

    def costs(self, request: CallRequest, states: Sequence[dict]) -> list[float]:
        return [float(len(s["riders"]) + len(s["waiting"])) for s in states]


ALLOCATORS: dict[str, type[Allocator]] = {
    "DD": DestinationDispatchAllocator,
    "SCAN": ScanAllocator,
    "FCFS": FCFSAllocator,
}


def make_allocator(name: str, params: dict[str, float], min_floor: int, max_floor: int) -> Allocator:
    try:
        cls = ALLOCATORS[name.upper()]
    except KeyError as exc:
        raise ValueError(f"unknown algorithm '{name}', choose from {list(ALLOCATORS)}") from exc
    return cls(params, min_floor, max_floor)

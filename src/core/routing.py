"""Car-level routing policies (Strategy pattern).

An allocator decides *which* car serves a request; the car's routing policy
decides *in which order* the car visits its stops.  Routing is a property of
the car (the simulator side), not of the allocation algorithm.

* :class:`CollectivePolicy` - destination-aware selective-collective routing
  (used with DD and SCAN).  It delegates to :mod:`src.core.dd_core` so the
  run-time behaviour is identical to what the DD estimator predicts.
* :class:`SequentialPolicy` - strict first-come-first-served service, one
  passenger at a time (used with the FCFS baseline).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Optional

from . import dd_core

if TYPE_CHECKING:  # pragma: no cover
    from .elevator import Elevator
    from .models import Passenger

Stop = tuple[int, int]  # (floor, travel_direction)


class RoutingPolicy(ABC):
    name: str = "abstract"

    @abstractmethod
    def next_stop(self, car: "Elevator", moving: bool) -> Optional[Stop]:
        """Next floor to visit and the direction of travel, or ``None``."""

    @abstractmethod
    def plan_service(self, car: "Elevator", floor: int) -> tuple[list["Passenger"], list["Passenger"], int]:
        """Who alights, who boards, and the car's direction after the stop."""

    @abstractmethod
    def queue(self, car: "Elevator", snapshot: dict) -> list[int]:
        """Planned stop floors in visiting order (``ElevatorState.queue``)."""


class CollectivePolicy(RoutingPolicy):
    name = "collective"

    def next_stop(self, car: "Elevator", moving: bool) -> Optional[Stop]:
        riders, waiting = car.route_lists()
        pos = car.route_position if moving else car.position
        res = dd_core.next_stop(pos, car.direction, moving, riders, waiting, len(car.riders), car.capacity)
        if res is None:
            return None
        return int(round(res[0])), int(res[1])

    def plan_service(self, car: "Elevator", floor: int):
        leaving = tuple(p for p in car.riders if p.request.dst == floor)
        free = car.free_kg(exclude=leaving)          # riders alighting here free their weight
        riders, waiting = car.route_lists(free)
        alight_ids, board_ids, new_dir = dd_core.service_stop(
            floor, car.direction, riders, waiting, len(car.riders), car.capacity)
        alight = [p for p in car.riders if p.rid in alight_ids]
        by_id = {p.rid: p for p in car.waiting}
        board = []
        for i in board_ids:                          # dd_core counts persons; also respect max_weight_kg
            p = by_id[i]
            if car.passenger_kg(p) <= free + 1e-9:
                board.append(p)
                free -= car.passenger_kg(p)
        return alight, board, int(new_dir)

    def queue(self, car: "Elevator", snapshot: dict) -> list[int]:
        trace: list = []
        dd_core.simulate(snapshot, None, None, trace)
        return [int(f) for f in trace]


class SequentialPolicy(RoutingPolicy):
    """Serve requests strictly in assignment order, no ride sharing."""

    name = "sequential"

    def _head_floor(self, car: "Elevator") -> Optional[int]:
        if car.riders:
            return car.riders[0].request.dst
        if car.waiting:
            return car.waiting[0].request.src
        return None

    def next_stop(self, car: "Elevator", moving: bool) -> Optional[Stop]:
        f = self._head_floor(car)
        if f is None:
            return None
        return f, dd_core.sgn(f - car.position)

    def plan_service(self, car: "Elevator", floor: int):
        alight = [p for p in car.riders if p.request.dst == floor]
        board: list = []
        if len(car.riders) - len(alight) == 0 and car.waiting:
            head = car.waiting[0]
            if head.request.src == floor:
                board = [head]
        if board:
            new_dir = int(board[0].request.direction)
        else:
            remaining = [p for p in car.riders if p not in alight]
            if remaining:
                new_dir = dd_core.sgn(remaining[0].request.dst - floor)
            elif car.waiting:
                new_dir = dd_core.sgn(car.waiting[0].request.src - floor)
            else:
                new_dir = 0
        return alight, board, new_dir

    def queue(self, car: "Elevator", snapshot: dict) -> list[int]:
        stops = list(snapshot["riders"])
        for src, dst in snapshot["waiting"]:
            stops += [src, dst]
        out: list[int] = []
        here = car.current_floor if not car.is_moving else None
        for f in stops:
            if (out and out[-1] == f) or (not out and f == here):
                continue
            out.append(int(f))
        return out

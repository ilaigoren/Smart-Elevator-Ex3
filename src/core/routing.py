"""Car-level routing policies (Strategy pattern).

An allocator decides *which* car serves a request; the car's routing policy
decides *in which order* the car visits its stops.

* :class:`CollectivePolicy` - destination-aware selective-collective routing
  (used by DD and SCAN).  It delegates to :mod:`src.core.dd_core` so the
  run-time behaviour is identical to what the DD estimator predicts.
* :class:`SequentialPolicy` - strict first-come-first-served service, one
  passenger at a time (used by the FCFS baseline).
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


class CollectivePolicy(RoutingPolicy):
    name = "collective"

    def next_stop(self, car: "Elevator", moving: bool) -> Optional[Stop]:
        riders, waiting = car.route_lists()
        res = dd_core.next_stop(car.position, car.direction, moving, riders, waiting,
                                len(car.riders), car.spec.capacity)
        if res is None:
            return None
        return int(round(res[0])), int(res[1])

    def plan_service(self, car: "Elevator", floor: int):
        riders, waiting = car.route_lists()
        alight_ids, board_ids, new_dir = dd_core.service_stop(
            floor, car.direction, riders, waiting, len(car.riders), car.spec.capacity)
        alight = [p for p in car.riders if p.rid in alight_ids]
        by_id = {p.rid: p for p in car.waiting}
        board = [by_id[i] for i in board_ids]
        return alight, board, int(new_dir)


class SequentialPolicy(RoutingPolicy):
    """Serve requests strictly in assignment order, no ride sharing."""

    name = "sequential"

    def _head_floor(self, car: "Elevator") -> Optional[int]:
        if car.riders:
            return car.riders[0].request.target
        if car.waiting:
            return car.waiting[0].request.src
        return None

    def next_stop(self, car: "Elevator", moving: bool) -> Optional[Stop]:
        f = self._head_floor(car)
        if f is None:
            return None
        return f, dd_core.sgn(f - car.position)

    def plan_service(self, car: "Elevator", floor: int):
        alight = [p for p in car.riders if p.request.target == floor]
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
                new_dir = dd_core.sgn(remaining[0].request.target - floor)
            elif car.waiting:
                new_dir = dd_core.sgn(car.waiting[0].request.src - floor)
            else:
                new_dir = 0
        return alight, board, new_dir

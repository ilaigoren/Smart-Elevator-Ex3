"""Building aggregate: owns the shafts/cars and the floor range."""
from __future__ import annotations

from typing import Iterator

from .config import BuildingSpec, ElevatorSpec
from .elevator import Elevator
from .routing import RoutingPolicy


class Building:
    def __init__(self, spec: BuildingSpec, elevator_spec: ElevatorSpec, policy_factory: type[RoutingPolicy]) -> None:
        self.spec = spec
        self.elevator_spec = elevator_spec
        self.elevators: list[Elevator] = [
            Elevator(i, elevator_spec, spec.min_floor, spec.max_floor,
                     start_floor=spec.lobby_floor, policy=policy_factory())
            for i in range(spec.num_elevators)
        ]

    def __iter__(self) -> Iterator[Elevator]:
        return iter(self.elevators)

    def __len__(self) -> int:
        return len(self.elevators)

    @property
    def floors(self) -> range:
        return range(self.spec.min_floor, self.spec.max_floor + 1)

    def contains(self, floor: int) -> bool:
        return self.spec.min_floor <= floor <= self.spec.max_floor

    def elevator(self, elevator_id: int) -> Elevator:
        return self.elevators[elevator_id]

    def snapshots(self) -> list[dict]:
        return [e.snapshot() for e in self.elevators]

    def step(self, now: float, dt: float, sink=None) -> None:
        for e in self.elevators:
            e.step(now, dt, sink)

    def is_quiescent(self) -> bool:
        """No passenger on board or waiting for any car."""
        return all(e.pending_count() == 0 for e in self.elevators)

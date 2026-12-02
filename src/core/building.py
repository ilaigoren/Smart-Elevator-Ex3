"""Building aggregate: owns the cars, built from a contract ``Building``."""
from __future__ import annotations

from typing import Iterator, Optional

from .config import BuildingConfig
from .elevator import Elevator
from .routing import RoutingPolicy


class Building:
    def __init__(self, spec: BuildingConfig, policy_factory: type[RoutingPolicy]) -> None:
        self.spec = spec
        self.elevators: list[Elevator] = [Elevator(i, e, policy=policy_factory())
                                          for i, e in enumerate(spec.elevators)]
        self._by_name = {e.name: e for e in self.elevators}

    def __iter__(self) -> Iterator[Elevator]:
        return iter(self.elevators)

    def __len__(self) -> int:
        return len(self.elevators)

    @property
    def floors(self) -> tuple[int, ...]:
        return self.spec.floors.values

    def contains(self, floor: int) -> bool:
        return floor in self.spec.floors

    def elevator(self, elevator_id: int) -> Elevator:
        return self.elevators[elevator_id]

    def by_name(self, name: str) -> Optional[Elevator]:
        return self._by_name.get(name)

    def snapshots(self) -> list[dict]:
        return [e.snapshot() for e in self.elevators]

    def contract_states(self, now: float) -> list[dict]:
        return [e.contract_state(now) for e in self.elevators]

    def step(self, now: float, dt: float, sink=None) -> None:
        for e in self.elevators:
            e.step(now, dt, sink)

    def is_quiescent(self) -> bool:
        """No passenger on board or waiting for any car."""
        return all(e.pending_count() == 0 for e in self.elevators)

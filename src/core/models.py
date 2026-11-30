"""Plain domain value objects shared by every layer."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Direction(int, Enum):
    DOWN = -1
    IDLE = 0
    UP = 1

    @property
    def arrow(self) -> str:
        return {Direction.DOWN: "▼", Direction.IDLE: "■", Direction.UP: "▲"}[self]


class ElevatorPhase(str, Enum):
    """Finite-state machine of a car (door state is implied by the phase)."""

    IDLE = "IDLE"                    # doors closed, no work
    STARTING = "STARTING"            # accelerating away from a floor
    MOVING = "MOVING"                # cruising between floors
    STOPPING = "STOPPING"            # decelerating into a floor
    DOORS_OPENING = "DOORS_OPENING"
    DOORS_OPEN = "DOORS_OPEN"        # passengers transferring
    DOORS_CLOSING = "DOORS_CLOSING"

    @property
    def door_state(self) -> str:
        if self in (ElevatorPhase.DOORS_OPENING, ElevatorPhase.DOORS_OPEN, ElevatorPhase.DOORS_CLOSING):
            return self.value.replace("DOORS_", "")
        return "CLOSED"


class StopAction(str, Enum):
    PICKUP = "PICKUP"
    DROPOFF = "DROPOFF"


@dataclass(frozen=True)
class CallRequest:
    """A destination-dispatch hall call: at ``time`` a passenger on ``src``
    keys in ``target``."""

    request_id: int
    time: float
    src: int
    target: int

    def __post_init__(self) -> None:
        if self.src == self.target:
            raise ValueError(f"request {self.request_id}: src == target ({self.src})")
        if self.time < 0:
            raise ValueError(f"request {self.request_id}: negative time")

    @property
    def direction(self) -> Direction:
        return Direction.UP if self.target > self.src else Direction.DOWN

    def to_wire(self) -> dict:
        return {"id": self.request_id, "time": self.time, "src": self.src, "target": self.target}


@dataclass
class Passenger:
    """Lifecycle record of one request inside the simulation."""

    request: CallRequest
    elevator_id: int = -1
    assign_time: Optional[float] = None
    pickup_time: Optional[float] = None
    dropoff_time: Optional[float] = None
    predicted_arrival: Optional[float] = None
    #: simulated body mass, drawn once per passenger (feeds the cabin load cell)
    weight_kg: Optional[float] = None

    @property
    def rid(self) -> int:
        return self.request.request_id

    @property
    def wait_time(self) -> Optional[float]:
        return None if self.pickup_time is None else self.pickup_time - self.request.time

    @property
    def total_time(self) -> Optional[float]:
        return None if self.dropoff_time is None else self.dropoff_time - self.request.time

    @property
    def ride_time(self) -> Optional[float]:
        if self.pickup_time is None or self.dropoff_time is None:
            return None
        return self.dropoff_time - self.pickup_time


@dataclass(frozen=True)
class StopEvent:
    """One line of the stop-by-stop output log."""

    timestamp: float
    elevator_id: int
    floor: int
    action: StopAction
    request_id: int
    wait_time: float
    total_time: Optional[float] = None


@dataclass
class AllocationResult:
    elevator_id: int
    latency_ms: float = 0.0
    source: str = "LOCAL"           # LOCAL | ESP32-HTTP | ESP32-BLE | FALLBACK
    costs: list[float] = field(default_factory=list)

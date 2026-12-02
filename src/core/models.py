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
    """A contract ``Request`` (Section 9): at ``time_s`` one passenger on
    ``src`` keys in destination ``dst``."""

    request_id: str
    time_s: float
    src: int
    dst: int

    def __post_init__(self) -> None:
        if not isinstance(self.request_id, str) or not self.request_id:
            raise ValueError(f"request_id must be a non-empty string, got {self.request_id!r}")
        if self.src == self.dst:
            raise ValueError(f"request {self.request_id}: src == dst ({self.src})")
        if self.time_s < 0:
            raise ValueError(f"request {self.request_id}: negative time")

    @property
    def direction(self) -> Direction:
        return Direction.UP if self.dst > self.src else Direction.DOWN

    def to_contract(self) -> dict:
        return {"request_id": self.request_id, "time_s": self.time_s, "src": self.src, "dst": self.dst}

    @classmethod
    def from_contract(cls, d: dict) -> "CallRequest":
        return cls(str(d["request_id"]), float(d["time_s"]), int(d["src"]), int(d["dst"]))

    def to_wire(self) -> dict:
        """ESP32 firmware request block."""
        return {"id": self.request_id, "src": self.src, "dst": self.dst}


@dataclass
class Passenger:
    """Lifecycle record of one request inside the simulation."""

    request: CallRequest
    #: index of the assigned car (-1 = unassigned)
    elevator_id: int = -1
    #: contract id of the assigned car (e.g. ``"E1"``)
    elevator_name: str = ""
    assign_time: Optional[float] = None
    pickup_time: Optional[float] = None
    dropoff_time: Optional[float] = None
    predicted_arrival: Optional[float] = None
    #: seeded boarding (= alighting) time of this passenger, seconds
    boarding_s: Optional[float] = None
    #: simulated body mass, drawn once per passenger (feeds the cabin load cell)
    weight_kg: Optional[float] = None

    @property
    def rid(self) -> str:
        return self.request.request_id

    @property
    def wait_time(self) -> Optional[float]:
        return None if self.pickup_time is None else self.pickup_time - self.request.time_s

    @property
    def total_time(self) -> Optional[float]:
        return None if self.dropoff_time is None else self.dropoff_time - self.request.time_s

    @property
    def ride_time(self) -> Optional[float]:
        if self.pickup_time is None or self.dropoff_time is None:
            return None
        return self.dropoff_time - self.pickup_time


@dataclass(frozen=True)
class StopEvent:
    """A passenger boarded (PICKUP) or left (DROPOFF) when the doors opened."""

    timestamp: float
    elevator_id: int
    floor: int
    action: StopAction
    request_id: str
    wait_time: float
    total_time: Optional[float] = None


@dataclass
class AllocationResult:
    elevator_id: int
    latency_ms: float = 0.0
    source: str = "LOCAL"           # LOCAL | ESP32-HTTP | ESP32-BLE | FALLBACK
    costs: list[float] = field(default_factory=list)

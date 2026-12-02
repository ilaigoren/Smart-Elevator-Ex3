"""Standalone allocation algorithm (``CONTRACT.md`` Sections 4, 8-10).

The service speaks only the contract:

* it is initialised from a ``SimulationConfig``;
* it receives ``ElevatorState`` reports and ``Request`` messages;
* it answers every ``Request`` with a ``Response``
  ``{"request_id": ..., "elevator_id": ...}``.

It depends on nothing but the shared contract/config code and the strategy
library (:mod:`src.core.allocator`, :mod:`src.core.dd_core`) - never on the
simulator or the request generator - so any simulator or edge device that
speaks the contract can drive it.

Internal model
--------------
For every elevator the service keeps its own picture: last reported floor,
stop queue, and the passengers it assigned - split into *waiting* (not yet
picked up) and *riders*.  Each ``ElevatorState`` corrects the model:

* a waiting passenger whose ``src`` is no longer in ``queue`` has boarded;
* a rider whose ``dst`` is no longer in ``queue`` has arrived;
* the direction of travel is inferred from the first queued stop.

If a car keeps the same floor and the same next stop for longer than any
normal stop could take, the model flags it as *stalled* (e.g. doors held
open) and the strategies avoid it while alternatives exist.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Union

from ..core.allocator import Allocator, make_allocator
from ..core.config import ElevatorConfig, SimulationConfig
from ..core.contract import ContractError, message_kind
from ..core.models import CallRequest

ALGORITHM_NAMES = ("dd", "scan", "fcfs")
#: extra slack (s) on top of the longest normal stop before a car counts as stalled
STALL_SLACK_S = 10.0


@dataclass
class CarModel:
    index: int
    spec: ElevatorConfig
    floor: int
    time_s: float = 0.0
    queue: list[int] = field(default_factory=list)
    riders: list[tuple[str, int]] = field(default_factory=list)            # (request_id, dst)
    waiting: list[tuple[str, int, int]] = field(default_factory=list)      # (request_id, src, dst)
    persons: Optional[int] = None
    #: time since which neither the floor nor the next stop (queue[0]) has changed
    unchanged_since: Optional[float] = None

    @property
    def stall_threshold(self) -> float:
        s = self.spec
        return (s.door_open_s + s.door_close_s + 2 * s.max_persons * s.boarding_time_s.mean
                + STALL_SLACK_S)

    def stalled(self, now: float) -> bool:
        return self.unchanged_since is not None and now - self.unchanged_since > self.stall_threshold

    def direction(self) -> int:
        for f in self.queue:
            if f != self.floor:
                return 1 if f > self.floor else -1
        return 0

    def update(self, state: Mapping) -> None:
        floor, queue, t = int(state["floor"]), [int(f) for f in state["queue"]], float(state["time_s"])
        # progress = a new floor or a new next stop; calls appended to the queue are not progress
        if queue and self.queue and floor == self.floor and queue[0] == self.queue[0]:
            if self.unchanged_since is None:
                self.unchanged_since = self.time_s
        else:
            self.unchanged_since = None
        self.floor, self.queue, self.time_s = floor, queue, t
        self.persons = state.get("persons")
        pending = set(queue)
        self.riders = [r for r in self.riders if r[1] in pending]
        still_waiting = []
        for rid, src, dst in self.waiting:
            if src in pending:
                still_waiting.append((rid, src, dst))
            elif dst in pending:
                self.riders.append((rid, dst))               # boarded, still riding
        self.waiting = still_waiting

    def snapshot(self, now: float) -> dict:
        """Wire-format state for the strategy library."""
        return {"id": self.index, "pos": float(self.floor), "dir": self.direction(), "moving": False,
                "v": 0.0, "busy": 0.0, "cap": self.spec.max_persons,
                "riders": [dst for _, dst in self.riders],
                "waiting": [[src, dst] for _, src, dst in self.waiting],
                "phys": self.spec.physics(), "obstructed": self.stalled(now)}


class AllocatorService:
    """Contract-level allocation algorithm (``dd``, ``scan`` or ``fcfs``)."""

    def __init__(self, config: Union[SimulationConfig, Mapping[str, Any]], algorithm: str = "dd") -> None:
        if algorithm.lower() not in ALGORITHM_NAMES:
            raise ValueError(f"unknown algorithm '{algorithm}', choose from {ALGORITHM_NAMES}")
        self.algorithm = algorithm.lower()
        self.configure(config)

    # ------------------------------------------------------------- set-up
    def configure(self, config: Union[SimulationConfig, Mapping[str, Any]]) -> None:
        """(Re)initialise from a ``SimulationConfig`` (object or JSON dict)."""
        self.config = config if isinstance(config, SimulationConfig) else SimulationConfig.from_dict(config)
        self.strategy: Allocator = make_allocator(self.algorithm, self.config)
        self.cars = [CarModel(i, e, e.initial_floor) for i, e in enumerate(self.config.elevators)]
        self._by_id = {c.spec.id: c for c in self.cars}
        self.now = 0.0
        self.assignments: dict[str, str] = {}

    # ----------------------------------------------------------- messages
    def on_state(self, state: Mapping) -> None:
        """Apply an ``ElevatorState`` report to the internal model."""
        self.config.check_state(state)
        self._by_id[state["elevator_id"]].update(state)
        self.now = max(self.now, float(state["time_s"]))

    def on_request(self, request: Mapping) -> dict:
        """Answer a ``Request`` with a contract ``Response``."""
        self.config.check_request(request)
        if request["request_id"] in self.assignments:
            raise ContractError(f"duplicate request_id '{request['request_id']}'")
        req = CallRequest.from_contract(request)
        self.now = max(self.now, req.time_s)
        states = [c.snapshot(self.now) for c in self.cars]
        idx = self.strategy.select(req, states)
        car = self.cars[idx]
        car.waiting.append((req.request_id, req.src, req.dst))
        response = {"request_id": req.request_id, "elevator_id": car.spec.id}
        self.config.check_response(request, response)                 # rule 8
        self.assignments[req.request_id] = car.spec.id
        return response

    def handle(self, message: Mapping) -> Optional[dict]:
        """Dispatch any contract message; returns a ``Response`` for requests."""
        kind = message_kind(message)
        if kind == "SimulationConfig":
            self.configure(message)
            return None
        if kind == "ElevatorState":
            self.on_state(message)
            return None
        if kind == "Request":
            return self.on_request(message)
        raise ContractError(f"the algorithm does not accept {kind} messages")

    @property
    def last_costs(self) -> list[float]:
        return self.strategy.last_costs

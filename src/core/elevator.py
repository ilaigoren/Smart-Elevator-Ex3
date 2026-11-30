"""Elevator car: physics state machine + passenger bookkeeping."""
from __future__ import annotations

import math
import random
from typing import Callable, Optional

from .config import ElevatorSpec
from .models import Direction, ElevatorPhase, Passenger, StopAction, StopEvent
from .routing import CollectivePolicy, RoutingPolicy

_TOL = 1e-9
EventSink = Callable[[StopEvent], None]

# --- simulated cabin sensors ---------------------------------------------
#: mean / std-dev / clamp range of a passenger's body mass (kg)
PASSENGER_KG_MEAN, PASSENGER_KG_SD, PASSENGER_KG_RANGE = 75.0, 12.0, (40.0, 130.0)
#: rated load per capacity slot (EN 81-20 uses 75 kg per person)
RATED_KG_PER_PERSON = 75.0
#: vibration (RMS, m/s^2) - baseline, extra at full speed, extra while doors move
VIB_IDLE, VIB_PER_SPEED, VIB_DOORS, VIB_NOISE = 0.02, 0.12, 0.05, 0.01
VIB_ALERT = 0.25


def passenger_weight(rid: int) -> float:
    """Deterministic pseudo-random body mass for request ``rid`` (reproducible runs)."""
    w = random.Random(rid * 7919 + 17).gauss(PASSENGER_KG_MEAN, PASSENGER_KG_SD)
    lo, hi = PASSENGER_KG_RANGE
    return round(min(hi, max(lo, w)), 1)


class Elevator:
    """One car in a shaft.

    Motion model (identical to the one used by the DD estimator):

    * leaving a floor costs ``accel_decel_delay / 2`` (STARTING),
    * cruising costs ``1 / speed`` seconds per floor (MOVING),
    * arriving costs ``accel_decel_delay / 2`` (STOPPING),
    * each stop costs ``door_open + transfer * (alighting + boarding) + door_close``.

    Who alights/boards is decided on arrival by the routing policy and the
    passengers physically move when the doors have finished opening.
    """

    def __init__(self, elevator_id: int, spec: ElevatorSpec, min_floor: int, max_floor: int,
                 start_floor: int = 0, policy: Optional[RoutingPolicy] = None) -> None:
        if not (min_floor <= start_floor <= max_floor):
            raise ValueError("start_floor outside building")
        self.elevator_id = elevator_id
        self.spec = spec
        self.min_floor = min_floor
        self.max_floor = max_floor
        self.policy: RoutingPolicy = policy or CollectivePolicy()

        self.position: float = float(start_floor)
        self.direction: int = Direction.IDLE.value
        self.phase: ElevatorPhase = ElevatorPhase.IDLE
        self.timer: float = 0.0
        self.target: Optional[int] = None

        self.riders: list[Passenger] = []
        self.waiting: list[Passenger] = []
        self._plan: Optional[tuple[list[Passenger], list[Passenger], int]] = None
        self._last_transfers: int = 0

        # fault injection: light-curtain / door-edge obstruction
        self.door_obstructed: bool = False
        self._vib_rng = random.Random(1000 + elevator_id)

        # statistics
        self.floors_travelled: float = 0.0
        self.stops_made: int = 0
        self.max_load_seen: int = 0
        self.obstructed_time: float = 0.0

    # ------------------------------------------------------------- queries
    @property
    def load(self) -> int:
        return len(self.riders)

    @property
    def is_moving(self) -> bool:
        return self.phase in (ElevatorPhase.STARTING, ElevatorPhase.MOVING)

    @property
    def current_floor(self) -> int:
        return int(round(self.position))

    def pending_count(self) -> int:
        return len(self.riders) + len(self.waiting)

    def queued_stops(self) -> list[int]:
        """Distinct floors the car still has to visit (for display)."""
        floors = {p.request.target for p in self.riders} | {p.request.src for p in self.waiting}
        floors |= {p.request.target for p in self.waiting}
        return sorted(floors)

    def route_lists(self) -> tuple[list[list], list[list]]:
        """Riders ``[target, rid]`` and waiting ``[src, target, rid]`` for dd_core."""
        riders = [[p.request.target, p.rid] for p in self.riders]
        waiting = [[p.request.src, p.request.target, p.rid] for p in self.waiting]
        return riders, waiting

    def _service_time(self, n_alight: int, n_board: int) -> float:
        s = self.spec
        return s.door_open_time + s.passenger_transfer_time * (n_alight + n_board) + s.door_close_time

    def snapshot(self) -> dict:
        """Wire-format state consumed by allocators (locally or on the ESP32)."""
        riders = [p.request.target for p in self.riders]
        waiting = [[p.request.src, p.request.target] for p in self.waiting]
        busy = 0.0
        moving = False
        s = self.spec
        ph = self.phase
        if ph == ElevatorPhase.STARTING:
            moving, busy = True, self.timer          # remaining accel; decel added by estimator
        elif ph == ElevatorPhase.MOVING:
            moving = True
        elif ph == ElevatorPhase.STOPPING:
            busy = self.timer                        # stop at `pos` is served next
        elif ph == ElevatorPhase.DOORS_OPENING and self._plan is not None:
            # report the lists as they will be once the planned transfer happens
            alight, board, _ = self._plan
            riders = [p.request.target for p in self.riders if p not in alight] + \
                     [p.request.target for p in board]
            waiting = [[p.request.src, p.request.target] for p in self.waiting if p not in board]
            busy = self.timer + s.passenger_transfer_time * (len(alight) + len(board)) + s.door_close_time
        elif ph == ElevatorPhase.DOORS_OPEN:
            busy = self.timer + s.door_close_time
        elif ph == ElevatorPhase.DOORS_CLOSING:
            busy = self.timer
        return {
            "id": self.elevator_id,
            "pos": round(self.position, 6),
            "dir": self.direction,
            "moving": moving,
            "busy": round(busy, 6),
            "cap": s.capacity,
            "riders": riders,
            "waiting": waiting,
            # local-only fault flag (stripped by remote bridges before hitting the wire)
            "obstructed": self.door_obstructed,
        }

    # ------------------------------------------------------------- sensors
    def current_speed(self) -> float:
        """Signed car speed in floors/s as an encoder would report it.

        The kinematic model lumps acceleration into the STARTING / STOPPING
        dwell; the sensor shows that dwell as a linear ramp so the telemetry
        has a realistic profile.  Positive = up.
        """
        v = self.spec.speed_floors_per_sec
        half = self.spec.accel_decel_delay / 2.0
        if self.phase == ElevatorPhase.MOVING:
            frac = 1.0
        elif self.phase == ElevatorPhase.STARTING and half > _TOL:
            frac = 1.0 - self.timer / half
        elif self.phase == ElevatorPhase.STOPPING and half > _TOL:
            frac = self.timer / half
        else:
            frac = 0.0
        return round(self.direction * v * max(0.0, min(1.0, frac)), 3)

    def weight_load_kg(self) -> float:
        return round(sum(p.weight_kg or PASSENGER_KG_MEAN for p in self.riders), 1)

    def sensors(self) -> dict:
        """One sample of every simulated cabin sensor plus derived alerts."""
        speed = self.current_speed()
        vmax = self.spec.speed_floors_per_sec or 1.0
        doors_moving = self.phase in (ElevatorPhase.DOORS_OPENING, ElevatorPhase.DOORS_CLOSING)
        vib = VIB_IDLE + VIB_PER_SPEED * abs(speed) / vmax + (VIB_DOORS if doors_moving else 0.0)
        vib = max(0.0, vib + self._vib_rng.gauss(0.0, VIB_NOISE))
        kg = self.weight_load_kg()
        rated = self.spec.capacity * RATED_KG_PER_PERSON
        alerts = []
        if self.door_obstructed:
            alerts.append("DOOR_OBSTRUCTED")
        if kg > rated:
            alerts.append("OVERLOAD")
        if vib > VIB_ALERT:
            alerts.append("HIGH_VIBRATION")
        return {
            "current_speed": speed,
            "position": round(self.position, 3),
            "weight_load_kg": kg,
            "rated_load_kg": rated,
            "vibration_level": round(vib, 3),
            "door_obstructed": self.door_obstructed,
            "alerts": alerts,
        }

    def view(self) -> dict:
        """Rich state for the GUI."""
        return {
            "id": self.elevator_id,
            "pos": round(self.position, 3),
            "dir": self.direction,
            "phase": self.phase.value,
            "door": self.phase.door_state,
            "load": self.load,
            "capacity": self.spec.capacity,
            "target": self.target,
            "stops": self.queued_stops(),
            "riders": [p.request.target for p in self.riders],
            "waiting": [[p.request.src, p.request.target] for p in self.waiting],
            "floors_travelled": round(self.floors_travelled, 1),
            "stops_made": self.stops_made,
            "sensors": self.sensors(),
        }

    # ------------------------------------------------------------ commands
    def assign(self, passenger: Passenger) -> None:
        r = passenger.request
        if not (self.min_floor <= r.src <= self.max_floor and self.min_floor <= r.target <= self.max_floor):
            raise ValueError(f"request {r.request_id} outside building floors")
        passenger.elevator_id = self.elevator_id
        if passenger.weight_kg is None:
            passenger.weight_kg = passenger_weight(passenger.rid)
        self.waiting.append(passenger)

    def set_door_obstructed(self, obstructed: bool) -> None:
        """Raise / clear a door-obstruction alarm.  While raised the car keeps
        (or re-opens) its doors at the current floor and will not depart; a car
        in motion is unaffected until its next stop."""
        self.door_obstructed = bool(obstructed)

    def step(self, now: float, dt: float, sink: Optional[EventSink] = None) -> None:
        """Advance the car by ``dt`` seconds starting at simulation time ``now``."""
        remaining = dt
        guard = 0
        while remaining > _TOL:
            guard += 1
            if guard > 64:  # several zero-length transitions at most
                break
            t_here = now + (dt - remaining)
            if self.door_obstructed and self._hold_for_obstruction():
                self.obstructed_time += remaining
                break
            if self.phase == ElevatorPhase.IDLE:
                if not self._decide(t_here, sink):
                    break
                continue
            if self.phase == ElevatorPhase.MOVING:
                remaining = self._move(remaining)
                continue
            used = min(remaining, self.timer)
            self.timer -= used
            remaining -= used
            if self.timer <= _TOL:
                self._finish_phase(now + (dt - remaining), sink)

    # ------------------------------------------------------------ internals
    def _hold_for_obstruction(self) -> bool:
        """Door safety logic.  Returns True when the car must hold this tick."""
        ph = self.phase
        if ph == ElevatorPhase.DOORS_CLOSING:
            # light curtain interrupted: reverse the doors (re-open fully)
            self.phase, self.timer = ElevatorPhase.DOORS_OPEN, 0.0
            return True
        if ph == ElevatorPhase.IDLE:
            nxt = self.policy.next_stop(self, moving=False)
            if nxt is not None and abs(nxt[0] - self.position) <= _TOL:
                return False            # serve passengers at this floor, then hold
            # parked (or would depart): open the doors and stay out of service
            self.phase, self.timer = ElevatorPhase.DOORS_OPEN, 0.0
            return True
        # keep transferring passengers, then hold with doors open
        return ph == ElevatorPhase.DOORS_OPEN and self.timer <= _TOL

    def _decide(self, t_here: float, sink: Optional[EventSink]) -> bool:
        """IDLE (doors closed, stationary): choose the next action.
        Returns False when there is nothing to do."""
        nxt = self.policy.next_stop(self, moving=False)
        if nxt is None:
            self.direction = Direction.IDLE.value
            self.target = None
            return False
        floor, d = nxt
        self.target = floor
        if abs(floor - self.position) <= _TOL:
            self.direction = d
            return self._arrive(t_here, sink)
        self.direction = d
        self.phase = ElevatorPhase.STARTING
        self.timer = self.spec.accel_decel_delay / 2.0
        if self.timer <= _TOL:
            self.phase = ElevatorPhase.MOVING
        return True

    def _move(self, remaining: float) -> float:
        nxt = self.policy.next_stop(self, moving=True)
        if nxt is not None:
            f = nxt[0]
            if (f - self.position) * self.direction > _TOL:
                self.target = f
        if self.target is None or (self.target - self.position) * self.direction <= _TOL:
            # nothing reachable ahead: brake at the next floor in the travel direction
            if self.direction > 0:
                nxt_floor = math.floor(self.position + _TOL) + 1
            else:
                nxt_floor = math.ceil(self.position - _TOL) - 1
            self.target = max(self.min_floor, min(self.max_floor, nxt_floor))
        dist = abs(self.target - self.position)
        reach = self.spec.speed_floors_per_sec * remaining
        if reach + _TOL >= dist:
            self.position = float(self.target)
            self.floors_travelled += dist
            remaining -= dist / self.spec.speed_floors_per_sec
            self.phase = ElevatorPhase.STOPPING
            self.timer = self.spec.accel_decel_delay / 2.0
            return max(remaining, 0.0)
        self.position += self.direction * reach
        self.floors_travelled += reach
        return 0.0

    def _arrive(self, t_here: float, sink: Optional[EventSink]) -> bool:
        """Car is stationary at a floor: plan the service and open the doors
        (or go back to IDLE if there is nobody to serve here)."""
        floor = self.current_floor
        self.position = float(floor)
        alight, board, new_dir = self.policy.plan_service(self, floor)
        if not alight and not board:
            self.phase = ElevatorPhase.IDLE
            if self.direction != new_dir:
                self.direction = new_dir
                return True     # re-decide immediately with the new direction
            return False
        self._plan = (alight, board, new_dir)
        self.phase = ElevatorPhase.DOORS_OPENING
        self.timer = self.spec.door_open_time
        if self.timer <= _TOL:
            self._finish_phase(t_here, sink)
        return True

    def _finish_phase(self, t: float, sink: Optional[EventSink]) -> None:
        s = self.spec
        if self.phase == ElevatorPhase.STARTING:
            self.phase = ElevatorPhase.MOVING
        elif self.phase == ElevatorPhase.STOPPING:
            self.phase = ElevatorPhase.IDLE
            self._arrive(t, sink)
        elif self.phase == ElevatorPhase.DOORS_OPENING:
            self._transfer(t, sink)
            self.phase = ElevatorPhase.DOORS_OPEN
            self.timer = s.passenger_transfer_time * self._last_transfers
            if self.timer <= _TOL:
                self._finish_phase(t, sink)
        elif self.phase == ElevatorPhase.DOORS_OPEN:
            self.phase = ElevatorPhase.DOORS_CLOSING
            self.timer = s.door_close_time
            if self.timer <= _TOL:
                self._finish_phase(t, sink)
        elif self.phase == ElevatorPhase.DOORS_CLOSING:
            self.phase = ElevatorPhase.IDLE

    def _transfer(self, t_open: float, sink: Optional[EventSink]) -> None:
        """Doors are open: move passengers and emit stop events."""
        assert self._plan is not None
        alight, board, new_dir = self._plan
        self._plan = None
        floor = self.current_floor
        tr = self.spec.passenger_transfer_time
        t_alighted = t_open + tr * len(alight)
        for p in alight:
            self.riders.remove(p)
            p.dropoff_time = t_alighted
            if sink:
                sink(StopEvent(t_alighted, self.elevator_id, floor, StopAction.DROPOFF,
                               p.rid, round(p.wait_time or 0.0, 3), round(p.total_time or 0.0, 3)))
        for i, p in enumerate(board):
            self.waiting.remove(p)
            self.riders.append(p)
            p.pickup_time = t_alighted + tr * (i + 1)
            if sink:
                sink(StopEvent(p.pickup_time, self.elevator_id, floor, StopAction.PICKUP,
                               p.rid, round(p.wait_time or 0.0, 3), None))
        if len(self.riders) > self.spec.capacity:  # invariant - should never trigger
            raise RuntimeError(f"elevator {self.elevator_id} over capacity")
        self.max_load_seen = max(self.max_load_seen, len(self.riders))
        self.direction = new_dir
        self.stops_made += 1
        self._last_transfers = len(alight) + len(board)

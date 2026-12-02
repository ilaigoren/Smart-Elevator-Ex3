"""Elevator car: physics state machine + passenger bookkeeping.

Kinematics follow ``CONTRACT.md`` Section 7 exactly: constant acceleration
``acceleration_floors_per_s2`` up to ``max_speed_floors_per_s``, cruise, then
a constant deceleration of the same magnitude.  The trajectory is integrated
analytically, so event times do not depend on the simulator's time step.

A stop costs ``door_open_s`` (doors opening) + one ``boarding_s`` per
passenger leaving or entering + ``door_close_s``.  PICKUP and DROPOFF happen
the moment the doors have finished opening (Section 12).
"""
from __future__ import annotations

import math
import random
from typing import Callable, Optional

from . import dd_core
from .config import ElevatorConfig
from .models import Direction, ElevatorPhase, Passenger, StopAction, StopEvent
from .routing import CollectivePolicy, RoutingPolicy

_TOL = 1e-9
EventSink = Callable[[StopEvent], None]

# --- simulated cabin sensors ---------------------------------------------
#: mean / std-dev / clamp range of a passenger's body mass (kg)
PASSENGER_KG_MEAN, PASSENGER_KG_SD, PASSENGER_KG_RANGE = 75.0, 12.0, (40.0, 130.0)
#: vibration (RMS, m/s^2) - baseline, extra at full speed, extra while doors move
VIB_IDLE, VIB_PER_SPEED, VIB_DOORS, VIB_NOISE = 0.02, 0.12, 0.05, 0.01
VIB_ALERT = 0.25


def passenger_weight(rid: str) -> float:
    """Deterministic pseudo-random body mass for request ``rid`` (reproducible runs)."""
    w = random.Random(f"weight:{rid}").gauss(PASSENGER_KG_MEAN, PASSENGER_KG_SD)
    lo, hi = PASSENGER_KG_RANGE
    return round(min(hi, max(lo, w)), 1)


class MotionProfile:
    """Trip of ``dist`` floors from speed ``v0`` to rest: accelerate to ``vp``
    (<= vmax), cruise, decelerate.  Times are relative to the profile start."""

    __slots__ = ("v0", "vp", "acc", "dec", "t1", "t2", "t3", "d1", "d2")

    def __init__(self, dist: float, v0: float, vmax: float, acc: float) -> None:
        v0 = min(v0, vmax)
        vp = min(vmax, math.sqrt(acc * dist + 0.5 * v0 * v0))
        self.v0, self.acc = v0, acc
        if vp < v0:                     # cannot brake in time (rounding): uniform braking
            self.vp, self.dec = v0, (v0 * v0 / (2 * dist) if dist > _TOL else acc)
            self.t1 = self.t2 = self.d1 = self.d2 = 0.0
            self.t3 = v0 / self.dec if self.dec > 0 else 0.0
            return
        self.vp, self.dec = vp, acc
        self.d1 = (vp * vp - v0 * v0) / (2 * acc)
        d3 = vp * vp / (2 * acc)
        self.d2 = max(0.0, dist - self.d1 - d3)
        self.t1 = (vp - v0) / acc
        self.t2 = self.d2 / vp if vp > 0 else 0.0
        self.t3 = vp / acc

    @property
    def duration(self) -> float:
        return self.t1 + self.t2 + self.t3

    def at(self, tau: float) -> tuple[float, float, ElevatorPhase]:
        """Distance covered, speed and phase after ``tau`` seconds."""
        if tau <= self.t1:
            return self.v0 * tau + 0.5 * self.acc * tau * tau, self.v0 + self.acc * tau, ElevatorPhase.STARTING
        if tau <= self.t1 + self.t2:
            return self.d1 + self.vp * (tau - self.t1), self.vp, ElevatorPhase.MOVING
        u = min(tau - self.t1 - self.t2, self.t3)
        return (self.d1 + self.d2 + self.vp * u - 0.5 * self.dec * u * u,
                max(0.0, self.vp - self.dec * u), ElevatorPhase.STOPPING)


class Elevator:
    """One car in a shaft, configured by a contract ``Elevator`` record.

    ``elevator_id`` is the car's index (used by the GUI and the firmware wire
    format); ``name`` is its contract id such as ``"E1"``.
    """

    def __init__(self, elevator_id: int, spec: ElevatorConfig, policy: Optional[RoutingPolicy] = None) -> None:
        self.elevator_id = elevator_id
        self.spec = spec
        self.name = spec.id
        self.floors = spec.floors
        self.min_floor = spec.min_floor
        self.max_floor = spec.max_floor
        self.capacity = spec.max_persons
        self.policy: RoutingPolicy = policy or CollectivePolicy()

        self.position: float = float(spec.initial_floor)
        self.velocity: float = 0.0          # speed magnitude, floors/s
        self.direction: int = Direction.IDLE.value
        self.phase: ElevatorPhase = ElevatorPhase.IDLE
        self.timer: float = 0.0
        self.target: Optional[int] = None

        self.riders: list[Passenger] = []
        self.waiting: list[Passenger] = []
        self._plan: Optional[tuple[list[Passenger], list[Passenger], int]] = None
        self._dwell: float = 0.0            # boarding/alighting time of the current stop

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
        return self.phase in (ElevatorPhase.STARTING, ElevatorPhase.MOVING, ElevatorPhase.STOPPING)

    @property
    def current_floor(self) -> int:
        return int(round(self.position))

    @property
    def last_floor(self) -> int:
        """Last whole floor reached or passed (``ElevatorState.floor``)."""
        if self.direction > 0:
            return math.floor(self.position + 1e-6)
        if self.direction < 0:
            return math.ceil(self.position - 1e-6)
        return self.current_floor

    @property
    def route_position(self) -> float:
        """Position routing decisions are made from: the braking point while
        moving (a car cannot stop before it), the car itself otherwise."""
        if not self.is_moving or self.direction == 0:
            return self.position
        bp = dd_core.stop_distance(self.velocity, self.spec.acceleration_floors_per_s2)
        return self.position + self.direction * (bp - 2.0 * dd_core.EPS)

    def pending_count(self) -> int:
        return len(self.riders) + len(self.waiting)

    def boarding_of(self, p: Passenger) -> float:
        return p.boarding_s if p.boarding_s is not None else self.spec.boarding_time_s.mean

    def queued_stops(self) -> list[int]:
        """Distinct floors the car still has to visit (for display)."""
        floors = {p.request.dst for p in self.riders} | {p.request.src for p in self.waiting}
        floors |= {p.request.dst for p in self.waiting}
        return sorted(floors)

    @staticmethod
    def passenger_kg(p: Passenger) -> float:
        return p.weight_kg if p.weight_kg is not None else PASSENGER_KG_MEAN

    def free_kg(self, exclude: tuple = ()) -> float:
        """Rated load left with the current riders (minus ``exclude``) on board."""
        return self.spec.max_weight_kg - sum(self.passenger_kg(p) for p in self.riders if p not in exclude)

    def route_lists(self, free_kg: Optional[float] = None) -> tuple[list[list], list[list]]:
        """Riders ``[dst, rid]`` and waiting ``[src, dst, rid]`` for dd_core.

        Waiting passengers heavier than the rated load still free (``free_kg``,
        default: with the current riders) are left out, so the car neither
        detours for nor boards someone who would overload it
        (``max_weight_kg``).  They are served once riders have left.
        """
        if free_kg is None:
            free_kg = self.free_kg()
        riders = [[p.request.dst, p.rid] for p in self.riders]
        waiting = [[p.request.src, p.request.dst, p.rid] for p in self.waiting
                   if self.passenger_kg(p) <= free_kg + 1e-9]
        return riders, waiting

    def snapshot(self) -> dict:
        """Rich wire-format state (``dd_core`` / ESP32 firmware format)."""
        riders = [p.request.dst for p in self.riders]
        waiting = [[p.request.src, p.request.dst] for p in self.waiting]
        busy = 0.0
        s = self.spec
        ph = self.phase
        if ph == ElevatorPhase.DOORS_OPENING and self._plan is not None:
            # report the lists as they will be once the planned transfer happens
            alight, board, _ = self._plan
            riders = [p.request.dst for p in self.riders if p not in alight] + [p.request.dst for p in board]
            waiting = [[p.request.src, p.request.dst] for p in self.waiting if p not in board]
            busy = self.timer + sum(self.boarding_of(p) for p in alight + board) + s.door_close_s
        elif ph == ElevatorPhase.DOORS_OPEN:
            busy = self.timer + s.door_close_s
        elif ph == ElevatorPhase.DOORS_CLOSING:
            busy = self.timer
        return {
            "id": self.elevator_id,
            "pos": round(self.position, 9),
            "dir": self.direction,
            "moving": self.is_moving,
            "v": round(self.velocity, 9),
            "busy": round(busy, 9),
            "cap": self.capacity,
            "riders": riders,
            "waiting": waiting,
            "phys": s.physics(),
            # local-only fault flag (stripped by remote bridges before hitting the wire)
            "obstructed": self.door_obstructed,
        }

    def planned_queue(self) -> list[int]:
        """Ordered stop floors (``ElevatorState.queue``): first = next stop."""
        snap = self.snapshot()
        if hasattr(self.policy, "queue"):
            return self.policy.queue(self, snap)
        return []

    def contract_state(self, now: float) -> dict:
        """``ElevatorState`` message (Section 8) for this car at time ``now``."""
        return {"elevator_id": self.name, "time_s": round(max(0.0, now), 6), "floor": self.last_floor,
                "queue": self.planned_queue(), "persons": len(self.riders),
                "load_kg": self.weight_load_kg()}

    # ------------------------------------------------------------- sensors
    def current_speed(self) -> float:
        """Signed car speed in floors/s as an encoder would report it (+ = up)."""
        return round(self.direction * self.velocity, 3) if self.is_moving else 0.0

    def weight_load_kg(self) -> float:
        return round(sum(self.passenger_kg(p) for p in self.riders), 1)

    def sensors(self) -> dict:
        """One sample of every simulated cabin sensor plus derived alerts."""
        speed = self.current_speed()
        vmax = self.spec.max_speed_floors_per_s or 1.0
        doors_moving = self.phase in (ElevatorPhase.DOORS_OPENING, ElevatorPhase.DOORS_CLOSING)
        vib = VIB_IDLE + VIB_PER_SPEED * abs(speed) / vmax + (VIB_DOORS if doors_moving else 0.0)
        vib = max(0.0, vib + self._vib_rng.gauss(0.0, VIB_NOISE))
        kg = self.weight_load_kg()
        rated = self.spec.max_weight_kg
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
            "name": self.name,
            "pos": round(self.position, 3),
            "dir": self.direction,
            "phase": self.phase.value,
            "door": self.phase.door_state,
            "load": self.load,
            "capacity": self.capacity,
            "floors": list(self.floors),
            "target": self.target,
            "stops": self.queued_stops(),
            "riders": [p.request.dst for p in self.riders],
            "waiting": [[p.request.src, p.request.dst] for p in self.waiting],
            "floors_travelled": round(self.floors_travelled, 1),
            "stops_made": self.stops_made,
            "sensors": self.sensors(),
        }

    # ------------------------------------------------------------ commands
    def serves(self, *floors: int) -> bool:
        return all(f in self.floors for f in floors)

    def assign(self, passenger: Passenger) -> None:
        r = passenger.request
        if not self.serves(r.src, r.dst):
            raise ValueError(f"request {r.request_id}: elevator {self.name} does not stop at {r.src} and {r.dst}")
        passenger.elevator_id = self.elevator_id
        passenger.elevator_name = self.name
        if passenger.weight_kg is None:
            # a body heavier than the car's whole rating would never fit: cap it,
            # so every passenger can at least ride alone
            passenger.weight_kg = min(passenger_weight(passenger.rid), self.spec.max_weight_kg)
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
            if self.is_moving:
                remaining = self._move(remaining, t_here, sink)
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
        self.direction = d
        if abs(floor - self.position) <= _TOL:
            return self._arrive(t_here, sink)
        self.direction = 1 if floor > self.position else -1
        self.velocity = 0.0
        self.phase = ElevatorPhase.STARTING
        return True

    def _move(self, remaining: float, t_here: float, sink: Optional[EventSink]) -> float:
        nxt = self.policy.next_stop(self, moving=True)
        if nxt is not None:
            f = nxt[0]
            # only floors ahead of the braking point can still be served on this run
            if (f - self.route_position) * self.direction > -_TOL and (f - self.position) * self.direction > -_TOL:
                self.target = f
        if self.target is None:                       # defensive: should not happen
            self.target = self.current_floor
        dist = abs(self.target - self.position)
        s = self.spec
        prof = MotionProfile(dist, self.velocity, s.max_speed_floors_per_s, s.acceleration_floors_per_s2)
        if prof.duration <= remaining + _TOL:
            self.position = float(self.target)
            self.velocity = 0.0
            self.floors_travelled += dist
            remaining = max(0.0, remaining - prof.duration)
            self.phase = ElevatorPhase.IDLE
            self._arrive(t_here + prof.duration, sink)
            return remaining
        covered, v, phase = prof.at(remaining)
        self.position += self.direction * covered
        self.velocity = v
        self.phase = phase
        self.floors_travelled += covered
        return 0.0

    def _arrive(self, t_here: float, sink: Optional[EventSink]) -> bool:
        """Car is stationary at a floor: plan the service and open the doors
        (or go back to IDLE if there is nobody to serve here)."""
        floor = self.current_floor
        self.position = float(floor)
        self.velocity = 0.0
        alight, board, new_dir = self.policy.plan_service(self, floor)
        if not alight and not board:
            self.phase = ElevatorPhase.IDLE
            if self.direction != new_dir:
                self.direction = new_dir
                return True     # re-decide immediately with the new direction
            return False
        self._plan = (alight, board, new_dir)
        self.phase = ElevatorPhase.DOORS_OPENING
        self.timer = self.spec.door_open_s
        if self.timer <= _TOL:
            self._finish_phase(t_here, sink)
        return True

    def _finish_phase(self, t: float, sink: Optional[EventSink]) -> None:
        s = self.spec
        if self.phase == ElevatorPhase.DOORS_OPENING:
            self._transfer(t, sink)
            self.phase = ElevatorPhase.DOORS_OPEN
            self.timer = self._dwell
            if self.timer <= _TOL:
                self._finish_phase(t, sink)
        elif self.phase == ElevatorPhase.DOORS_OPEN:
            self.phase = ElevatorPhase.DOORS_CLOSING
            self.timer = s.door_close_s
            if self.timer <= _TOL:
                self._finish_phase(t, sink)
        elif self.phase == ElevatorPhase.DOORS_CLOSING:
            self.phase = ElevatorPhase.IDLE

    def _transfer(self, t_open: float, sink: Optional[EventSink]) -> None:
        """Doors are fully open: passengers leave and enter; events are
        stamped with the door-open time (CONTRACT.md Section 12)."""
        assert self._plan is not None
        floor = self.current_floor
        # re-plan now: a passenger assigned while the doors were opening boards too
        alight, board, new_dir = self.policy.plan_service(self, floor)
        self._plan = None
        for p in alight:
            self.riders.remove(p)
            p.dropoff_time = t_open
            if sink:
                sink(StopEvent(t_open, self.elevator_id, floor, StopAction.DROPOFF,
                               p.rid, round(p.wait_time or 0.0, 3), round(p.total_time or 0.0, 3)))
        for p in board:
            self.waiting.remove(p)
            self.riders.append(p)
            p.pickup_time = t_open
            if sink:
                sink(StopEvent(t_open, self.elevator_id, floor, StopAction.PICKUP,
                               p.rid, round(p.wait_time or 0.0, 3), None))
        if len(self.riders) > self.capacity:  # invariant - should never trigger
            raise RuntimeError(f"elevator {self.name} over capacity")
        if self.free_kg() < -1e-9:            # invariant - should never trigger
            raise RuntimeError(f"elevator {self.name} over its rated load")
        self.max_load_seen = max(self.max_load_seen, len(self.riders))
        self._dwell = sum(self.boarding_of(p) for p in alight + board)
        self.direction = new_dir
        self.stops_made += 1

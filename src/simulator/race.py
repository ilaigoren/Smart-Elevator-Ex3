"""Three-way elevator race: FCFS vs SCAN vs DD on one request list, one clock.

The three :class:`Simulator` instances advance in lock-step (same ``dt``, same
calls at the same instants), so every recorded frame compares the algorithms
at the *same* simulated moment.  Frames are compact so a whole race can be
shipped to the browser and replayed / scrubbed client-side.

Frame layout (one per ``frame_dt`` seconds)::

    {"t": 12.5,
     "s": [                      # one entry per algorithm, in RACE_ORDER
       {"c": [[pos, door, dir, [rider targets...]], ...],   # per car
        "w": [[floor, target, car], ...],                    # waiting passengers
        "e": [[kind, car, floor, target, t], ...],           # events since the previous frame
        "k": [delivered, avg_wait, stops, avg_total]}        # live KPIs
     ]}

``door`` is 0 (closed) .. 1 (fully open); 0.5 while the doors move.
``e`` lists the passengers that boarded (``kind`` 0, PICKUP) or left (``kind``
1, DROPOFF) since the previous frame, at the exact door-open time ``t``, so
the 3D view animates real events instead of inferring them from list diffs.
A passenger assigned *and* picked up between two frames never appears in
``w`` but still has its PICKUP event here.
"""
from __future__ import annotations

import statistics
from typing import Optional, Sequence

from ..core.config import SimConfig
from ..core.models import CallRequest, ElevatorPhase
from .engine import Simulator

RACE_ORDER = ("FCFS", "SCAN", "DD")
RACE_LABELS = {
    "FCFS": "First Come, First Served",
    "SCAN": "One-Way Sweep",
    "DD": "Same Destination Together",
}
_DOOR = {
    ElevatorPhase.DOORS_OPENING: 0.5,
    ElevatorPhase.DOORS_OPEN: 1.0,
    ElevatorPhase.DOORS_CLOSING: 0.5,
}
#: hard cap so a pathological configuration cannot build an unbounded payload
MAX_FRAMES = 12000


def _frame(sim: Simulator, cursor: Optional[list] = None) -> dict:
    """Snapshot of one simulator; ``cursor`` (a one-item list) tracks how many
    stop events were already emitted, so each event is sent exactly once."""
    events = []
    if cursor is not None:
        stop_events = sim.metrics.stop_events
        for ev in stop_events[cursor[0]:]:
            p = sim.metrics.passengers[ev.request_id]
            events.append([0 if ev.action.value == "PICKUP" else 1, ev.elevator_id, ev.floor,
                           p.request.dst, round(ev.timestamp, 3)])
        cursor[0] = len(stop_events)
    cars = []
    waiting = []
    stops = 0
    for e in sim.building:
        cars.append([round(e.position, 3), _DOOR.get(e.phase, 0.0), e.direction,
                     [p.request.dst for p in e.riders]])
        waiting += [[p.request.src, p.request.dst, e.elevator_id] for p in e.waiting]
        stops += e.stops_made
    ps = sim.metrics.passengers.values()
    waits = [p.wait_time for p in ps if p.wait_time is not None]
    totals = [p.total_time for p in ps if p.total_time is not None]
    return {
        "c": cars,
        "w": waiting,
        "e": events,
        "k": [len(totals),
              round(statistics.fmean(waits), 2) if waits else 0.0,
              stops,
              round(statistics.fmean(totals), 2) if totals else 0.0],
    }


def run_race(cfg: SimConfig, requests: Sequence[CallRequest], frame_dt: float = 0.5,
             algorithms: Sequence[str] = RACE_ORDER, duration_sec: Optional[float] = None) -> dict:
    """Run every algorithm on ``requests`` in lock-step and record frames.

    A car group has *finished* once the arrival window (``duration_sec``,
    default: the last call's time) is over and every passenger is delivered.
    """
    reqs = list(requests)
    horizon = duration_sec if duration_sec else max((r.time_s for r in reqs), default=0.0) + cfg.simulation.time_step_sec
    sims = [Simulator(cfg.with_overrides(simulation={"algorithm": a, "allocation_mode": "LOCAL",
                                                     "duration_sec": horizon}), reqs)
            for a in algorithms]
    dt = sims[0].dt
    steps_per_frame = max(1, int(round(frame_dt / dt)))
    frame_dt = steps_per_frame * dt
    finish: dict[str, float | None] = {a: None for a in algorithms}
    cursors = [[0] for _ in sims]
    frames = [{"t": 0.0, "s": [_frame(s, c) for s, c in zip(sims, cursors)]}]
    while len(frames) < MAX_FRAMES:
        for _ in range(steps_per_frame):
            for a, s in zip(algorithms, sims):
                if finish[a] is None:
                    s.step()
                    if s.finished():
                        finish[a] = round(s.now, 2)
        t = round(len(frames) * frame_dt, 3)      # shared race clock
        frames.append({"t": t, "s": [_frame(s, c) for s, c in zip(sims, cursors)]})
        if all(v is not None for v in finish.values()):
            break
    b = cfg.building
    return {
        "algorithms": list(algorithms),
        "labels": {a: RACE_LABELS.get(a, a) for a in algorithms},
        "building": b.name,
        "floors": [b.min_floor, b.max_floor],
        "lobby": b.lobby_floor,
        "cars": b.num_elevators,
        "car_names": [e.id for e in b.elevators],
        "car_floors": [list(e.floors) for e in b.elevators],
        "capacity": max(e.max_persons for e in b.elevators),
        "capacities": [e.max_persons for e in b.elevators],
        "requests": len(reqs),
        "duration": horizon,
        "frame_dt": frame_dt,
        "frames": frames,
        "finish_time": finish,
        "truncated": len(frames) >= MAX_FRAMES,
        "summary": [s.result().summary for s in sims],
    }

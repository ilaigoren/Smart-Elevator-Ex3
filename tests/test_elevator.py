"""Unit tests for the Elevator state machine / physics."""
import pytest

from src.core.config import ElevatorSpec
from src.core.elevator import Elevator
from src.core.models import CallRequest, ElevatorPhase, Passenger, StopAction
from src.core.routing import CollectivePolicy, SequentialPolicy

SPEC = ElevatorSpec(capacity=4, speed_floors_per_sec=1.0, door_open_time=2.0, door_close_time=2.0,
                    passenger_transfer_time=1.0, accel_decel_delay=2.0)
DT = 0.05


def run(e: Elevator, seconds: float, t0: float = 0.0, events=None):
    t = t0
    for _ in range(int(round(seconds / DT))):
        e.step(t, DT, events.append if events is not None else None)
        t = round(t + DT, 9)
    return t


def pax(rid, src, target, t=0.0):
    return Passenger(CallRequest(rid, t, src, target))


def test_idle_elevator_stays_put():
    e = Elevator(0, SPEC, 0, 9)
    run(e, 5)
    assert e.position == 0 and e.phase == ElevatorPhase.IDLE and e.floors_travelled == 0


def test_single_trip_matches_analytic_timing():
    e = Elevator(0, SPEC, 0, 9)
    p = pax(0, 5, 2)
    e.assign(p)
    ev = []
    run(e, 40, events=ev)
    # go up 5: 2+5=7, open->9, board->10, close->12, down 3: 12+2+3=17, open->19, alight->20
    assert p.pickup_time == pytest.approx(10.0, abs=DT)
    assert p.dropoff_time == pytest.approx(20.0, abs=DT)
    assert [x.action for x in ev] == [StopAction.PICKUP, StopAction.DROPOFF]
    assert e.position == 2 and e.phase == ElevatorPhase.IDLE and e.floors_travelled == pytest.approx(8)


def test_pickup_at_current_floor_needs_no_travel():
    e = Elevator(0, SPEC, 0, 9, start_floor=3)
    p = pax(0, 3, 4)
    e.assign(p)
    run(e, 20)
    assert p.pickup_time == pytest.approx(3.0, abs=DT)   # open 2 + transfer 1


def test_capacity_is_never_exceeded():
    e = Elevator(0, SPEC, 0, 9)
    ps = [pax(i, 0, 9) for i in range(7)]
    for p in ps:
        e.assign(p)
    max_load = 0
    t = 0.0
    for _ in range(int(200 / DT)):
        e.step(t, DT)
        max_load = max(max_load, e.load)
        t += DT
    assert max_load == SPEC.capacity
    assert all(p.dropoff_time is not None for p in ps)


def test_boundary_floors():
    e = Elevator(0, SPEC, -2, 5, start_floor=0)
    a, b = pax(0, -2, 5), pax(1, 5, -2)
    e.assign(a)
    e.assign(b)
    run(e, 120)
    assert a.dropoff_time and b.dropoff_time
    assert -2 <= e.position <= 5


def test_assign_rejects_out_of_building():
    e = Elevator(0, SPEC, 0, 9)
    with pytest.raises(ValueError):
        e.assign(pax(0, 0, 12))


def test_snapshot_during_door_opening_reflects_planned_transfer():
    e = Elevator(0, SPEC, 0, 9)
    e.assign(pax(0, 0, 6))
    e.step(0.0, DT)                      # plans the pickup, doors opening
    assert e.phase == ElevatorPhase.DOORS_OPENING
    s = e.snapshot()
    assert s["riders"] == [6] and s["waiting"] == [] and s["busy"] > 0


def test_sequential_policy_serves_one_at_a_time():
    e = Elevator(0, SPEC, 0, 9, policy=SequentialPolicy())
    a, b = pax(0, 0, 5), pax(1, 0, 5)
    e.assign(a)
    e.assign(b)
    run(e, 80)
    assert b.pickup_time > a.dropoff_time       # no ride sharing under FCFS


def test_collective_policy_shares_rides():
    e = Elevator(0, SPEC, 0, 9, policy=CollectivePolicy())
    a, b = pax(0, 0, 5), pax(1, 0, 5)
    e.assign(a)
    e.assign(b)
    run(e, 40)
    assert a.dropoff_time == b.dropoff_time
    assert e.stops_made == 2


def test_direction_consistency_no_wrong_way_boarding():
    """A DOWN passenger must not board while the car still has UP work."""
    e = Elevator(0, SPEC, 0, 9)
    up, down = pax(0, 2, 8), pax(1, 4, 0)
    e.assign(up)
    e.assign(down)
    run(e, 120)
    assert down.pickup_time > up.dropoff_time

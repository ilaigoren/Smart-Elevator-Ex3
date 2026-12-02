"""Elevator state machine + CONTRACT.md Section 7 kinematics."""
import pytest

from src.core.config import SimulationConfig
from src.core.contract import validate
from src.core.elevator import Elevator, MotionProfile
from src.core.models import CallRequest, ElevatorPhase, Passenger, StopAction
from src.core.routing import CollectivePolicy, SequentialPolicy
from tests.conftest import elevator_json

DT = 0.05


def spec(floors=None, initial_floor=0, building=(-3, 12), **over):
    e = elevator_json("E1", floors=floors, initial_floor=initial_floor, **over)
    cfg = SimulationConfig.from_dict({"seed": 1, "building": {
        "name": "t", "floors": {"min": building[0], "max": building[1]}, "elevators": [e]}})
    return cfg.elevators[0]


SPEC = spec(max_persons=4)


def run(e: Elevator, seconds: float, t0: float = 0.0, events=None, dt: float = DT):
    t = t0
    for _ in range(int(round(seconds / dt))):
        e.step(t, dt, events.append if events is not None else None)
        t = round(t + dt, 9)
    return t


def pax(n, src, dst, t=0.0, boarding=None):
    p = Passenger(CallRequest(f"R{n}", t, src, dst))
    p.boarding_s = boarding
    return p


def test_idle_elevator_stays_put():
    e = Elevator(0, SPEC)
    run(e, 5)
    assert e.position == 0 and e.phase == ElevatorPhase.IDLE and e.floors_travelled == 0
    assert e.name == "E1" and e.capacity == 4


def test_starts_at_initial_floor():
    assert Elevator(0, spec(floors={"min": -3, "max": 5}, initial_floor=-2)).position == -2


def test_single_trip_matches_analytic_timing():
    e = Elevator(0, SPEC)
    p = pax(1, 5, 2)
    e.assign(p)
    ev = []
    run(e, 40, events=ev)
    # up 5 floors: 5/1 + 1/1 = 6 s; doors open at 8 (PICKUP); board 1 + close 2 -> 11;
    # down 3 floors: 4 s -> 15; doors open at 17 (DROPOFF)
    assert p.pickup_time == pytest.approx(8.0, abs=1e-6)
    assert p.dropoff_time == pytest.approx(17.0, abs=1e-6)
    assert [x.action for x in ev] == [StopAction.PICKUP, StopAction.DROPOFF]
    assert e.position == 2 and e.phase == ElevatorPhase.IDLE and e.floors_travelled == pytest.approx(8)


@pytest.mark.parametrize("dt", [0.01, 0.05, 0.37, 1.0])
def test_event_times_do_not_depend_on_time_step(dt):
    e = Elevator(0, SPEC)
    p = pax(1, 3, 9)
    e.assign(p)
    run(e, 60, dt=dt)
    # 3 floors in 4 s, doors 2 -> PICKUP 6; board 1 + close 2, 6 floors in 7 s, doors 2 -> 18
    assert p.pickup_time == pytest.approx(6.0, abs=1e-6)
    assert p.dropoff_time == pytest.approx(18.0, abs=1e-6)


def test_trapezoidal_speed_profile():
    slow = spec(acceleration_floors_per_s2=0.5, max_speed_floors_per_s=1.0)
    e = Elevator(0, slow)
    e.assign(pax(1, 0, 9))
    samples = []
    t = 0.0
    while t < 40:
        e.step(t, DT)
        t = round(t + DT, 9)
        if e.is_moving:
            samples.append((t, e.velocity, e.phase))
    t0 = samples[0][0] - DT                       # departure (after the door cycle)
    speeds = [v for _, v, _ in samples]
    assert max(speeds) == pytest.approx(1.0)
    assert all(v <= 1.0 + 1e-9 for v in speeds)
    # 1 s after departure the car is accelerating at 0.5 floors/s^2
    v1 = next(v for tt, v, ph in samples if tt >= t0 + 1.0 - 1e-9)
    assert v1 == pytest.approx(0.5, abs=1e-6)
    assert {ph for _, _, ph in samples} == {ElevatorPhase.STARTING, ElevatorPhase.MOVING, ElevatorPhase.STOPPING}


def test_short_trip_never_reaches_max_speed():
    prof = MotionProfile(1.0, 0.0, 2.0, 1.0)
    assert prof.t2 == 0 and prof.vp == pytest.approx(1.0) and prof.duration == pytest.approx(2.0)
    covered, v, phase = prof.at(1.0)
    assert covered == pytest.approx(0.5) and v == pytest.approx(1.0) and phase == ElevatorPhase.STARTING
    assert prof.at(prof.duration)[0] == pytest.approx(1.0)


def test_pickup_at_current_floor_needs_no_travel():
    e = Elevator(0, spec(initial_floor=3))
    p = pax(1, 3, 4)
    e.assign(p)
    run(e, 20)
    assert p.pickup_time == pytest.approx(2.0, abs=1e-6)        # doors open


def test_per_passenger_boarding_time_drives_the_dwell():
    e = Elevator(0, SPEC)
    p = pax(1, 0, 3, boarding=4.0)
    e.assign(p)
    run(e, 30)
    # open 2 (PICKUP) + board 4 + close 2 -> depart at 8, 3 floors in 4 s, open 2 -> 14
    assert p.pickup_time == pytest.approx(2.0) and p.dropoff_time == pytest.approx(14.0)


def test_passenger_assigned_while_doors_open_boards_same_cycle():
    e = Elevator(0, SPEC)
    a = pax(1, 0, 5)
    e.assign(a)
    e.step(0.0, 1.0)                                  # doors half open
    assert e.phase == ElevatorPhase.DOORS_OPENING
    b = pax(2, 0, 7, t=1.0)
    e.assign(b)
    run(e, 30, t0=1.0)
    assert a.pickup_time == b.pickup_time == pytest.approx(2.0)


def test_capacity_is_never_exceeded():
    e = Elevator(0, SPEC)
    ps = [pax(i, 0, 9) for i in range(7)]
    for p in ps:
        e.assign(p)
    max_load = 0
    t = 0.0
    for _ in range(int(200 / DT)):
        e.step(t, DT)
        max_load = max(max_load, e.load)
        t += DT
    assert max_load == SPEC.max_persons
    assert all(p.dropoff_time is not None for p in ps)


def test_negative_floors():
    e = Elevator(0, spec(floors={"min": -3, "max": 5}))
    a, b = pax(1, -3, 5), pax(2, 5, -2)
    e.assign(a)
    e.assign(b)
    run(e, 120)
    assert a.dropoff_time and b.dropoff_time
    assert -3 <= e.position <= 5


def test_express_car_passes_skipped_floors_without_stopping():
    e = Elevator(0, spec(floors=[0, 5, 9]))
    ev = []
    p = pax(1, 0, 9)
    e.assign(p)
    run(e, 40, events=ev)
    assert e.stops_made == 2 and [x.floor for x in ev] == [0, 9]
    assert p.dropoff_time == pytest.approx(2 + 1 + 2 + 10 + 2)


def test_assign_rejects_floors_the_car_does_not_serve():
    e = Elevator(0, spec(floors=[0, 5, 9]))
    with pytest.raises(ValueError, match="does not stop"):
        e.assign(pax(1, 0, 4))


def test_snapshot_during_door_opening_reflects_planned_transfer():
    e = Elevator(0, SPEC)
    e.assign(pax(1, 0, 6))
    e.step(0.0, DT)                      # plans the pickup, doors opening
    assert e.phase == ElevatorPhase.DOORS_OPENING
    s = e.snapshot()
    assert s["riders"] == [6] and s["waiting"] == [] and s["busy"] > 0
    assert s["phys"]["vmax"] == 1.0 and s["cap"] == 4


def test_contract_state_is_schema_valid_with_ordered_queue():
    e = Elevator(0, spec(max_persons=8))
    e.assign(pax(1, 2, 8))
    e.assign(pax(2, 4, 6))
    st = e.contract_state(0.0)
    validate(st, "ElevatorState")
    assert st["elevator_id"] == "E1" and st["floor"] == 0 and st["queue"] == [2, 4, 6, 8]
    t = 0.0
    while e.position < 2.5:                         # moving up between floors 2 and 3
        e.step(t, DT)
        t += DT
    st = e.contract_state(t)
    assert st["floor"] == 2 and st["persons"] == 1 and st["queue"][0] == 4


def test_sequential_policy_serves_one_at_a_time():
    e = Elevator(0, SPEC, policy=SequentialPolicy())
    a, b = pax(1, 0, 5), pax(2, 0, 5)
    e.assign(a)
    e.assign(b)
    assert e.contract_state(0)["queue"] == [5, 0, 5]
    run(e, 80)
    assert b.pickup_time > a.dropoff_time       # no ride sharing under FCFS


def test_collective_policy_shares_rides():
    e = Elevator(0, SPEC, policy=CollectivePolicy())
    a, b = pax(1, 0, 5), pax(2, 0, 5)
    e.assign(a)
    e.assign(b)
    run(e, 40)
    assert a.dropoff_time == b.dropoff_time
    assert e.stops_made == 2


def test_direction_consistency_no_wrong_way_boarding():
    """A DOWN passenger must not board while the car still has UP work."""
    e = Elevator(0, SPEC)
    up, down = pax(1, 2, 8), pax(2, 4, 0)
    e.assign(up)
    e.assign(down)
    run(e, 120)
    assert down.pickup_time > up.dropoff_time

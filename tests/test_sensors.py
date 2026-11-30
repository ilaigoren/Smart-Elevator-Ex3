"""Cabin sensor telemetry and door-obstruction fault handling."""
import pytest

from src.core.allocator import OBSTRUCTED_PENALTY, DestinationDispatchAllocator, FCFSAllocator, ScanAllocator
from src.core.config import ElevatorSpec
from src.core.elevator import PASSENGER_KG_RANGE, Elevator, passenger_weight
from src.core.esp32_bridge import healthy_states
from src.core.models import CallRequest, ElevatorPhase, Passenger
from src.simulator.engine import Simulator
from tests.conftest import PARAMS, car, reqs

SPEC = ElevatorSpec(capacity=8)
DT = 0.05
SENSOR_KEYS = {"current_speed", "position", "weight_load_kg", "rated_load_kg", "vibration_level",
               "door_obstructed", "alerts"}


def pax(rid, src, dst, t=0.0):
    return Passenger(CallRequest(rid, t, src, dst))


def run(e, seconds, t0=0.0):
    t = t0
    for _ in range(int(round(seconds / DT))):
        e.step(t, DT)
        t += DT
    return t


def run_until(e, pred, limit=60.0, t0=0.0):
    t = t0
    while t < t0 + limit:
        if pred():
            return t
        e.step(t, DT)
        t += DT
    raise AssertionError("condition not reached")


# ------------------------------------------------------------------ sensors
def test_sensor_payload_shape_and_idle_values():
    e = Elevator(0, SPEC, 0, 9)
    s = e.sensors()
    assert set(s) == SENSOR_KEYS
    assert s["current_speed"] == 0.0 and s["position"] == 0.0
    assert s["weight_load_kg"] == 0.0 and s["rated_load_kg"] == 8 * 75.0
    assert s["door_obstructed"] is False and s["alerts"] == []
    assert 0.0 <= s["vibration_level"] < 0.1
    assert "sensors" in e.view()


def test_speed_ramps_up_cruises_and_is_signed():
    e = Elevator(0, SPEC, 0, 9, start_floor=9)
    e.assign(pax(0, 9, 0))
    run_until(e, lambda: e.phase == ElevatorPhase.STARTING)
    run(e, 0.5)                                   # half-way through the 1 s start ramp
    assert -SPEC.speed_floors_per_sec < e.current_speed() < 0
    run_until(e, lambda: e.phase == ElevatorPhase.MOVING)
    e.step(0.0, DT)
    assert e.current_speed() == pytest.approx(-SPEC.speed_floors_per_sec)
    assert e.sensors()["vibration_level"] > 0.08        # running car vibrates more than a parked one


def test_weight_follows_riders_with_variance():
    e = Elevator(0, SPEC, 0, 9)
    for i in range(4):
        e.assign(pax(i, 0, 5))
    run_until(e, lambda: e.load == 4)
    expected = sum(passenger_weight(i) for i in range(4))
    assert e.sensors()["weight_load_kg"] == pytest.approx(expected, abs=0.1)
    weights = [passenger_weight(i) for i in range(50)]
    assert len(set(weights)) > 40                        # not a constant 75 kg
    assert all(PASSENGER_KG_RANGE[0] <= w <= PASSENGER_KG_RANGE[1] for w in weights)
    assert passenger_weight(3) == passenger_weight(3)    # reproducible
    run(e, 30)
    assert e.sensors()["weight_load_kg"] == 0.0


# ------------------------------------------------------------- obstruction
def test_obstruction_holds_doors_and_clearing_resumes():
    e = Elevator(0, SPEC, 0, 9)
    p = pax(0, 0, 5)
    e.assign(p)
    e.set_door_obstructed(True)
    run(e, 30)
    assert p.pickup_time is not None and p.dropoff_time is None     # boarded, but car never left
    assert e.phase == ElevatorPhase.DOORS_OPEN and e.position == 0.0
    assert e.obstructed_time > 20
    s = e.sensors()
    assert s["door_obstructed"] is True and "DOOR_OBSTRUCTED" in s["alerts"]
    e.set_door_obstructed(False)
    run(e, 30, t0=30)
    assert p.dropoff_time is not None


def test_obstruction_reverses_closing_doors():
    e = Elevator(0, SPEC, 0, 9)
    e.assign(pax(0, 0, 5))
    run_until(e, lambda: e.phase == ElevatorPhase.DOORS_CLOSING)
    e.set_door_obstructed(True)
    e.step(0.0, DT)
    assert e.phase == ElevatorPhase.DOORS_OPEN and e.door_obstructed


def test_moving_car_is_not_stopped_mid_shaft():
    e = Elevator(0, SPEC, 0, 9)
    e.assign(pax(0, 0, 8))
    run_until(e, lambda: e.phase == ElevatorPhase.MOVING)
    e.set_door_obstructed(True)
    run(e, 40)
    assert e.current_floor == 8 and e.phase == ElevatorPhase.DOORS_OPEN


# ---------------------------------------------------------- allocation side
@pytest.mark.parametrize("cls", [DestinationDispatchAllocator, ScanAllocator, FCFSAllocator])
def test_allocators_avoid_obstructed_car(cls):
    a = cls(PARAMS, 0, 9)
    states = [car(id=0, pos=0), car(id=1, pos=9)]
    r = CallRequest(0, 0.0, 0, 5)
    assert a.select(r, states) == 0                     # car 0 is the natural choice
    states[0]["obstructed"] = True
    assert a.select(r, states) == 1
    assert a.last_costs[0] >= OBSTRUCTED_PENALTY


def test_all_cars_obstructed_still_allocates():
    a = DestinationDispatchAllocator(PARAMS, 0, 9)
    states = [dict(car(id=0, pos=0), obstructed=True), dict(car(id=1, pos=9), obstructed=True)]
    assert a.select(CallRequest(0, 0.0, 0, 5), states) == 0


def test_remote_bridge_wire_states_exclude_faults():
    states = [dict(car(id=0), obstructed=True), dict(car(id=1), obstructed=False)]
    wire = healthy_states(states)
    assert [s["id"] for s in wire] == [1] and "obstructed" not in wire[0]
    every = healthy_states([dict(car(id=0), obstructed=True)])
    assert [s["id"] for s in every] == [0]


def test_simulator_routes_calls_away_from_obstructed_car(cfg):
    sim = Simulator(cfg, reqs(*[(t, 0, 5 + t % 4) for t in range(1, 30, 2)]))
    sim.set_door_obstruction(0, True)
    assert sim.building.snapshots()[0]["obstructed"] is True
    res = sim.run()
    assert all(p.elevator_id != 0 for p in res.metrics.passengers.values())
    assert res.summary["completed"] == res.summary["requests"]
    assert res.summary["obstructed_time"] > 0
    with pytest.raises(ValueError):
        sim.set_door_obstruction(99, True)

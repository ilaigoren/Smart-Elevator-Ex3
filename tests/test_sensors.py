"""Cabin sensor telemetry and door-obstruction fault handling."""
import pytest

from src.core.allocator import OBSTRUCTED_PENALTY, DestinationDispatchAllocator, FCFSAllocator, ScanAllocator
from src.core.config import SimulationConfig
from src.core.elevator import PASSENGER_KG_RANGE, Elevator, passenger_weight
from src.core.esp32_bridge import healthy_states
from src.core.models import CallRequest, ElevatorPhase, Passenger
from src.simulator.engine import Simulator, reference_bridge
from tests.conftest import car, reqs, small_contract

SMALL = SimulationConfig.from_dict(small_contract(acceleration_floors_per_s2=0.5))
SPEC = SMALL.elevators[0]
DT = 0.05
SENSOR_KEYS = {"current_speed", "position", "weight_load_kg", "rated_load_kg", "vibration_level",
               "door_obstructed", "alerts"}


def pax(n, src, dst, t=0.0):
    return Passenger(CallRequest(f"R{n}", t, src, dst))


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
    e = Elevator(0, SPEC)
    s = e.sensors()
    assert set(s) == SENSOR_KEYS
    assert s["current_speed"] == 0.0 and s["position"] == 0.0
    assert s["weight_load_kg"] == 0.0 and s["rated_load_kg"] == SPEC.max_weight_kg
    assert s["door_obstructed"] is False and s["alerts"] == []
    assert 0.0 <= s["vibration_level"] < 0.1
    assert "sensors" in e.view()


def test_speed_ramps_up_cruises_and_is_signed():
    e = Elevator(0, SPEC)
    e.assign(pax(0, 0, 9))
    run_until(e, lambda: e.phase == ElevatorPhase.DOORS_CLOSING)
    run_until(e, lambda: e.phase == ElevatorPhase.STARTING)
    run(e, 1.0)                                   # 1 s into the 2 s ramp at 0.5 floors/s^2
    assert e.current_speed() == pytest.approx(0.5, abs=DT * 0.5 + 1e-9)
    run_until(e, lambda: e.phase == ElevatorPhase.MOVING)
    e.step(0.0, DT)
    assert e.current_speed() == pytest.approx(SPEC.max_speed_floors_per_s)
    down = Elevator(1, SMALL.elevators[1])
    down.position = 9.0
    down.assign(pax(1, 9, 0))
    run_until(down, lambda: down.phase == ElevatorPhase.MOVING)
    assert down.current_speed() < 0                                     # signed: + is up
    assert e.sensors()["vibration_level"] > 0.08        # running car vibrates more than a parked one


def test_weight_follows_riders_with_variance():
    e = Elevator(0, SPEC)
    for i in range(4):
        e.assign(pax(i, 0, 5))
    run_until(e, lambda: e.load == 4)
    expected = sum(passenger_weight(f"R{i}") for i in range(4))
    assert e.sensors()["weight_load_kg"] == pytest.approx(expected, abs=0.1)
    weights = [passenger_weight(f"R{i}") for i in range(50)]
    assert len(set(weights)) > 40                        # not a constant 75 kg
    assert all(PASSENGER_KG_RANGE[0] <= w <= PASSENGER_KG_RANGE[1] for w in weights)
    assert passenger_weight("R3") == passenger_weight("R3")    # reproducible
    run(e, 30)
    assert e.sensors()["weight_load_kg"] == 0.0


# ------------------------------------------------------------- obstruction
def test_obstruction_holds_doors_and_clearing_resumes():
    e = Elevator(0, SPEC)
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
    e = Elevator(0, SPEC)
    e.assign(pax(0, 0, 5))
    run_until(e, lambda: e.phase == ElevatorPhase.DOORS_CLOSING)
    e.set_door_obstructed(True)
    e.step(0.0, DT)
    assert e.phase == ElevatorPhase.DOORS_OPEN and e.door_obstructed


def test_moving_car_is_not_stopped_mid_shaft():
    e = Elevator(0, SPEC)
    e.assign(pax(0, 0, 8))
    run_until(e, lambda: e.phase == ElevatorPhase.MOVING)
    e.set_door_obstructed(True)
    run(e, 40)
    assert e.current_floor == 8 and e.phase == ElevatorPhase.DOORS_OPEN


# ---------------------------------------------------------- allocation side
@pytest.mark.parametrize("cls", [DestinationDispatchAllocator, ScanAllocator, FCFSAllocator])
def test_allocators_avoid_obstructed_car(cls):
    a = cls(SMALL)
    states = [car(id=0, pos=0), car(id=1, pos=9)]
    r = CallRequest("R1", 0.0, 0, 5)
    assert a.select(r, states) == 0                     # car 0 is the natural choice
    states[0]["obstructed"] = True
    assert a.select(r, states) == 1
    assert a.last_costs[0] >= OBSTRUCTED_PENALTY


def test_all_cars_obstructed_still_allocates():
    a = DestinationDispatchAllocator(SMALL)
    states = [dict(car(id=0, pos=0), obstructed=True), dict(car(id=1, pos=9), obstructed=True)]
    assert a.select(CallRequest("R1", 0.0, 0, 5), states) == 0


def test_remote_bridge_wire_states_exclude_faults():
    states = [dict(car(id=0), obstructed=True), dict(car(id=1), obstructed=False)]
    wire = healthy_states(states)
    assert [s["id"] for s in wire] == [1] and "obstructed" not in wire[0]
    every = healthy_states([dict(car(id=0), obstructed=True)])
    assert [s["id"] for s in every] == [0]


def test_reference_path_routes_calls_away_from_obstructed_car(cfg):
    """With exact simulator snapshots (ESP32 reference path) the fault flag is visible."""
    sim = Simulator(cfg, reqs(*[(t, 0, 5 + t % 4) for t in range(1, 30, 2)]), bridge=reference_bridge(cfg))
    sim.set_door_obstruction(0, True)
    assert sim.building.snapshots()[0]["obstructed"] is True
    res = sim.run()
    assert all(p.elevator_id != 0 for p in res.metrics.passengers.values())
    assert res.summary["completed"] == res.summary["requests"]
    assert res.summary["obstructed_time"] > 0
    with pytest.raises(ValueError):
        sim.set_door_obstruction(99, True)


def test_contract_algorithm_detects_the_stall_and_avoids_the_car(cfg):
    """ElevatorState has no fault field: the standalone algorithm infers the
    fault from a car whose floor and queue stop changing."""
    calls = [(t, 0, 5 + t % 4) for t in range(1, 150, 3)]
    sim = Simulator(cfg, reqs(*calls))
    sim.set_door_obstruction(0, True)
    while sim.now < 150:
        sim.step()
    late = [p for p in sim.metrics.passengers.values() if p.request.time_s > 60]
    assert late and all(p.elevator_name != "E1" for p in late)
    sim.set_door_obstruction(0, False)                              # repaired: everybody is delivered
    res = sim.run()
    assert res.summary["completed"] == len(calls)

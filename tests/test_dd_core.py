"""Unit tests for the portable DD core: routing rule, service rule, cost model."""
import pytest

from src.core import dd_core as dd
from tests.conftest import car


# ------------------------------------------------------------- next_stop
def test_no_work_returns_none():
    assert dd.next_stop(3.0, 0, False, [], [], 0, 8) is None


def test_idle_car_serves_its_own_floor_first():
    assert dd.next_stop(4.0, 0, False, [], [[4, 9, 0], [7, 2, 1]], 0, 8) == (4, 0)


def test_idle_car_heads_to_nearest_stop():
    assert dd.next_stop(5.0, 0, False, [], [[9, 2, 0], [3, 8, 1]], 0, 8) == (3, -1)


def test_up_car_skips_opposite_direction_pickup_on_the_way():
    # car at 2 going up with a rider to 9; pickup at 5 wants DOWN, pickup at 7 wants UP
    nxt = dd.next_stop(2.0, 1, False, [[9, 0]], [[5, 0, 1], [7, 9, 2]], 1, 8)
    assert nxt == (7, 1)


def test_turnaround_goes_to_farthest_opposite_pickup():
    nxt = dd.next_stop(0.0, 1, False, [], [[4, 0, 0], [8, 1, 1]], 0, 8)
    assert nxt == (8, 1)


def test_full_car_ignores_pickups():
    riders = [[9, i] for i in range(4)]
    nxt = dd.next_stop(2.0, 1, False, riders, [[3, 8, 9]], 4, 4)
    assert nxt == (9, 1)


def test_moving_car_never_stops_at_current_position():
    nxt = dd.next_stop(5.0, 1, True, [[8, 0]], [[5, 9, 1]], 1, 8)
    assert nxt == (8, 1)


def test_reverses_when_nothing_ahead():
    nxt = dd.next_stop(6.0, 1, False, [], [[2, 0, 0]], 0, 8)
    assert nxt == (2, -1)


# ---------------------------------------------------------- service_stop
def test_service_alights_and_boards_same_direction_only():
    alight, board, nd = dd.service_stop(5, 1, [[5, 0], [9, 1]], [[5, 8, 2], [5, 1, 3]], 2, 8)
    assert alight == [0] and board == [2] and nd == 1


def test_service_respects_capacity_in_assignment_order():
    waiting = [[0, 5, 10], [0, 6, 11], [0, 7, 12]]
    _, board, nd = dd.service_stop(0, 0, [], waiting, 0, 2)
    assert board == [10, 11] and nd == 1


def test_empty_car_with_work_ahead_keeps_direction():
    # car came up to 4 to drop someone; a DOWN passenger waits at 4 but an UP
    # passenger waits at 8 -> keep going up, the DOWN passenger is served later
    alight, board, nd = dd.service_stop(4, 1, [[4, 0]], [[4, 0, 1], [8, 9, 2]], 1, 8)
    assert alight == [0] and board == [] and nd == 1


def test_empty_car_reverses_at_turnaround():
    _, board, nd = dd.service_stop(8, 1, [], [[8, 1, 0]], 0, 8)
    assert board == [0] and nd == -1


def test_last_passenger_leaves_car_idle():
    assert dd.service_stop(3, -1, [[3, 0]], [], 1, 8) == ([0], [], 0)


# ------------------------------------------------------------- kinematics
@pytest.mark.parametrize("dist,v0,vmax,acc,expected", [
    (10, 0, 1.0, 0.5, 10 / 1.0 + 1.0 / 0.5),         # trapezoid: d/v + v/a
    (1, 0, 1.0, 0.5, 2 * (1 / 0.5) ** 0.5),          # triangle: never reaches vmax
    (2.5, 1.0, 1.0, 1.0, 2.0 + 1.0),                 # already cruising: cruise 2 floors + brake 1 s
    (0.5, 1.0, 1.0, 1.0, 1.0),                       # exactly the braking distance
    (0, 0, 1.0, 1.0, 0.0),
])
def test_travel_time(dist, v0, vmax, acc, expected):
    assert dd.travel_time(dist, v0, vmax, acc) == pytest.approx(expected)


def test_example_config_e1_lobby_to_seventh_floor():
    # CONTRACT example E1: vmax 0.8, acc 0.3 -> 7 floors = 7/0.8 + 0.8/0.3
    assert dd.travel_time(7, 0, 0.8, 0.3) == pytest.approx(8.75 + 8 / 3)


# --------------------------------------------------------------- simulate
def test_single_trip_timing_is_exact(params):
    # idle at 0; request 5 -> 9.  travel 5 floors = 6 s, doors open at 8 (PICKUP),
    # board 1 + close 2 -> 11, travel 4 floors = 5 s -> 16, doors open at 18 (DROPOFF)
    r = dd.simulate(car(pos=0), params, [5, 9])
    assert r["new_pickup"] == pytest.approx(8.0)
    assert r["new_arrival"] == pytest.approx(18.0)
    assert r["cost"] == pytest.approx(18.0)
    assert r["stops"] == 2 and r["finish"] == pytest.approx(21.0)


def test_per_car_physics_override_params(params):
    slow = car(pos=0, phys=dict(params, vmax=0.5, acc=0.25))
    assert dd.simulate(slow, params, [0, 4])["new_arrival"] > dd.simulate(car(pos=0), params, [0, 4])["new_arrival"]
    assert dd.simulate(car(pos=0), None, [0, 4])["new_arrival"] == pytest.approx(2 + 1 + 2 + 5 + 2)


def test_busy_time_shifts_everything(params):
    r0 = dd.simulate(car(pos=0), params, [5, 9])
    r1 = dd.simulate(car(pos=0, busy=3.5), params, [5, 9])
    assert r1["new_arrival"] - r0["new_arrival"] == pytest.approx(3.5)


def test_moving_car_continues_from_its_speed(params):
    # cruising up at 1 floor/s from 3.0 to a rider's floor 6: cruise 2.5 + brake 1 = 3.5, doors 2
    r = dd.simulate(car(pos=3, dir=1, moving=True, v=1.0, riders=[6]), params)
    assert r["cost"] == pytest.approx(5.5)


def test_moving_car_cannot_stop_inside_its_braking_distance(params):
    # at 3.8 going up at 1 floor/s the car needs 0.5 floors to stop: floor 4 is lost
    trace = []
    dd.simulate(car(pos=3.8, dir=1, moving=True, v=1.0, riders=[6], waiting=[[4, 8]]), params, None, trace)
    assert trace[0] == 6 and 4 in trace


def test_empty_car_costs_nothing(params):
    r = dd.simulate(car(pos=4), params)
    assert r["cost"] == 0 and r["stops"] == 0


# ---------------------------------------------------------- marginal cost
def test_grouping_same_destination_is_cheaper(params):
    c = car(pos=0, waiting=[[0, 7]])
    same, _ = dd.marginal_cost(c, 0, 7, params)
    other, _ = dd.marginal_cost(c, 0, 3, params)
    assert same < other


def test_marginal_cost_includes_delay_to_existing_passengers(params):
    c = car(pos=0, riders=[9], dir=1)
    m, w = dd.marginal_cost(c, 4, 6, params)
    assert m > w["new_arrival"]  # the rider to 9 is delayed by the extra stops


def test_choose_prefers_car_already_loading_over_far_idle_car(params):
    states = [car(id=0, pos=0, waiting=[[0, 7]]), car(id=1, pos=9)]
    best, costs = dd.choose_elevator(states, 0, 7, params)
    assert best == 0 and costs[0] < costs[1]


def test_choose_ties_go_to_lowest_id(params):
    states = [car(id=0, pos=5), car(id=1, pos=5), car(id=2, pos=5)]
    assert dd.choose_elevator(states, 5, 1, params)[0] == 0


def test_choose_avoids_full_car(params):
    full = car(id=0, pos=0, cap=2, riders=[9, 9], dir=1)
    states = [full, car(id=1, pos=2)]
    assert dd.choose_elevator(states, 1, 8, params)[0] == 1


def test_handle_allocate_wire_protocol(params):
    payload = {"req": {"id": "R42", "src": 3, "dst": 0},
               "elevators": [car(id=0, pos=9), car(id=1, pos=3)]}
    resp = dd.handle_allocate(payload)
    assert resp == {"request_id": "R42", "elevator_id": 1, "costs": resp["costs"], "algo": "DD"}
    assert len(resp["costs"]) == 2
    legacy = {"req": {"id": 1, "src": 3, "target": 0}, "elevators": [car(id=0, pos=9), car(id=1, pos=3)],
              "params": params}
    assert dd.handle_allocate(legacy)["elevator_id"] == 1

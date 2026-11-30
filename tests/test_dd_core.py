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


# --------------------------------------------------------------- simulate
def test_single_trip_timing_is_exact(params):
    # idle at 0; request 5 -> 12.  travel 2+5=7, open 9, board 10, close 12,
    # travel 2+7=21, open 23, alight 24
    r = dd.simulate(car(pos=0), params, [5, 12])
    assert r["new_pickup"] == pytest.approx(10.0)
    assert r["new_arrival"] == pytest.approx(24.0)
    assert r["cost"] == pytest.approx(24.0)
    assert r["stops"] == 2 and r["finish"] == pytest.approx(26.0)


def test_busy_time_shifts_everything(params):
    r0 = dd.simulate(car(pos=0), params, [5, 12])
    r1 = dd.simulate(car(pos=0, busy=3.5), params, [5, 12])
    assert r1["new_arrival"] - r0["new_arrival"] == pytest.approx(3.5)


def test_moving_car_pays_only_deceleration(params):
    # moving up at 3.0, rider to 6: 3 floors + accel/2
    r = dd.simulate(car(pos=3, dir=1, moving=True, riders=[6]), params)
    assert r["cost"] == pytest.approx(3 + 1 + 2 + 1)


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
    payload = {"req": {"id": 42, "time": 1.0, "src": 3, "target": 0},
               "elevators": [car(id=0, pos=9), car(id=1, pos=3)], "params": params}
    resp = dd.handle_allocate(payload)
    assert resp == {"request_id": 42, "elevator_id": 1, "costs": resp["costs"], "algo": "DD"}
    assert len(resp["costs"]) == 2

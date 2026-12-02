"""Allocation strategies: per-car floor filtering, DD, SCAN, FCFS."""
import pytest

from src.core.allocator import (INFEASIBLE, DestinationDispatchAllocator, FCFSAllocator, NoServingElevator,
                                ScanAllocator, make_allocator)
from src.core.config import SimulationConfig
from src.core.models import CallRequest
from tests.conftest import car, small_contract

ALL = [DestinationDispatchAllocator, ScanAllocator, FCFSAllocator]


@pytest.fixture
def small():
    return SimulationConfig.from_dict(small_contract())


def req(src, dst, n=1, t=0.0):
    return CallRequest(f"R{n}", t, src, dst)


def test_factory(small):
    assert isinstance(make_allocator("dd", small), DestinationDispatchAllocator)
    assert isinstance(make_allocator("SCAN", small), ScanAllocator)
    with pytest.raises(ValueError):
        make_allocator("RANDOM", small)


def test_select_requires_elevators(small):
    with pytest.raises(ValueError):
        FCFSAllocator(small).select(req(0, 3), [])


@pytest.mark.parametrize("cls", ALL)
def test_only_cars_serving_src_and_dst_are_candidates(cls, example):
    a = cls(example)
    # E2 (express: 0, 10-20) parked right at the caller would win on distance alone
    states = [car(id=0, pos=-2), car(id=1, pos=0)]
    assert a.select(req(0, 5), states) == 0                  # E2 does not stop at 5
    assert a.last_costs[1] == INFEASIBLE
    assert a.select(req(-2, 0), states) == 0                 # nor at -2
    assert a.select(req(0, 15), states) in (0, 1)
    assert a.candidates(req(10, 20), states) == [0, 1]


@pytest.mark.parametrize("cls", ALL)
def test_no_serving_car_raises(cls):
    d = small_contract()
    d["building"]["elevators"][0]["floors"] = [0, 1]
    d["building"]["elevators"] = d["building"]["elevators"][:1]
    with pytest.raises(NoServingElevator):
        cls(SimulationConfig.from_dict(d)).select(req(0, 5), [car(id=0)])


def test_fcfs_picks_shortest_queue_then_lowest_id(small):
    a = FCFSAllocator(small)
    states = [car(id=0, waiting=[[0, 3]]), car(id=1), car(id=2)]
    assert a.select(req(5, 1), states) == 1


@pytest.mark.parametrize("pos,d,src,pdir,expected", [
    (2, 1, 6, 1, 4),            # ahead, same direction
    (2, 1, 6, -1, 7 + 3),       # up to top (9) then down to 6
    (6, 1, 2, 1, 3 + 9 + 2),    # up to 9, down to 0, up to 2
    (6, -1, 2, -1, 4),
    (6, -1, 8, 1, 6 + 8),       # down to 0, up to 8
    (6, -1, 8, -1, 6 + 9 + 1),  # down to 0, up to 9, down to 8
    (4, 0, 7, -1, 3),
])
def test_scan_sweep_distance(pos, d, src, pdir, expected):
    assert ScanAllocator.sweep_distance(pos, d, src, pdir, 0, 9) == expected


def test_scan_sweeps_within_each_cars_own_range(example):
    # E2 serves 0..20 with gaps, E1 serves -2..20: the sweep turns at each car's own ends
    a = ScanAllocator(example)
    assert a.cost(req(10, 12), car(id=0, pos=15, dir=1, riders=[20])) == (20 - 15) + (20 + 2) + (10 + 2)
    assert a.cost(req(10, 12), car(id=1, pos=15, dir=1, riders=[20])) == (20 - 15) + (20 - 0) + (10 - 0)


def test_scan_ignores_direction_of_idle_car(small):
    a = ScanAllocator(small)
    states = [car(id=0, pos=8, dir=1), car(id=1, pos=1)]   # car 0 has dir but no work -> idle
    assert a.select(req(7, 0), states) == 0


def test_dd_selects_minimum_marginal_cost(small):
    a = DestinationDispatchAllocator(small)
    states = [car(id=0, pos=9), car(id=1, pos=0, waiting=[[0, 7]]), car(id=2, pos=5, dir=-1, riders=[0])]
    assert a.select(req(0, 7), states) == 1
    assert len(a.last_costs) == 3 and a.last_costs[1] == min(a.last_costs)


def test_dd_uses_each_cars_own_physics(example):
    # same position, but E2 (1.2 floors/s) is faster than E1 (0.8) for a 10 -> 20 trip
    a = DestinationDispatchAllocator(example)
    states = [{**car(id=0, pos=10), "phys": example.elevators[0].physics()},
              {**car(id=1, pos=10), "phys": example.elevators[1].physics()}]
    assert a.select(req(10, 20), states) == 1


def test_dd_prediction(small):
    p = DestinationDispatchAllocator(small).predict(req(5, 9), car(pos=0))
    assert p["new_arrival"] > p["new_pickup"] > 0

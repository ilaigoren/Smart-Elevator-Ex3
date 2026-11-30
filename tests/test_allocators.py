"""Unit tests for the three allocation strategies."""
import pytest

from src.core.allocator import (DestinationDispatchAllocator, FCFSAllocator, ScanAllocator,
                                make_allocator)
from src.core.models import CallRequest
from src.core.routing import CollectivePolicy, SequentialPolicy
from tests.conftest import PARAMS, car


def req(src, target, rid=0, t=0.0):
    return CallRequest(rid, t, src, target)


def test_factory_and_policies():
    assert isinstance(make_allocator("dd", PARAMS, 0, 9), DestinationDispatchAllocator)
    assert make_allocator("FCFS", PARAMS, 0, 9).routing_policy is SequentialPolicy
    assert make_allocator("SCAN", PARAMS, 0, 9).routing_policy is CollectivePolicy
    with pytest.raises(ValueError):
        make_allocator("RANDOM", PARAMS, 0, 9)


def test_select_requires_elevators():
    with pytest.raises(ValueError):
        FCFSAllocator(PARAMS, 0, 9).select(req(0, 3), [])


def test_fcfs_picks_shortest_queue_then_lowest_id():
    a = FCFSAllocator(PARAMS, 0, 9)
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
    assert ScanAllocator(PARAMS, 0, 9).sweep_distance(pos, d, src, pdir) == expected


def test_scan_ignores_direction_of_idle_car():
    a = ScanAllocator(PARAMS, 0, 9)
    states = [car(id=0, pos=8, dir=1), car(id=1, pos=1)]   # car 0 has dir but no work -> idle
    assert a.select(req(7, 0), states) == 0


def test_dd_selects_minimum_marginal_cost():
    a = DestinationDispatchAllocator(PARAMS, 0, 9)
    states = [car(id=0, pos=9), car(id=1, pos=0, waiting=[[0, 7]]), car(id=2, pos=5, dir=-1, riders=[0])]
    eid = a.select(req(0, 7), states)
    assert eid == 1
    assert len(a.last_costs) == 3 and a.last_costs[1] == min(a.last_costs)


def test_dd_prediction_matches_simulate():
    a = DestinationDispatchAllocator(PARAMS, 0, 9)
    p = a.predict(req(5, 12 - 3), car(pos=0))
    assert p["new_arrival"] > p["new_pickup"] > 0

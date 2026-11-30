"""Integration tests: simulator + allocators + routing + metrics/export."""
import csv
import json

import pytest

from src.core.config import ALGORITHMS
from src.core.metrics import ASSIGNMENT_FIELDS, STOP_LOG_FIELDS
from src.generator.request_generator import RequestGenerator
from src.simulator.engine import Simulator
from tests.conftest import reqs


def simulate(cfg, requests, algo="DD"):
    c = cfg.with_overrides(simulation={"algorithm": algo})
    sim = Simulator(c, requests)
    return sim, sim.run()


@pytest.mark.parametrize("algo", ALGORITHMS)
def test_every_request_is_served_exactly_once(cfg, algo):
    requests = RequestGenerator(cfg, "uniform", seed=11, rate_per_min=8).generate()
    sim, res = simulate(cfg, requests, algo)
    assert res.summary["completed"] == len(requests)
    picks = [e for e in res.metrics.stop_events if e.action.value == "PICKUP"]
    drops = [e for e in res.metrics.stop_events if e.action.value == "DROPOFF"]
    assert sorted(e.request_id for e in picks) == list(range(len(requests)))
    assert sorted(e.request_id for e in drops) == list(range(len(requests)))
    for p in res.metrics.passengers.values():
        assert p.request.time <= p.pickup_time < p.dropoff_time
    assert res.building.is_quiescent()


@pytest.mark.parametrize("algo", ALGORITHMS)
def test_pickup_and_dropoff_floors_are_correct(cfg, algo):
    requests = RequestGenerator(cfg, "lunch", seed=5, rate_per_min=10).generate()
    _, res = simulate(cfg, requests, algo)
    by_id = {r.request_id: r for r in requests}
    for e in res.metrics.stop_events:
        r = by_id[e.request_id]
        assert e.floor == (r.src if e.action.value == "PICKUP" else r.target)


def test_capacity_never_exceeded_under_heavy_up_peak(cfg):
    requests = RequestGenerator(cfg, "up_peak", seed=3, rate_per_min=40, duration_sec=300).generate()
    _, res = simulate(cfg, requests)
    assert res.summary["completed"] == len(requests)
    assert res.summary["max_load_seen"] <= cfg.elevator.capacity


def test_simultaneous_calls(cfg):
    requests = reqs(*[(10.0, 0, 9 - (i % 5)) for i in range(20)])
    _, res = simulate(cfg, requests)
    assert res.summary["completed"] == 20


def test_boundary_floor_trips(cfg):
    requests = reqs((0, 0, 9), (0, 9, 0), (1, 9, 0), (2, 0, 9))
    _, res = simulate(cfg, requests)
    assert res.summary["completed"] == 4


def test_single_request_exact_journey(cfg):
    # all cars idle at lobby 0; request at t=1 from 4 to 7
    # t=1 + (2+4) -> 7, open 9, board 10, close 12, +(2+3) -> 17, open 19, alight 20
    _, res = simulate(cfg, reqs((1.0, 4, 7)))
    p = res.metrics.passengers[0]
    assert p.pickup_time == pytest.approx(10.0, abs=0.06)
    assert p.dropoff_time == pytest.approx(20.0, abs=0.06)
    assert p.predicted_arrival == pytest.approx(p.dropoff_time, abs=0.06)


def test_deterministic(cfg):
    requests = RequestGenerator(cfg, "lunch", seed=8).generate()
    a = simulate(cfg, requests)[1].summary
    b = simulate(cfg, requests)[1].summary
    a.pop("alloc_latency_avg_ms"), b.pop("alloc_latency_avg_ms")
    a.pop("alloc_latency_p95_ms"), b.pop("alloc_latency_p95_ms")
    assert a == b


def test_requests_outside_building_rejected(cfg):
    with pytest.raises(ValueError):
        Simulator(cfg, reqs((0, 0, 42)))


def test_online_no_future_knowledge(cfg):
    """A call must not be dispatched before its time."""
    requests = reqs((50.0, 3, 6))
    sim = Simulator(cfg, requests)
    while sim.now < 49.9:
        sim.step()
    assert not sim.metrics.passengers
    sim.run()
    assert sim.metrics.passengers[0].assign_time >= 50.0


def test_inject_manual_call(cfg):
    sim = Simulator(cfg, [])
    for _ in range(20):
        sim.step()
    r = sim.inject(2, 8)
    sim.run()
    assert sim.metrics.passengers[r.request_id].dropoff_time is not None


def test_dd_beats_baselines_on_total_time(cfg):
    """Regression guard for the core claim on two traffic profiles."""
    for profile in ("up_peak", "lunch"):
        requests = RequestGenerator(cfg, profile, seed=21, rate_per_min=12, duration_sec=900).generate()
        totals = {a: simulate(cfg, requests, a)[1].summary["avg_total"] for a in ALGORITHMS}
        assert totals["DD"] < totals["SCAN"] < totals["FCFS"], (profile, totals)


def test_output_files(cfg, tmp_path):
    requests = RequestGenerator(cfg, "uniform", seed=2, duration_sec=200).generate()
    _, res = simulate(cfg, requests)
    log = res.metrics.write_stop_log(tmp_path / "output_log.csv")
    asg = res.metrics.write_assignments(tmp_path / "output_requests.csv")
    summ = res.metrics.write_summary(res.summary, tmp_path / "s.json")
    rows = list(csv.DictReader(log.open()))
    assert list(rows[0].keys()) == STOP_LOG_FIELDS
    assert len(rows) == 2 * len(requests)
    ts = [float(r["timestamp"]) for r in rows]
    assert ts == sorted(ts)
    for r in rows:
        assert r["action"] in ("PICKUP", "DROPOFF")
        assert (r["total_time"] == "") == (r["action"] == "PICKUP")
    arows = list(csv.DictReader(asg.open()))
    assert list(arows[0].keys()) == ASSIGNMENT_FIELDS and len(arows) == len(requests)
    assert all(r["elevator_id"] != "-1" for r in arows)
    assert json.loads(summ.read_text())["completed"] == len(requests)
